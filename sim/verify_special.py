"""Check special-function instructions and measure packed-result approximation error."""
import argparse
import csv
import math
from pathlib import Path
from random import Random
import tempfile

from .assembler import assemble
from .engine import NAMES, Simulation, TOOLS
from .golden import MASK, signed, special
from .verify_top import compare_trace, compile_top, reference_trace
from .verify_verilator import compare_known, compile_verilator

OPS = ("sqrt", "exp", "log2", "recip", "ledl")
BATCH = 224


def groups(seed):
    rng = Random(seed)
    # Test both endpoints of each normalization bin. SQRT has separate
    # correction paths for even and odd leading positions.
    for op in ("sqrt", "log2", "recip"):
        for lead in ((22, 23) if op == "sqrt" else (22,)):
            width = 1 << (lead-9)
            for kind, tail in (("grid", 0), ("tail", width-1)):
                yield op, f"{kind}_{lead}", [(512+i)*width + tail for i in range(512)]
    # All 64 x 64 combinations of fractional factors, spanning all exponents.
    yield "exp", "fraction", [(i % 64 << 12) | i for i in range(4096)]
    for op in OPS:
        if op == "exp":
            points = [0, 1, 63, 64, 65, 2048, 4095, 4096, 4097]
            points += [(e << 12)+d for e in (31, 32, 33, 63, 64) for d in (-1, 0, 1)]
            points += [rng.randrange(1 << 18) for _ in range(64)]
        else:
            points = [(1 << e)+d for e in range(47) for d in (-1, 0, 1)]
            points += [rng.randrange(1 << 47) for _ in range(64)]
        points += [(1 << 47)-1, 1 << 47, (1 << 47)+1, (1 << 48)-1]
        yield op, "boundary", sorted(set(points))


def program(op, inputs, flags):
    # DBLLD loads the upper and lower words. The following MOVEL constructs
    # the same signed pair in ACR0, then all four source/destination paths run.
    setup = [f".dm{bank} 0," + ",".join(str((v >> shift) & MASK) for v in inputs)
             for bank, shift in enumerate((24, 0))]
    body = ["dblld r0,dm0(ar2++),r1,dm1(ar3++)", "movel acr0,r0:r1",
            f"{op} r2,r0:r1", f"{op} acr1,r0:r1", f"{op} r3,acr0", f"{op} acr2,acr0"]
    return assemble("\n".join(setup + [f"set fl0,{flags}", "nop", "nop"] + body*len(inputs)))


def check_frames(op, inputs, flags, frames):
    packed = []
    for i, raw in enumerate(inputs):
        base = 3 + 6*i
        operand = signed(raw, 48)
        short, long = special(op, operand)
        arithmetic_flags = (flags & ~0x30) | ((operand < 0) << 5) | ((operand == 0) << 4)
        result_flags = (flags & ~0x30) | ((long == 0) << 4)
        for offset, values in (
            (4, {0: raw >> 24, 1: raw & MASK}),
            (5, {32: operand % (1 << 56), 48: arithmetic_flags}),
            (6, {48: arithmetic_flags}),
            (7, {2: short, 33: long, 48: result_flags}),
            (8, {48: result_flags}),
            (9, {3: short, 34: long, 48: result_flags}),
        ):
            frame = frames[base+offset]
            for reg, expected in values.items():
                got = frame.values[reg]
                if NAMES[reg] in frame.unknown or int(got, 16) != expected:
                    raise RuntimeError(f"{op} {raw:012X} CLK {frame.cycle} {NAMES[reg]} "
                                       f"实测 {got} 预期 {expected:X}")
        packed.append(int(frames[base+7].values[2], 16))
    return packed


def error(op, raw, packed):
    """Q14 error in the normalized mantissa, plus relative error of the decoded GPR.
    LOG2 uses absolute error in log2 units as its second metric.
    """
    if op == "ledl" or raw >= 1 << 47 or (not raw and op != "exp") or (op == "exp" and raw >= 1 << 18):
        return None
    exponent, mantissa = packed >> 18, packed & 0x7fff
    if op == "log2":
        delta = abs((exponent + mantissa / 16384) - math.log2(raw))
        return delta*16384, delta
    if op == "sqrt":
        ideal = math.sqrt(raw)
    elif op == "recip":
        ideal = (1 << 48) / raw
    else:
        ideal = 2 ** (raw / 4096)
    exact = math.ldexp(ideal, 14-exponent)
    return abs(mantissa-exact), abs(mantissa/exact-1)


def verify(cross=False, report=None, seed=20261225):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-special-") as tmp, Simulation(assemble("nop"), "compare") as sim:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for op, kind, points in groups(seed):
            errors = []
            cycles = capped = 0
            for start in range(0, len(points), BATCH):
                inputs = points[start:start+BATCH]
                flags = 0xa509 | (((start//BATCH) % 4) << 6)
                image = program(op, inputs, flags)
                sim.reset(image)
                frames = [sim.frame, *sim.run(len(image.words)+12)]
                if not sim.reason or len(frames) != len(image.words)+8:
                    raise RuntimeError(f"{op} {kind} 未正常结束")
                packed = check_frames(op, inputs, flags, frames)
                raw = reference_trace(work, iv, image, sim.frame.cycle)
                compare_trace(frames, raw)
                if vl:
                    compare_known(raw, reference_trace(work, vl, image, sim.frame.cycle))
                cycles += len(frames)
                for value, result in zip(inputs, packed, strict=True):
                    if op in ("exp", "recip") and result >> 18 > 32:
                        capped += 1
                    metrics = error(op, value, result)
                    if metrics is not None:
                        errors.append((*metrics, value))
            # Track precision separately from agreement with quantized hardware.
            worst = max(errors, default=None)
            rows.append(dict(op=op, group=kind, inputs=len(points), frames=cycles,
                             shift_capped=capped, measured=len(errors),
                             max_q14_error=f"{worst[0]:.8f}" if worst else "",
                             worst_q14_input=f"{worst[2]:012X}" if worst else "",
                             metric=("absolute_log2" if op == "log2" else "relative") if errors else "",
                             max_error=f"{max(v[1] for v in errors):.10g}" if errors else "",
                             seed=seed, backend="Icarus+Verilator" if cross else "Icarus"))
            print(op, kind, len(points), "inputs", cycles, "frames", flush=True)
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
    print(rows[0]["backend"], {k: sum(r[k] for r in rows) for k in ("inputs", "frames", "shift_capped")})
