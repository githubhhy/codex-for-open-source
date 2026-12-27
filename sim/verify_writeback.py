"""Compare GPR write ports, forwarding and NOP scheduling against source semantics."""
import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from pathlib import Path
from random import Random
import tempfile

from .assembler import assemble, assemble_scheduled
from .engine import NAMES, Simulation, TOOLS
from .golden import Reference
from .verify_top import compare_trace, compile_top, reference_trace
from .verify_verilator import compare_known, compile_verilator


@dataclass(frozen=True)
class Case:
    name: str
    setup: str
    producer: str
    consumer: str
    tail: str
    dest: int
    risk: str = ""
    second: int = -1
    late_consumer: bool = False

    @property
    def source(self):
        return self.setup + self.producer + "\n" + self.consumer + "\n" + self.tail


def cases(seed):
    rng = Random(seed)
    producers = {
        "move": "move {d},acr0", "false": "move.eq {d},acr0",
        "addh": "addl {d},acr0,r2.h", "addl": "addl {d},acr0,r2.l",
        "sub": "subl {d},r2.h,acr0", "addst": "addlst {d},r2.h,acr0,dm0(ar2++),r1",
        "substh": "sublst {d},r2.h,acr0,dm1(ar2++),r1",
        "substl": "sublst {d},r2.l,acr0,dm1(ar2++),r1",
        "pair": "ledl {d},r1:r2", "acr": "sqrt {d},acr0",
    }
    for name, instruction in producers.items():
        rd, first, second = rng.sample([0, *range(8, 32)], 3)
        if name == "move":
            rd, first, second = 31, 15, 0
        setup = (f".reg r1,{rng.randrange(10, 90)}\n.reg r2,7\n.reg r{rd},201\n"
                 f".reg r{first},202\n.reg r{second},203\n.dm0 0,{rng.randrange(300,400)}\n"
                 f".dm1 0,{rng.randrange(400,500)}\nset ar2,15\nset stp0,1\nset stp1,1\n"
                 "movel acr0,r1.h\nnop\nnop\nnop\nnop\nnop\n")
        producer = instruction.format(d=f"r{rd}")
        for overlap, a, b in (("none", first, second), ("first", rd, second), ("second", first, rd)):
            for op, consumer in (("dblld", f"dblld r{a},dm0(ar0++),r{b},dm1(ar1++)"),
                                 ("muldblld", f"muldblld acr2,r1,r2,r{a},r{b}")):
                # Probe the bypassed operand, then read the committed value.
                tail = f"addn r5,r{b},1\nnop\nnop\nnop\naddn r6,r{b},1"
                yield Case(f"{name}_{op}_{overlap}", setup, producer, consumer, tail, rd, "P6-DUAL", b)
        for op, inst in (("add", "add {d},r1,r2"), ("skip", "add.eq {d},r1,r2"),
                         ("ld", "ld {d},dm0(0)"), ("mulld", "mulld acr2,r1,r2,{d},dm1(ar1)"),
                         ("macld", "macld acr0,r1,r2,{d},dm0(ar0)")):
            yield Case(f"{name}_{op}", setup, producer, inst.format(d=f"r{rd}"),
                       f"nop\nnop\nnop\naddn r6,r{rd},1", rd)

    setup = (".reg r1,9\n.reg r2,7\n.reg r3,21\n.dm0 0,33\n.dm1 0,44\n.dm0 21,9\n.dm0 63,15\n"
             "mul acr0,r1,r2\nnop\nnop\nnop\nnop\n")
    for op, inst in (("add", "add r6,r3,1"), ("add_b", "add r6,r1,r3"), ("mul", "mul acr3,r3,r2"),
                     ("ld", "ld r6,dm0(r3)"), ("st", "st dm0(11),r3"), ("sr", "move ar2,r3"),
                     ("dblst0", "dblst dm0(ar0),r3,dm1(ar1),r2"),
                     ("dblst1", "dblst dm0(ar0),r2,dm1(ar1),r3"),
                     ("long", "addl r6,acr0,r3.h"), ("ledl", "ledl r6,r3:r2"),
                     ("addlst", "addlst r9,r1.h,acr0,dm0(ar2++),r3"),
                     ("mulld", "mulld acr2,r1,r3,r4,dm1(ar1)")):
        yield Case(f"read_{op}", setup, "move.s7 r3,acr0", inst, "", 3,
                   "MOVE-ST" if op == "st" else "P6-RAW", late_consumer=op in ("long", "ledl", "addlst"))


