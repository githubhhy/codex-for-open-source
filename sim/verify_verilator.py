"""Compare dsp_top under Icarus and the local Windows Verilator toolchain."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .assembler import ROOT, VCS, assemble
from .engine import CELL_LIB, HIDDEN, MODELS, TOOLS, Simulation, environment, rtl_sources
from .verify_top import CASES, compare_trace, compile_top, reference_trace

UCRT = Path("D:/codex_tools/verilator-5.054/ucrt64")
GCC = Path("D:/msys64/ucrt64/bin/g++.exe")
DATA_PORTS = {7: "DM0_Q", 8: "DM1_Q", 9: "DM0_D", 10: "DM1_D"}


def compile_verilator(work):
    root = UCRT / "share/verilator"
    inc = root / "include"
    env = environment()
    env["VERILATOR_ROOT"] = root.as_posix()
    env["PATH"] = os.pathsep.join([str(UCRT / "bin"), str(GCC.parent), env["PATH"]])

    def run(cmd, cwd):
        p = subprocess.run(cmd, cwd=cwd, env=env, creationflags=HIDDEN,
                           capture_output=True, timeout=180)
        if p.returncode:
            raise RuntimeError(f"{cmd[0]} 退出 0x{p.returncode & 0xffffffff:08X}\n"
                               + p.stderr.decode(errors="replace")[-2500:])

    tmp = Path(os.path.relpath(work, VCS)).as_posix()
    # Scope the diagnostics waiver to the sequential UDP's one output.
    body = (VCS / CELL_LIB).read_bytes().splitlines()
    hits = [i+2 for i, line in enumerate(body) if line.startswith(b"primitive udp_tlat (")]
    if len(hits) != 1 or body[hits[0]-1].strip() != b"output out;":
        raise RuntimeError("udp_tlat 定义已变动，请重新核查门控模型")
    (work / "gate.vlt").write_text(
        '`verilator_config\nlint_off -rule BLKANDNBLK -file "*scc55nll_hd_hvt.v" '
        f'-lines {hits[0]}\n', "ascii")

    files = [CELL_LIB, "../../tests/dsp_top_tb.v", *rtl_sources(peripherals=True), *adapt_models(work)]
    run([UCRT / "bin/verilator_bin.exe", "--cc", "--main", "--timing", "-Wno-fatal",
         "--top-module", "dsp_top_tb", "--Mdir", tmp, "--output-split", "0",
         tmp + "/gate.vlt", *files], VCS)
    run([GCC, "-std=gnu++20", "-O0", "-DVL_TIME_CONTEXT", "-DVM_TIMING=1",
         "-I"+inc.as_posix(), "-I"+(inc/"vltstd").as_posix(), "-I.", "-o", "top.exe",
         *sorted(p.name for p in work.glob("V*.cpp")), inc/"verilated.cpp",
         inc/"verilated_timing.cpp", inc/"verilated_threads.cpp"], work)
    return [str(work / "top.exe")]


def adapt_models(work):
    tmp = Path(os.path.relpath(work, VCS)).as_posix()
    files = []
    for name in MODELS:
        data = (VCS / "../mem" / name).read_bytes()
        # In a two-state simulator ordinary equality to X can become a
        # parity check. Case equality preserves the known-address path.
        check = b"^(A_latched)==1'bx"
        if data.count(check) != 2:
            raise RuntimeError(f"{name} 地址判断已变动")
        data = data.replace(check, b"^(A_latched)===1'bx")
        if "D24" in name:
            # Separate the active-edge sampler from the macro's blocking
            # update by one precision tick. This is not a timing model.
            if data.count(b"assign Q_int=Q_latched;") != 1 or b"`timescale 1ns/1ps" not in data:
                raise RuntimeError(f"{name} 输出或时间单位已变动")
            data = data.replace(b"assign Q_int=Q_latched;", b"assign #0.001 Q_int=Q_latched;")
        (work / name).write_bytes(data)
        files.append(tmp + "/" + name)

    return files


def compare_known(reference, candidate, *, audit=None):
    """Only entirely unknown inactive outputs may map to a two-state zero."""
    if not reference or len(reference) != len(candidate):
        raise RuntimeError(f"帧数异常 {len(reference)} / {len(candidate)}")
    previous_en = 0
    matched = skipped = 0
    for cycle, (a, b) in enumerate(zip(reference, candidate)):
        left, right = a.upper().split(), b.upper().split()
        if len(left) != len(right) or len(left) < 65 or left[0] != str(cycle):
            raise RuntimeError(f"CLK {cycle} 帧格式异常")
        enabled = int(left[64], 2)
        if enabled > 3 or len(left) != 65 + 3*enabled.bit_count():
            raise RuntimeError(f"CLK {cycle} 访存字段数量异常")
        for j, (x, y) in enumerate(zip(left, right)):
            if j in DATA_PORTS and x == "X"*24 and y == "0"*24:
                # Q reflects this request, D reflects the preceding request.
                active = enabled if j in (7, 8) else previous_en
                if active & (1 << ((j-7) % 2)):
                    raise RuntimeError(f"CLK {cycle} · {DATA_PORTS[j]} 有效访问含 X")
                if audit is not None:
                    audit[DATA_PORTS[j]].append(cycle)
                skipped += 1
                continue
            if x != y or "X" in x or "Z" in x:
                raise RuntimeError(f"CLK {cycle} · PC {left[2]} · {DATA_PORTS.get(j, f'列 {j+1}')} · "
                                   f"Icarus={x} · Verilator={y}")
            matched += 1
        previous_en = enabled
    return matched, skipped


def verify(report=None):
    TOOLS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-cross-") as d:
        iv, vl = Path(d)/"icarus", Path(d)/"verilator"
        iv.mkdir()
        vl.mkdir()
        icmd = compile_top(iv, "icarus")
        vcmd = compile_verilator(vl)
        adapted = Path(d)/"adapted"
        adapted.mkdir()
        acmd = compile_top(adapted, "icarus", models=adapt_models(adapted))
        rows = ["case,frames,matched,DM0_Q,DM1_Q,DM0_D,DM1_D"]
        with Simulation(assemble("nop"), "compare") as sim:
            for case, cycles in CASES.items():
                program = assemble((ROOT/"examples"/(case+".asm")).read_text("utf-8-sig"))
                try:
                    a = reference_trace(iv, icmd, program, cycles)
                    adapted_trace = reference_trace(adapted, acmd, program, cycles)
                    sim.reset(program)
                    frames = [sim.frame, *sim.run(cycles)]
                    if not sim.reason or sim.frame.cycle != cycles:
                        raise RuntimeError("调试器结束时刻异常")
                    compare_trace(frames, a)
                    compare_trace(frames, adapted_trace)
                    b = reference_trace(vl, vcmd, program, cycles)
                    audit = {p: [] for p in DATA_PORTS.values()}
                    matched, skipped = compare_known(a, b, audit=audit)
                except RuntimeError as exc:
                    raise RuntimeError(f"{case} · {exc}") from exc
                rows.append(f"{case},{len(a)},{matched}," + ",".join(
                    " ".join(map(str, clocks)) for clocks in audit.values()))
                print(f"{case} · {len(a)} 帧 · {matched} 个字段一致 · {skipped} 个空闲 Q/D 未知值未比较")
        if report:
            report.write_text("\n".join(rows)+"\n", "ascii")


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--audit", type=Path, help="记录逐端口未知值周期 CSV")
        verify(parser.parse_args().audit)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
