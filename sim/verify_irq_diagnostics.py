"""Check simulator diagnostics against observed program effects on the original top."""
import argparse
from collections import Counter
import csv
from pathlib import Path
import tempfile

from .engine import TOOLS
from .interrupts import Pulse, alternative, capture_pins, diagnose
from .verify_interrupts import Case, cases, check, compare, program
from .verify_top import compile_top
from .verify_verilator import compile_verilator


def trials():
    # Service counts are independent of the handshake classifier.
    for case in cases():
        counts = Counter(s.pin for s in case.services)
        if case.status == "HAZARD":
            counts[case.pulses[0][0]] = 1
        yield case, counts, max([100] + [s.pop + 45 for s in case.services])
    for pin in (0, 1):
        for sleep, starts in [(False, (10, 15, 27, 37)), (True, (10, 16, 39, 80))]:
            for start in starts:
                mode = "sleep" if sleep else "run"
                case = Case(f"short_{mode}_{pin}_t{start}", 0x8000 | (0x1000 >> pin),
                            ((pin, start, 3 if sleep else 1),), (), sleep, priority=0, level=True)
                yield case, Counter([pin]), max(100, start+58)
    for start in range(25, 46):
        case = Case(f"priority_t{start}", 0x9800, ((0, 22, 3), (1, start, 1)),
                    (), priority=0x805, nested=True, sp=0xFF)
        # Keep the same observation window as the original preemption sweep.
        yield case, Counter([0, 1]), max(100, start+56)


def effects(case, counts, frames):
    problems = []
    last = frames[-1]
    expected = list(range(1, 33)) if not case.sleep or counts or case.level else []
    deltas = [b.r6-a.r6 for a, b in zip(frames, frames[1:]) if b.r6 != a.r6]
    if deltas != expected or last.r7 != (77 if expected else 0):
        problems.append("MAIN")
    if any(getattr(last, f"r{i}") != counts[i] for i in range(6)):
        problems.append("ISR")
    stack = []
    pushes = 0
    balanced = True
    for f in frames:
        if f.dm == 2:
            balanced &= f.addr == case.sp + len(stack)
            stack.append((f.addr, f.data))
            pushes += 1
        elif f.dm == 1 and (not stack or stack.pop() != (f.addr, f.data)):
            balanced = False
    if not balanced or stack or pushes != sum(counts.values()) or last.sp != case.sp:
        problems.append("STACK")
    if last.busy != int(case.plain_ret) or last.req:
        problems.append("IRQ")
    return "+".join(problems) or "OK"


def verify(cross=False, report=None):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-irq-check-") as tmp:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        legacy = {c.name for c in cases()}
        for case, counts, limit in trials():
            image = program(case)

            def run(pulses):
                frames = capture_pins(work, iv, image, pulses, limit)
                if vl:
                    compare(case, frames, capture_pins(work, vl, image, pulses, limit))
                return frames

            pulses = tuple(Pulse(*p) for p in case.pulses)
            original = run(pulses)
            if case.name in legacy:
                check(case, image, original)
            issues = diagnose(original)
            observed = effects(case, counts, original)
            if bool(issues) != (observed != "OK"):
                raise RuntimeError(f"{case.name} 诊断与程序结果不符 · {issues} · {observed}")
            other = alternative(pulses, original, issues)
            if issues and not other:
                raise RuntimeError(f"{case.name} 缺少对照激励")
            replay = run(other) if other else None
            if replay and (diagnose(replay) or effects(case, counts, replay) != "OK"):
                raise RuntimeError(f"{case.name} 对照激励仍有风险 · {other} · {effects(case, counts, replay)}")
            rows.append(dict(case=case.name, frames=len(original), pulses=" ".join(map(str, pulses)),
                             effect=observed, risk=" ".join(i.code for i in issues),
                             clk=" ".join(str(i.clk) for i in issues),
                             r0=original[-1].r0, r1=original[-1].r1, r6=original[-1].r6,
                             replay_pulses=" ".join(map(str, other or ())),
                             replay_r0=replay[-1].r0 if replay else "",
                             replay_r1=replay[-1].r1 if replay else "",
                             replay_r6=replay[-1].r6 if replay else "",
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
    args = parser.parse_args()
    rows = verify(args.cross, args.report)
    print(rows[0]["backend"], len(rows), "cases,", sum(r["frames"] for r in rows), "original frames")
    print(dict(Counter(r["risk"] or "NONE" for r in rows)))
