"""Run the five reference programs through the original dsp_top in batch mode."""
import argparse
from itertools import zip_longest
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from .assembler import ROOT, VCS, assemble
from .engine import (CELL_LIB, HIDDEN, MODELS, NAMES, PORTS, TOOLS, Simulation,
                     environment, executable, prepare_icarus, rtl_sources)

CASES = {"01_sum": 44, "02_dot_product": 21, "03_call": 27, "04_flags": 14, "05_butterfly": 19}
# R0..31, ACR0..3, SR0..12 and loop state. The remaining SRs are
# peripheral shadows or aliases of the accumulator guard bits.
REGISTERS = NAMES[:49] + ["LOOPN", "LOOPB", "LOOPE"]


def run_command(cmd, cwd):
    result = subprocess.run(cmd, cwd=cwd, env=environment(), creationflags=HIDDEN,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    if result.returncode:
        raise RuntimeError(f"{cmd[0]} 退出 0x{result.returncode & 0xffffffff:08X}\n"
                           + result.stdout.decode(errors="replace")[-2000:])
    return result.stdout.decode(errors="replace")


def compile_top(work, backend, *, models=None):
    src = rtl_sources(peripherals=True)
    src.extend(models if models is not None else ["../mem/" + name for name in MODELS])
    tb = "../../tests/dsp_top_tb.v"
    if backend == "vcs":
        # All compiler outputs stay in work, including csrc and simv.daidir.
        shutil.copytree(VCS / "system_defines", work / "system_defines")
        files = [str((VCS / path).resolve()) for path in [CELL_LIB, tb, *src]]
        run_command(["vcs", "-full64", "+v2k", "+nospecify", "+notimingcheck",
                     "-top", "dsp_top_tb", "-o", "simv", *files], work)
        return ["./simv"]
    tmp = prepare_icarus(work, src)
    run_command([executable("iverilog"), "-g2005", "-gno-specify", "-s", "dsp_top_tb",
                 "-o", tmp + "/top.vvp", CELL_LIB, tb, *src], VCS)
    return [executable("vvp"), "-n", "top.vvp"]


def write_image(work, program):
    def write(name, values):
        (work / (name + ".hex")).write_text("".join(f"{v:x}\n" for v in values), "ascii")

    for i in range(11):
        write(f"pm{i}", (program.words.get(i*128+j, 0x81000000) for j in range(128)))
    for bank, data in enumerate(program.dm):
        if any(addr >= 1536 for addr in data):
            raise ValueError("dsp_top 对照只支持片内 DM")
        for i in range(6):
            write(f"dm{bank}_{i}", (data.get(i*256+j, 0) for j in range(256)))
    write("regs", (program.initial.get(i, 0) for i in range(32)))


def reference_trace(work, command, program, cycles):
    write_image(work, program)
    trace = work / "reference.trace"
    trace.unlink(missing_ok=True)
    output = run_command([*command, f"+cycles={cycles}"], work)
    lines = trace.read_text("ascii").splitlines() if trace.exists() else []
    if len(lines) != cycles + 1:
        raise RuntimeError(f"dsp_top 应输出 {cycles+1} 帧，实收 {len(lines)}\n{output[-1500:]}")
    return lines


def fields(frame):
    def binary(name, value):
        if name in frame.unknown:
            return frame.unknown[name]
        return f"{int(value, 16):0{len(value)*4}b}"

    yield "CLK", str(frame.cycle)
    yield "FETCH", f"{frame.fetch:04X}"
    yield "PC", f"{frame.pc:04X}"
    yield "冲刷", str(int(frame.bubble))
    yield "SLEEP", str(int(frame.sleep))
    yield "IR", frame.word
    for name, value in zip(PORTS, frame.ports):
        yield name, value if name in ("PM", "MEM_EN") else binary(name, value)
    regs = dict(zip(NAMES, frame.values))
    for name in REGISTERS:
        yield name, binary(name, regs[name])
    yield "DM_EN", f"{sum(1 << a[0] for a in frame.accesses):02b}"
    for bank, addr, write, value in frame.accesses:
        yield f"DM{bank}_WR", str(int(write))
        yield f"DM{bank}_ADDR", f"{addr:04X}"
        yield f"DM{bank}_DATA", binary(f"DM{bank}_DATA", value)


def compare_trace(frames, lines):
    for i, (frame, line) in enumerate(zip(frames, lines)):
        for item, actual in zip_longest(fields(frame), line.upper().split()):
            name, expected = item or ("多余字段", None)
            if expected != actual:
                context = []
                for j in range(max(0, i-2), min(len(frames), len(lines), i+3)):
                    f = frames[j]
                    ref = lines[j].split()
                    context.append(f"CLK {f.cycle} · bridge PC/IR {f.pc:04X}/{f.word} · "
                                   f"dsp_top PC/IR {ref[2]}/{ref[5]}" if len(ref) >= 6
                                   else f"CLK {f.cycle} · dsp_top 帧不完整")
                raise RuntimeError(f"CLK {frame.cycle} · PC {frame.pc:04X} · {name} · "
                                   f"bridge={expected} · dsp_top={actual}\n" + "\n".join(context))
    if len(lines) != len(frames):
        raise RuntimeError(f"CLK {min(len(lines), len(frames))} · 轨迹长度不一致 · "
                           f"bridge={len(frames)} · dsp_top={len(lines)}")


def verify(backend="icarus", export=None, replay=None):
    TOOLS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-top-") as tmp:
        work = Path(tmp)
        if replay is None:
            command = compile_top(work, backend)
        if export is not None:
            export.mkdir(parents=True, exist_ok=False)
        sim = None
        try:
            for name, cycles in CASES.items():
                program = assemble((ROOT / "examples" / (name + ".asm")).read_text("utf-8-sig"))
                filename = name + ".trace"
                if replay is not None:
                    lines = (replay / filename).read_text("ascii").splitlines()
                else:
                    lines = reference_trace(work, command, program, cycles)
                if export is not None:
                    (export / filename).write_text("\n".join(lines) + "\n", "ascii")
                    print(f"{name} · {len(lines)} 帧已导出")
                    continue
                if sim is None:
                    sim = Simulation(program)
                else:
                    sim.reset(program)
                frames = [sim.frame, *sim.run(cycles)]
                try:
                    compare_trace(frames, lines)
                    if not sim.reason or sim.frame.cycle != cycles:
                        raise RuntimeError(f"预期在第 {cycles} 拍结束")
                    sim.verify_dm()
                except RuntimeError as exc:
                    raise RuntimeError(f"{name} · {exc}") from exc
                print(f"{name} · {cycles} 拍 · 含初始帧共 {len(lines)} 帧一致")
        finally:
            if sim is not None:
                sim.close()


def main():
    parser = argparse.ArgumentParser(description="核对五个示例的 dsp_top 轨迹")
    parser.add_argument("--backend", choices=("icarus", "vcs"), default="icarus")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export", type=Path, help="仅运行 dsp_top，导出到新目录")
    mode.add_argument("--replay", type=Path, help="用本机调试器核对已有轨迹")
    args = parser.parse_args()
    if args.replay and args.backend != "icarus":
        parser.error("回放只需指定 --replay")
    try:
        verify(args.backend, args.export, args.replay)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
