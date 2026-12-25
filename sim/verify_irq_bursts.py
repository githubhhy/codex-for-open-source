"""Check repeated level requests and closely spaced edges on the original top."""
import argparse
from collections import Counter
import csv
from pathlib import Path
import tempfile

from .engine import TOOLS
from .interrupts import activity, diagnose
from .verify_interrupts import Case, VECTORS, capture, compare, program
from .verify_top import compile_top
from .verify_verilator import compile_verilator


def trials():
    for sleep in (False, True):
        mode = "sleep" if sleep else "run"
        for pin in range(6):
            mask = 0x8000 | (0x1000 >> pin)
            if pin < 2:
                for width in (*range(7, 27), 40):
                    yield Case(f"level_{mode}_{pin}_w{width}", mask, ((pin, 22, width),), (),
                               sleep=sleep, priority=0, level=True)
            for n in (2, 3):
                for gap in range(1, 17):
                    pulses = tuple((pin, 22+i*gap, 1) for i in range(n))
                    yield Case(f"edge_{mode}_{pin}_n{n}_g{gap}", mask, pulses, (), sleep=sleep)


def expected(case):
    """Timing model for this particular ADDN / [flag clear] / RETI test program."""
    pin = case.pulses[0][0]
    first = 28 if case.sleep else 26
    period = 10 if pin < 2 else 11
    acks = [first]
    if case.level:
        # Request deassertion is three external ticks after the low pulse ends.
        end = 22 + case.pulses[0][2] + 3
        while len(acks) < 3 and acks[-1]+period <= end:
            acks.append(acks[-1]+period)
        if end == acks[-1]:
            return acks, "SHORT_ACK"
    elif case.pulses[1][1] > 23:  # adjacent active ticks form one physical pulse
        for _, start, _ in case.pulses[1:]:
            # Pending is one bit. INT0/1 get delayed automatic clear, the other
            # vectors explicitly clear the flag with a SET in the handler.
            if start+2 >= acks[-1] + (3 if pin < 2 else 8):
                acks.append(max(start+4, acks[-1]+period))
    # Regression for a second immediate re-entry after two full returns.
    miss = len(acks) == 3 and acks[-1] == first + 2*period
    return acks, "VECTOR_MISS" if miss else ""


def check(case, frames):
    pin = case.pulses[0][0]
    target = VECTORS[pin]
    acks, risk = expected(case)
    pushes = len(acks) - (risk == "SHORT_ACK")
    services = pushes - (risk == "VECTOR_MISS")
    actual = activity(frames)
    events = actual["responses"]
    stats = actual["pins"][f"INT{pin}"]
    notes = [n["code"] for n in actual["notes"]]
    issues = diagnose(frames)
    starts = [t for _, t, _ in case.pulses]
    if len(starts) > 1 and starts[1] == starts[0]+1:
        starts = starts[:1]
    expected_notes = []
    if case.level and services > 1:
        expected_notes.append("LEVEL_REPEAT")
    if not case.level and services < len(starts) and not risk:
        expected_notes.append("EDGE_COALESCED")
    if risk == "VECTOR_MISS":
        expected_notes.append("WINDOW_OPEN")
    last = frames[-1]
    # Independent observations: handler counters, stack bus, RETI pulses and
    # program writes. Do not use the classifier to infer architectural results.
    writes = [f for f in frames if f.dm == 2]
    reads = [f for f in frames if f.dm == 1]
    changes = [b.r6-a.r6 for a, b in zip(frames, frames[1:]) if a.r6 != b.r6]
    expected_changes = list(range(1, 33))
    if risk and len(acks) == 3:
        expected_changes.remove(3 if case.sleep else 16)
    resume = 0x88 if case.sleep else 0x95
    # After RETI the earliest two request times replay the same program word.
    # Later requests must save the advanced PC, not the first return address.
    saved = [(case.sp, resume)]
    for previous, current in zip(acks, acks[1:services]):
        resume += max(0, current - previous - (11 + (pin >= 2)))
        saved.append((case.sp, resume))
    checks = {
        "starts": (stats["starts"], starts),
        "acks": ([event["ack"] for event in events], acks),
        "pushes": ([f.clk for f in writes], [a+2 for a in acks[:pushes]]),
        "stack": ([(f.addr, f.data) for f in writes[:services]], saved),
        "pop": ([(f.addr, f.data) for f in reads], saved),
        "vectors": ([f.fetch for f in writes[:services]], [target] * services),
        "RETI": ([f.clk for f in frames if f.clear], [a+8+(pin >= 2) for a in acks[:services]]),
        "ISR": ([getattr(last, f"r{i}") for i in range(6)], [services if i == pin else 0 for i in range(6)]),
        "main": (changes, expected_changes),
        "end": ((last.r7, last.sp, last.busy), (77, case.sp+pushes-services, pushes-services)),
        "counts": ((stats["pushes"], stats["vector_fetches"], stats["returns"]), (pushes, services, services)),
        "issues": ([(i.code, i.clk) for i in issues], [(risk, acks[-1]+2*(risk == "VECTOR_MISS"))] if risk else []),
        "notes": (notes, expected_notes),
    }
    for name, (got, want) in checks.items():
        if got != want:
            raise RuntimeError(f"{case.name} · {name} · 实测 {got} · 预期 {want}")
    return dict(case=case.name, frames=len(frames), starts=" ".join(map(str, starts)),
                ack=" ".join(str(e["ack"]) for e in events), pushes=len(writes),
                services=getattr(last, f"r{pin}"), returns=len(reads), sp=f"{last.sp:04X}", r6=last.r6,
                risk=risk, notes=" ".join(notes))


def verify(cross=False, report=None):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-burst-") as tmp:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for case in trials():
            image = program(case)
            frames = capture(work, iv, case, image)
            if vl:
                compare(case, frames, capture(work, vl, case, image))
            row = check(case, frames)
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
    print(rows[0]["backend"], len(rows), "cases,", sum(r["frames"] for r in rows), "frames")
    print(Counter(r["risk"] or "NONE" for r in rows))
    print(Counter(r["notes"] or "NONE" for r in rows))
