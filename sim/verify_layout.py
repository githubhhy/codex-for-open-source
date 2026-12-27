"""Exercise compiler-inserted spacing across IRQ returns and computed PM entries."""
import argparse
import csv
from dataclasses import dataclass
from pathlib import Path
from random import Random
import tempfile

from .assembler import assemble_scheduled
from .engine import TOOLS
from .interrupts import Pulse, VECTORS, activity, capture_pins, diagnose
from .verify_interrupts import compare
from .verify_top import compile_top
from .verify_verilator import compile_verilator


@dataclass(frozen=True)
class Layout:
    pin: int
    call: bool
    op: str
    main: int
    sp: int
    x: int
    y: int
    gap: int

    @property
    def name(self):
        return f"INT{self.pin}_{'call' if self.call else 'jmp'}_{self.op}"

    def source(self):
        # All four forms address base+1. The base itself moves when scheduling
        # the main program, and the first word at the target must be a NOP.
        inputs = {
            "addn": ("base", "r4,1"),
            "add": ("base", "r4,r8"),
            "subn": ("-1", "base,r4"),
            "sub": ("base", "r4,r9"),
        }
        initial, operands = inputs[self.op]
        lines = [f".reg r1,{self.x}", f".reg r2,{self.y}", f".reg r4,{initial}",
                 ".reg r8,1", ".reg r9,-1", "jmp main", f".org {VECTORS[self.pin]}",
                 "move.s7 r0,acr0", "addn r0,r0,1"]
        if self.pin >= 2:
            lines.append("set int_flag,0")
        lines += ["reti", f".org {self.main}", f"main: set sp,{self.sp}", "set int_priority,5",
                  f"set int_en,{0x8000 | (0x1000 >> self.pin)}", "mul acr0,r1,r2",
                  f"{self.op} r5,{operands}", "nop", "nop", "nop", "move.s7 r3,acr0",
                  "addn r6,r3,2", *(["nop"]*self.gap), "sleep", "addn r6,r6,3", "addn r6,r6,4",
                  "resume: addn r6,r6,5", "call.d3 r5" if self.call else "jmp.d3 r5",
                  "nop", "nop", "move.s7 r2,acr0", "back: addn r6,r6,6", "jmp park",
                  "base: nop", "target: addn r7,r2,7", "ret" if self.call else "jmp park",
                  "park: jmp park"]
        return "\n".join(lines)


def cases(seed):
    rng = Random(seed)
    for pin in range(6):
        for call in (False, True):
            for op in ("addn", "add", "subn", "sub"):
                yield Layout(pin, call, op, rng.randrange(96, 1350), rng.randrange(16, 1536),
                             rng.randrange(2, 40), rng.randrange(2, 40), rng.randrange(7))


def check(case, image, frames):
    def expect(field, actual, wanted):
        if actual != wanted:
            raise RuntimeError(f"{case.name} {field}: {actual} != {wanted}")

    # Word counts and stack data are independent of the compiler's symbol map.
    vector = VECTORS[case.pin]
    resume = case.main + 14 + case.gap
    back, target = resume + 5, resume + 8
    slots = [vector+1, case.main+9, target]
    expect("NOP", sorted(set(image.words)-set(image.lines)), slots)
    expect("addresses", [image.symbols[k] for k in ("main", "resume", "back", "target")],
           [case.main, resume, back, target])
    expect("issues", diagnose(frames), [])
    events = activity(frames)
    expect("window", events["window_open"], False)
    expect("responses", len(events["responses"]), 1)
    expect("vector", events["responses"][0]["fetch"], vector)
    stack = [resume, back] if case.call else [resume]
    expect("stack", [(f.dm, f.addr, f.data, f.sp) for f in frames if f.dm],
           [(op, case.sp, pc, case.sp+op-1) for pc in stack for op in (2, 1)])
    expect("clears", sum(f.clear for f in frames), 1)
    push = next(f.clk for f in frames if f.dm == 2)
    entry = push + 2
    restart = entry + 8 + int(case.pin >= 2)
    path = [(entry, vector), (restart, resume), (restart+1, resume+1),
            (restart+5, target), (restart+6, target+1)]
    if case.call:
        path.append((restart+12, back))
    for t, pc in path:
        f = frames[t]
        expect(f"CLK {t}", (f.edge, f.bubble, f.pc, f.ir), (1, 0, pc, image.words[pc]))
    last = frames[-1]
    product = case.x * case.y
    expect("registers", (last.r0, last.r2, last.r3, last.r5, last.r6, last.r7, last.sp, last.busy),
           (product+1, product, product, target, product+14+6*case.call, product+7, case.sp, 0))
    expect("R6 writes", [b.r6-a.r6 for a, b in zip(frames, frames[1:]) if a.r6 != b.r6],
           [product+2, 3, 4, 5] + ([6] if case.call else []))
    return dict(case=case.name, main=case.main, sp=case.sp, vector=vector, resume=resume,
                target=target, back=back if case.call else "", added_nops=len(slots),
                r6=last.r6, r7=last.r7, frames=len(frames))


def verify(cross=False, report=None, seed=20261226):
    rows = []
    TOOLS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-layout-") as tmp:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for case in cases(seed):
            image = assemble_scheduled(case.source())
            stimulus = [Pulse(case.pin, 32, 1)]
            frames = capture_pins(work, iv, image, stimulus, 100)
            if vl:
                compare(case, frames, capture_pins(work, vl, image, stimulus, 100))
            row = check(case, image, frames)
            rows.append(dict(row, seed=seed, backend="Icarus+Verilator" if cross else "Icarus"))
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
    print(rows[0]["backend"], len(rows), "layouts", sum(row["frames"] for row in rows), "frames")
