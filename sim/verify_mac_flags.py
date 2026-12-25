"""MAC flag transitions against scheduled integer semantics, the bridge and dsp_top."""
import argparse
import csv
from pathlib import Path
from random import Random
import tempfile

from .assembler import assemble
from .engine import NAMES, Simulation, TOOLS
from .golden import Reference
from .verify_top import compare_trace, compile_top, reference_trace
from .verify_verilator import compare_known, compile_verilator


def programs(seed):
    rng = Random(seed)
    inputs = [0, -(1 << 23), -(1 << 22), (1 << 23)-1, -1, 1, 3, -(1 << 21)]
    inputs += [rng.randrange(-(1 << 23), 1 << 23) for _ in range(8)]
    setup = "\n".join(f".reg r{i},{v}" for i, v in enumerate(inputs))
    setup += "\n.dm0 0,-8388608\n.dm1 0,-8388608"
    yield "sticky", setup, [
        "set fl0,0xa509", "mul.s1 acr0,r1,r1", "move.sat r16,acr0",
        "move r17,fl0", "move.sat r18,acr3", "mul.s8 acr2,r1,r1",
        "clr acr0", "move r19,fl0", "clrb fl0,7", "setb fl0,7", "clrb fl0,6",
        "andf 5", "orf 7", "xorf 9", "add r16,r1,r1", "move r20,fl0",
        "move fl0,r4", "move r21,fl0", "set fl0,0", "move r22,fl0",
    ]
    yield "overflow", setup, [
        "mul.s8 acr0,r2,r2", "mac.s8 acr0,r2,r2", "move r16,fl0",
        "set fl0,0", "mdm acr0,r5,r5", "move r17,fl0",
        "set fl0,0", "postop.rnd acr1,acr0", "set fl0,0",
        "absl acr2,acr1", "negl.sat acr3,acr1", "set fl0,0",
        "absl.sat acr2,acr1", "set fl0,0", "negl acr3,acr1",
        "mul.s8 acr0,r2,r2", "set fl0,0", "addl acr1,acr0,acr0",
        "set fl0,0", "subl acr2,acr1,r5.l", "set fl0,0", "cmpl acr0,acr1",
        "set fl0,0", "postop.s1.sat acr3,acr0", "move r18,fl0",
        "set fl0,0", "conv.s8 acr3,dm0(ar2++),dm1(ar3++)",
    ]
    yield "limits", setup, [
        "movel acr0,r3:r4", "movel acr1,r1.h", "set fl0,0x5235",
        "postop.sat acr2,acr0", "postop.sat acr3,acr1", "postop.rnd.sat acr2,acr0",
        "set fl0,0", "addl acr2,acr0,r5.l", "postop.sat acr3,acr2",
        "set fl0,0", "subl acr2,acr1,r5.l", "postop.sat acr3,acr2",
        "set fl0,0", "cmpl acr0,acr1", "move r16,fl0", "set fl0,0x753a",
        "move.sat.rnd r17,acr0", "move.sat r18,acr2", "move r19,fl0",
    ]
    yield "predicate", setup, [
        "mul.s1 acr0,r1,r1", "set fl0,0x8080", "postop.sat.mvs acr1,acr0",
        "addn.mvs r16,r16,r5", "addn.mvc r17,r17,r5", "move.sat.mvc r18,acr0",
        "addn.mvs r16,r16,r5", "addn.mvc r17,r17,r5", "postop.sat.mvc acr2,acr0",
        "clr.mvc acr0", "clr.mvs acr1", "move r19,fl0", "set fl0,0",
        "move.sat.mvs r20,acr0", "postop.sat.mvc acr3,acr0", "move r21,fl0",
    ]
    for mode in ("ss", "su", "us", "uu"):
        ops = []
        for code in range(16):
            for prior in (0, 0x40, 0x80, 0xc0):
                flags = (rng.randrange(256) << 8) | prior | rng.randrange(64)
                a, b = rng.sample(range(1, 16), 2)
                dest = rng.randrange(4)
                ops += [f"set fl0,{flags}", f"mul.{mode}.s{code} acr{dest},r{a},r{b}",
                        f"move r{16+dest},fl0"]
        yield f"multiply_{mode}", setup, ops
    for rounding in ("", ".rnd"):
        ops = ["movel acr0,r3:r4", "movel acr1,r1:r5", "mul.s8 acr2,r2,r2"]
        for code in range(16):
            for sat in ("", ".sat"):
                src = rng.randrange(3)
                ops += [f"set fl0,{rng.randrange(65536)}",
                        f"postop.s{code}{rounding}{sat} acr3,acr{src}",
                        f"move.s{code}{rounding}{sat} r20,acr{src}", "move r21,fl0"]
        yield "post_round" if rounding else "post", setup, ops