def snapshot(ref):
    state = {f"R{i}": v for i, v in enumerate(ref.r)}
    state.update({f"ACR{i}": v % (1 << 56) for i, v in enumerate(ref.acr)})
    state.update({k.upper(): v for k, v in ref.sr.items()})
    state.update({f"DM{bank}[{a}]": v for bank, data in enumerate(ref.dm) for a, v in data.items()})
    return state


def check(case, image, sim, frames):
    issue = len(assemble(case.setup).words)
    count = sum(image.padding.values())
    write = issue+5+count
    ref = Reference().run(case.setup + case.producer)
    live = ref.r[case.dest]
    before = ref.r.copy()
    ref.run(case.consumer)
    # Snapshot the simultaneous writes before any consumer of the load commits.
    at_write = ref.r.copy()
    ref.run(case.tail)
    expected = snapshot(ref)
    if case.risk and not count:
        if case.second >= 0:
            at_write[case.second] = before[case.second]
            ref.r[case.second] = before[case.second]
            ref.run(case.tail.splitlines()[-1])
        else:
            # Consumer reads its old operand, then the older operation commits.
            ref = Reference().run(case.setup + case.consumer)
            ref.r[case.dest] = live
            at_write = ref.r.copy()
    risks = list(sim.pipeline_risks.values())
    if [r["code"] for r in risks] != ([case.risk] if case.risk and not count else []):
        raise RuntimeError(f"{case.name} 运行提示 {risks}")
    if bool(image.warnings) != bool(risks):
        raise RuntimeError(f"{case.name} 静态提示 {image.warnings}")
    samples = [(issue+4, Reference().run(case.setup).r), (write+int(case.late_consumer), at_write)]
    if count or case.late_consumer:
        samples.append((issue+5, before))
    for t, regs in samples:
        observed = [int(v, 16) for v in frames[t].values[:32]]
        if observed != regs:
            raise RuntimeError(f"{case.name} CLK {t} R 差异 {[(i,a,b) for i,(a,b) in enumerate(zip(regs,observed)) if a!=b]}")
    actual = dict(zip(NAMES, (int(v, 16) for v in sim.frame.values)))
    actual.update({f"DM{b}[{a}]": int(v, 16) for b, bank in enumerate(sim.dm) for a,v in bank.items()})
    known = snapshot(ref)
    keys = set(expected) | set(known) | {k for k in actual if k.startswith("DM")}
    errors = {k: (known.get(k), actual.get(k)) for k in sorted(keys) if known.get(k) != actual.get(k)}
    if errors:
        raise RuntimeError(f"{case.name} 异常差异 {errors}")
    diff = {k: (expected.get(k), actual.get(k)) for k in sorted(keys) if expected.get(k) != actual.get(k)}
    if bool(diff) != bool(risks):
        raise RuntimeError(f"{case.name} 预期与实际风险不一致 {diff}")
    return diff


def verify(cross=False, report=None, seed=20261226):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-wb-") as tmp, Simulation(assemble("nop"), "compare") as sim:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for case in cases(seed):
            for mode in (("rtl_probe", "compiled") if case.risk else ("compiled",)):
                image = assemble(case.source) if mode == "rtl_probe" else assemble_scheduled(case.source)
                if sum(image.padding.values()) != int(mode == "compiled" and bool(case.risk)):
                    raise RuntimeError(f"{case.name} 调度间隔异常")
                sim.reset(image)
                frames = [sim.frame, *sim.run(100)]
                if not sim.reason:
                    raise RuntimeError(f"{case.name} 未结束")
                diff = check(case, image, sim, frames)
                raw = reference_trace(work, iv, image, sim.frame.cycle)
                compare_trace(frames, raw)
                if vl:
                    compare_known(raw, reference_trace(work, vl, image, sim.frame.cycle))
                rows.append(dict(case=case.name, mode=mode, frames=len(frames), dest=case.dest,
                                 second=case.second if case.second >= 0 else "",
                                 status="HAZARD" if diff else "PASS", expected_actual=str(diff) if diff else "",
                                 risk=case.risk if diff else "", nops=sum(image.padding.values()), seed=seed,
                                 backend="Icarus+Verilator" if cross else "Icarus"))
    if report:
        with report.open("w", encoding="utf8", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=rows[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--cross", action="store_true")
    parser.add_argument("--seed", type=int, default=20261226)
    args = parser.parse_args()
    rows = verify(args.cross, args.report, args.seed)
    print(rows[0]["backend"], Counter((r["mode"], r["status"]) for r in rows), sum(r["frames"] for r in rows), "frames")
