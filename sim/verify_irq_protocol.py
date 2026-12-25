"""Check single-source IRQ delivery independently of the burst example's layout and timing."""
import argparse
from collections import Counter
import csv
from pathlib import Path
from random import Random
import tempfile

from .assembler import assemble
from .engine import TOOLS
from .interrupts import Pulse, VECTORS, activity, capture_pins, diagnose
from .verify_interrupts import Case, compare, program
from .verify_irq_diagnostics import effects, trials
from .verify_top import compile_top
from .verify_verilator import compile_verilator


def firmware(case, base, padding, operations, step):
    pin = case.pulses[0][0]
    code = ["jmp main", f".org {VECTORS[pin]}", f"addn r5,r5,{step}"]
    if pin >= 2:
        code.append("set int_flag,0")
    code += ["nop"] * padding
    code += ["addn r4,r4,1", "reti", f".org {base}", f"main: set sp,{case.sp}",
             f"set int_priority,{case.priority}", f"set int_en,{case.enable}",
             "nop", "nop", "sleep" if case.sleep else "nop"]
    code.extend(f"addn r{reg},r{reg},{value}" for reg, value in operations)
    return assemble("\n".join(code + ["set r1,99", "stop: jmp stop"]))


def check(case, frames, count, operations, step):
    pin = case.pulses[0][0]
    last = frames[-1]
    writes = [f for f in frames if f.dm == 2]
    reads = [f for f in frames if f.dm == 1]
    changes = [(i, b-a) for prev, cur in zip(frames, frames[1:])
               for i, (a, b) in enumerate(((prev.r2, cur.r2), (prev.r3, cur.r3)), 2) if a != b]
    # No timing formula. Every entry must use the same depth, then restore
    # the saved word before accepting the next entry, even when busy is zero.
    checks = {
        "writes": (changes, operations),
        "handlers": ((last.r4, last.r5), (count, count*step)),
        "stack": ([(f.dm, f.addr) for f in frames if f.dm], [(2, case.sp), (1, case.sp)]*count),
        "saved PC": ([f.data for f in reads], [f.data for f in writes]),
        "vectors": ([f.fetch for f in writes], [VECTORS[pin]]*count),
        "returns": (sum(f.clear for f in frames), count),
        "result": ((last.r1, last.sp, last.busy, last.guard), (99, case.sp, 0, 0)),
        "issues": (diagnose(frames), []),
        "open": (activity(frames)["window_open"], False),
    }
    for label, (got, want) in checks.items():
        if got != want:
            raise RuntimeError(f"{case.name} {label}: {got} != {want}")


def variants(run, seed):
    rng = Random(seed)
    for sleep in (False, True):
        for pin in range(6):
            for level in ([False, True] if pin < 2 else [False]):
                for padding in (0, 3, 9):
                    base = rng.randrange(192, 768)
                    sp = rng.randrange(64, 1400)
                    start = rng.randrange(18, 39)
                    step = rng.randrange(2, 25)
                    operations = [(rng.choice((2, 3)), rng.randrange(1, 65))
                                  for _ in range(rng.randrange(42, 65))]
                    enable = 0x8000 | (0x1000 >> pin)
                    priority = (0 if level else 5) | rng.choice((0, 0x1000 >> pin))
                    name = f"{'level' if level else 'edge'}_{'sleep' if sleep else 'run'}_{pin}_pad{padding}"
                    first = Pulse(pin, start, 5 if level else 1)
                    case = Case(name, enable, ((pin, start, first.width),), (), sleep=sleep,
                                sp=sp, priority=priority, level=level)
                    image = firmware(case, base, padding, operations, step)
                    raw = run(case, image, [first], False)
                    check(case, raw, 1, operations, step)
                    control = run(case, image, [first], True)
                    if control != raw:
                        raise RuntimeError(f"{name} unexpected change on isolated control")
                    # Measure an isolated service to place subsequent stimuli;
                    # this information is never passed to the simulator.
                    ack = next(f.clk for f in raw if f.ack)
                    clear = next(f.clk for f in raw if f.clear)
                    if level:
                        short = Pulse(pin, start, 3 if sleep else 1)
                        tests = [("drop", [short], 1),
                                 ("during", [short, Pulse(pin, ack+1, 1)], 1),
                                 ("held", [short, Pulse(pin, ack+1, clear-ack+2)], 2)]
                    else:
                        n = rng.randrange(3, 7)
                        series = [first] + [Pulse(pin, clear-3+i*(clear-ack+3), 1) for i in range(n-1)]
                        tests = [("train", series, n)]
                    for kind, pulses, count in tests:
                        frames = run(case, image, pulses, True)
                        check(case, frames, count, operations, step)
                        if not any(f.guard for f in frames):
                            raise RuntimeError(f"{name} {kind} did not exercise protection")
                        yield dict(case=name+"_"+kind, base=base, sp=sp, step=step,
                                   operations=len(operations), pulses=" ".join(map(str, pulses)),
                                   services=count, control_ack=ack, control_clear=clear,
                                   deferred=len(activity(frames)["deferred"]),
                                   buffered=len(activity(frames)["buffered_pushes"]))


def verify(cross=False, report=None, seed=20261225):
    TOOLS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-protocol-") as tmp:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None

        def run(case, image, pulses, guard, limit=260):
            frames = capture_pins(work, iv, image, pulses, limit, guard=guard)
            if vl:
                compare(case, frames, capture_pins(work, vl, image, pulses, limit, guard=guard))
            return frames

        rows = list(variants(run, seed))
        # Retain the original 20 short-ACK cases, including different arrival phases.
        short = 0
        for case, counts, limit in trials():
            if not (case.name.startswith("short_") or case.status == "HAZARD"):
                continue
            image = program(case)
            pulses = [Pulse(*p) for p in case.pulses]
            raw = run(case, image, pulses, False, limit)
            frames = run(case, image, pulses, True, limit)
            if ([i.code for i in diagnose(raw)] != ["SHORT_ACK"] or diagnose(frames)
                    or effects(case, counts, frames) != "OK" or activity(frames)["window_open"]):
                raise RuntimeError(f"{case.name} failed short request check")
            short += 1
        if short != 20:
            raise RuntimeError(f"expected 20 short requests, got {short}")
    for row in rows:
        row.update(seed=seed, backend="Icarus+Verilator" if cross else "Icarus")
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
    parser.add_argument("--seed", type=int, default=20261225)
    args = parser.parse_args()
    rows = verify(args.cross, args.report, args.seed)
    print(rows[0]["backend"], len(rows), "variants + 20 short requests",
          Counter(row["case"].rsplit("_", 1)[-1] for row in rows))