def scheduled(setup, ops):
    # Separate instruction effects. The first decoded word is visible at CLK 0.
    source = [setup]
    ref = Reference().run(setup)
    checks = []
    for i, inst in enumerate(ops):
        pc = i*6
        source += [inst] + ["nop"]*5
        before = ref.sr["fl0"]
        ref.run(inst)
        mnemonic, operands = inst.split()
        op = mnemonic.split(".")[0]
        spr_write = operands.startswith("fl0,") and op in ("set", "move", "setb", "clrb")
        latency = 4 if op in ("mul", "mac", "mdm", "conv", "postop", "clr", "absl",
                              "negl", "movel", "addl", "subl", "cmpl") or (
                                  op == "move" and not spr_write and ",acr" in operands) else 3
        values = tuple(ref.r) + tuple(v % (1 << 56) for v in ref.acr)
        checks.append((pc, inst, before, ref.sr["fl0"], latency, values))
    return assemble("\n".join(source)), checks


def check_frames(label, frames, checks):
    transitions = 0
    for pc, inst, before, after, latency, values in checks:
        for offset in range(6):
            f = frames[pc+offset]
            expected = before if offset < latency else after
            if f.pc != pc+offset or f.bubble or f.values[48] != f"{expected:04X}":
                raise RuntimeError(f"{label} CLK {f.cycle} PC {f.pc} {inst} · "
                                   f"FL0 {f.values[48]} 预期 {expected:04X}")
        for name, actual, expected in zip(NAMES[:36], frames[pc+5].values[:36], values, strict=True):
            if int(actual, 16) != expected:
                raise RuntimeError(f"{label} PC {pc} {inst} · {name} {actual} 预期 {expected:X}")
        transitions += before != after
    return transitions


def overlap():
    # Schedule one 56-bit overflow (wrapped result zero) and a second
    # writer. FL0 writes have priority, ordinary ALU writes affect only AZ..AV.
    code = []
    expected, reads = {0: 0}, {}
    for gap in range(5):
        for writer in ("set fl0,0xa509", "add r16,r1,r1"):
            start = len(code)
            code += ["set fl0,0", "nop", "nop", "nop", "mul.s8 acr0,r1,r1"]
            code += ["nop"]*gap + [writer] + ["nop"]*5 + ["move r17,fl0"] + ["nop"]*5
            expected[start+3] = 0
            expected[start+8] = 0x90
            # With zero gap both operations retire on the same edge.
            expected[start+8+gap] = 0xa509 if writer.startswith("set") else 0x9d
            reads[start+16+gap] = 0xffa509 if writer.startswith("set") else 0x9d
    return assemble("\n".join([".reg r1,-8388608", *code])), expected, reads


def check_overlap(frames, expected, reads):
    flags = transitions = 0
    for frame in frames:
        updated = expected.get(frame.cycle, flags)
        transitions += flags != updated
        flags = updated
        if frame.values[48] != f"{flags:04X}":
            raise RuntimeError(f"overlap CLK {frame.cycle} FL0 {frame.values[48]} 预期 {flags:04X}")
    for cycle, value in reads.items():
        if frames[cycle].values[17] != f"{value:06X}":
            raise RuntimeError(f"overlap CLK {cycle} FL0 读回不一致")
    return transitions


def verify(cross=False, report=None, seed=20261225):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-flags-") as tmp, Simulation(assemble("nop"), "compare") as sim:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None

        def compare_program(label, image, check):
            sim.reset(image)
            frames = [sim.frame, *sim.run(len(image.words)+12)]
            if not sim.reason or len(frames) <= len(image.words):
                raise RuntimeError(f"{label} 未正常结束")
            changes = check(frames)
            raw = reference_trace(work, iv, image, sim.frame.cycle)
            compare_trace(frames, raw)
            if vl:
                compare_known(raw, reference_trace(work, vl, image, sim.frame.cycle))
            count = sum(word != 0x81000000 for word in image.words.values())
            rows.append(dict(case=label, instructions=count, transitions=changes,
                             frames=len(frames), seed=seed, backend="Icarus+Verilator" if cross else "Icarus"))

        for label, setup, ops in programs(seed):
            image, checks = scheduled(setup, ops)
            compare_program(label, image, lambda frames: check_frames(label, frames, checks))
        image, expected, reads = overlap()
        compare_program("overlap", image, lambda frames: check_overlap(frames, expected, reads))
    if report:
        with report.open("w", encoding="utf8", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=rows[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cross", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--seed", type=int, default=20261225)
    args = parser.parse_args()
    rows = verify(args.cross, args.report, args.seed)
    print(rows[0]["backend"], len(rows), "programs",
          {k: sum(r[k] for r in rows) for k in ("instructions", "transitions", "frames")})
