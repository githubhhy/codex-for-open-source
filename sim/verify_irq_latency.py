"""Measure edge delivery and coalescing across equivalent REP layouts."""
import argparse
import csv
from pathlib import Path
import tempfile

from .assembler import assemble
from .engine import TOOLS
from .interrupts import Pulse, VECTORS, activity, capture_pins, diagnose
from .verify_interrupts import compare
from .verify_irq_resources import Program, effects
from .verify_top import compile_top
from .verify_verilator import compile_verilator


def trials(p, blocks):
    # First possible delivery after REP, then the first pin tick that
    # survives both ACK strobes or the ISR's SET INT_FLAG,0.
    ready = 20 + 4*(p.count//blocks-1)
    cutoff = ready + (2 if p.pin < 2 else 7)
    yield "early", (17,)
    yield "middle", (18,)
    yield "last_busy", (ready-4,)
    yield "idle", (ready-3,)
    for delta in (-1, 0, 1):
        yield f"clear{delta:+d}", (18, cutoff+delta)
    yield "mixed", (18, 25, cutoff, cutoff+2)
    yield "train", (18, 58, 98, 138)
    yield "dense", (18, 38, 58, 78, 98, 118, 138)


def expected(p, blocks, starts):
    """Derive timing from instruction counts and pin clocks, without a trace."""
    period = 11 + (p.pin >= 2)
    stride = 1 + 4*(p.count//blocks)
    groups = []
    for start in starts:
        if groups and start+2 < groups[-1]["flag_clear"]:
            groups[-1]["merged"].append(start)
            continue
        offer = max(start+3, groups[-1]["ack"]-1+period if groups else 0)
        # Remove the time spent in prior handlers to locate the main PC.
        block, offset = divmod(offer-period*len(groups)-20, stride)
        if 0 <= block < blocks and offset < stride-5:
            offer += stride-5-offset
        groups.append(dict(pin=f"INT{p.pin}", start=start, merged=[], ack=offer+1,
                           vector_clk=offer+3, latency=offer+3-start,
                           flag_clear=offer+(4 if p.pin < 2 else 9)))
    return groups


def check(p, blocks, trial, base, frames):
    label, starts = trial
    groups = expected(p, blocks, starts)
    stats = activity(frames)
    period = 11 + (p.pin >= 2)
    name = f"INT{p.pin} {blocks} {label}"

    def expect(key, got, want):
        if got != want:
            raise RuntimeError(f"{name} {key}: {got} != {want}")

    expect("timing", stats["edge_timing"], groups)
    expect("risks", diagnose(frames), [])
    expect("main and stack", effects(p, frames), "OK")
    expect("services", frames[-1].r0, len(groups))
    expect("ACK", [f.clk for f in frames if f.ack], [r["ack"]+i for r in groups for i in (0, 1)])
    expect("RETI", [f.clk for f in frames if f.clear], [r["ack"]+period-3 for r in groups])
    for i, r in enumerate(groups):
        push = frames[r["vector_clk"]]
        pc = base[r["ack"]-1-period*i].pc
        expect("push", (push.dm, push.fetch, push.addr, push.data), (2, VECTORS[p.pin], p.sp, pc))
    return dict(pin=p.pin, blocks=blocks, rounds=p.count//blocks, trial=label,
                starts=" ".join(map(str, starts)), services=frames[-1].r0,
                merged=len(starts)-len(groups), max_latency=max(r["latency"] for r in groups),
                vectors=" ".join(str(r["vector_clk"]) for r in groups),
                last_write=next(f.clk for f in frames if f.r7 == 77),
                r6=frames[-1].r6, sp=frames[-1].sp, frames=len(frames))


def verify(cross=False, report=None):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-latency-") as tmp:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for pin in range(6):
            p = Program("loop", pin=pin)
            for blocks in (1, 4, 8):
                image = assemble(p.source(blocks))

                def run(starts):
                    pulses = [Pulse(pin, t, 1) for t in starts]
                    def capture(cmd):
                        return capture_pins(work, cmd, image, pulses, 299, guard=bool(starts))
                    frames = capture(iv)
                    if vl:
                        compare(p, frames, capture(vl))
                    return frames

                base = run(())
                if effects(p, base) != "OK":
                    raise RuntimeError(f"INT{pin} {blocks} blocks: invalid baseline")
                for trial in trials(p, blocks):
                    row = check(p, blocks, trial, base, run(trial[1]))
                    rows.append(dict(row, backend="Icarus+Verilator" if cross else "Icarus"))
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
    print(len(rows), "cases", sum(r["frames"] for r in rows), "stimulated frames")
