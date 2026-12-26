"""Compare the original and guarded IRQ interface with identical images and pin schedules."""
import argparse
from collections import Counter
import csv
from pathlib import Path
import tempfile

from .engine import TOOLS
from .interrupts import Pulse, VECTORS, activity, capture_pins, diagnose
from .verify_interrupts import compare, program
from .verify_irq_bursts import check as check_original, trials
from .verify_top import compile_top
from .verify_verilator import compile_verilator


def expected(case):
    """Predict ACKs and deferrals from pin timing for the short ISR in program()."""
    pin, start, width = case.pulses[0]
    period = 10 + (pin >= 2)
    acks = [start + (6 if case.sleep else 4)]
    held = []
    if case.level:
        # The synchronized request must still be active when RETI releases the source.
        while acks[-1] + period - 1 < start + width + 3:
            held.append(acks[-1] + period - 1)
            acks.append(held[-1] + 2)
    elif case.pulses[1][1] > start + 1:
        for _, tick, _ in case.pulses[1:]:
            # One pending flag per source, cleared by hardware or by the ISR.
            if tick + 2 < acks[-1] + (3 if pin < 2 else 8):
                continue
            if tick + 4 <= acks[-1] + period:
                held.append(acks[-1] + period - 1)
                acks.append(held[-1] + 2)
            else:
                acks.append(tick + 4)
    return acks, held


def check_guard(case, raw, frames):
    baseline = check_original(case, raw[:101])
    acks, held = expected(case)
    pin = case.pulses[0][0]
    target = VECTORS[pin]
    count = len(acks)
    stats = activity(frames)
    last = frames[-1]
    writes = [f for f in frames if f.dm == 2]
    reads = [f for f in frames if f.dm == 1]
    changes = [b.r6-a.r6 for a, b in zip(frames, frames[1:]) if a.r6 != b.r6]
    resume = 0x88 if case.sleep else 0x95
    stack = [(case.sp, resume)]
    for prev, cur in zip(acks, acks[1:]):
        resume += max(0, cur-prev-(11 + (pin >= 2)))
        stack.append((case.sp, resume))
    # A level withdrawn before the delayed handshake can leave the native
    # controller idle even though the core accepted the buffered request.
    buffered = [t+4 for t in held if case.level and case.pulses[0][1]+case.pulses[0][2]+3 <= t+2]
    checks = {
        "issues": (diagnose(frames), []),
        "window": (stats["window_open"], False),
        "guard": ([(f.clk, f.guard) for f in frames if 0 < f.guard < 4],
                  [(t+i, i+1) for t in held for i in range(3)]),
        "in service": ([f.clk for f in frames if f.guard == 4],
                       [t for push in buffered for t in range(push-1, push+7)]),
        "buffered": (stats["buffered_pushes"], buffered),
        "busy": ([f.busy for f in writes], [int(a+2 not in buffered) for a in acks]),
        "acks": ([f.clk for f in frames if f.ack], [t for a in acks for t in (a, a+1)]),
        "push": ([(f.clk, f.sp, f.fetch) for f in writes], [(a+2, case.sp+1, target) for a in acks]),
        "saved": ([(f.addr, f.data) for f in writes], stack),
        "pop": ([(f.addr, f.data) for f in reads], stack),
        "RETI": ([f.clk for f in frames if f.clear], [a+8+(pin >= 2) for a in acks]),
        "pairs": (stats["pins"][f"INT{pin}"]["returns"], count),
        "ISR": ([getattr(last, f"r{i}") for i in range(6)], [count if i == pin else 0 for i in range(6)]),
        "main": (changes, list(range(1, 33))),
        "end": ((last.r6, last.r7, last.sp, last.busy), (528, 77, case.sp, 0)),
    }
    if not baseline["risk"]:
        checks["service count"] = (count, baseline["services"])
    if case.level:
        checks["level timing"] = (stats["edge_timing"], None)
    else:
        timing = stats["edge_timing"]
        starts = [t for _, t, _ in case.pulses]
        if starts[1] == starts[0]+1:
            starts = starts[:1]
        if not timing:
            raise RuntimeError(f"{case.name} missing edge timing")
        checks["timed edges"] = ([t for r in timing for t in (r["start"], *r["merged"])], starts)
        checks["timed vectors"] = ([r["vector_clk"] for r in timing], [t+2 for t in acks])
        checks["first latency"] = (timing[0]["latency"], 8 if case.sleep else 6)
    for name, (got, want) in checks.items():
        if got != want:
            raise RuntimeError(f"{case.name} · {name} · 实测 {got} · 预期 {want}")
    for before, after in zip(raw, frames, strict=True):
        if before.pins != after.pins or ((not held or before.clk < held[0]) and before != after):
            raise RuntimeError(f"{case.name} CLK {before.clk} 引脚不同或提前干预")
    return dict(case=case.name, frames=len(frames), risk=baseline["risk"], raw_ack=baseline["ack"],
                raw_services=baseline["services"], raw_r6=baseline["r6"], raw_sp=baseline["sp"],
                deferred=" ".join(map(str, stats["deferred"])), ack=" ".join(map(str, acks)),
                buffered=" ".join(map(str, buffered)), services=count, returns=len(reads),
                r6=last.r6, sp=f"{last.sp:04X}")


def verify(cross=False, report=None):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-guard-") as tmp:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for case in trials():
            image = program(case)
            pulses = tuple(Pulse(*p) for p in case.pulses)
            runs = []
            for guard in (False, True):
                frames = capture_pins(work, iv, image, pulses, 150, guard=guard)
                if vl:
                    compare(case, frames, capture_pins(work, vl, image, pulses, 150, guard=guard))
                runs.append(frames)
            row = check_guard(case, *runs)
            row["backend"] = "Icarus+Verilator" if cross else "Icarus"
            rows.append(row)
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
    print(rows[0]["backend"], len(rows), "cases,", 2*sum(r["frames"] for r in rows), "frames")
    print(Counter((r["risk"] or "NONE", bool(r["deferred"]), bool(r["buffered"])) for r in rows))
