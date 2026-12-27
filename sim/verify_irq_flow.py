"""Interrupt a delay slot or REP at successive clocks and check every main write."""
import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from pathlib import Path
import tempfile

from .assembler import assemble_scheduled
from .engine import TOOLS
from .interrupts import Pulse, activity, capture_pins, diagnose
from .verify_interrupts import compare
from .verify_top import compile_top
from .verify_verilator import compile_verilator


@dataclass(frozen=True)
class Flow:
    kind: str
    size: int
    nested: bool
    sp: int = 255
    main: int = 128

    @property
    def name(self):
        return f"{self.kind}{self.size}_{'nested' if self.nested else 'leaf'}"

    def program(self):
        lines = [".reg r8,5", ".reg r9,256", ".dm0 255,main,dest",
                 "jmp main", ".org 3", "addn r0,r0,1"]
        if self.nested:
            lines += ["call outer", "addn r0,r0,2", "reti", ".org 32",
                      "outer: addn r1,r1,3", "call inner", "addn r1,r1,4", "ret",
                      "inner: ld r3,dm0(256)", "addn r2,r2,5", "ret"]
        else:
            lines += ["reti"]
        lines += [f".org {self.main}", f"main: set sp,{self.sp}",
                  "set int_priority,5", "set int_en,0x9000", "ld r5,dm0(r9)",
                  "move r4,acr0", "addn r4,r4,1"]
        lines += [f"addn r6,r6,{i}" for i in range(5, 13)]
        if self.kind == "jmp":
            lines += [f"jmp.d{self.size} r5"]
            lines += [f"addn r6,r6,{i}" for i in range(13, 19)]
        else:
            lines += [f"rep {self.size},r8"]
            lines += [f"addn r6,r6,{i}" for i in range(13, 13+self.size)]
        lines += ["dest: addn r6,r6,19"]
        lines += [f"addn r6,r6,{i}" for i in range(20, 32)]
        # Reproduce the historical IRQ input timing, including the MOVE gap.
        return assemble_scheduled("\n".join(lines + ["set r7,77", "park: jmp park"]))

    def writes(self):
        body = list(range(13, 13+self.size))
        return list(range(5, 13)) + body*(5 if self.kind == "rep" else 1) + list(range(19, 32))


def cases():
    for nested in (False, True):
        for kind, sizes in (("jmp", range(4)), ("rep", (1, 2, 3, 5))):
            for size in sizes:
                yield Flow(kind, size, nested)


def writes(frames):
    return [b.r6-a.r6 for a, b in zip(frames, frames[1:]) if a.r6 != b.r6]


def check(case, pulse, baseline, raw, guarded):
    def expect(key, got, want):
        if got != want:
            raise RuntimeError(f"{case.name} {pulse} {key}: {got} != {want}")

    expected = case.writes()
    expect("control writes", writes(baseline), expected)
    target = case.main + 16 + (6 if case.kind == "jmp" else case.size)
    expect("table", (baseline[-1].r5, baseline[-1].r7), (target, 77))
    request = pulse.start + 3
    # The first issue is at tick 19. JMP occupies the following three clocks.
    # REP leaves the controller once the last pass no longer needs a back edge.
    end = 20 + (3 if case.kind == "jmp" else 4*case.size)
    overlap = 20 <= request < end
    ready = end if overlap else request
    code = "BRANCH_OVERLAP" if case.kind == "jmp" else "REP_OVERLAP"
    expect("diagnostic", [issue.code for issue in diagnose(raw)], [code] if overlap else [])
    expect("guard diagnostics", diagnose(guarded), [])
    expect("guard hold", [f.clk for f in guarded if f.guard == 1], list(range(request, ready)))
    expect("pins", [f.pins for f in guarded], [f.pins for f in raw])
    if not overlap:
        compare(case, raw, guarded)
    for frames, tick in ((raw, request), (guarded, ready)):
        last = frames[-1]
        expect("acks", [f.clk for f in frames if f.ack], [tick+1, tick+2])
        expect("entry", (frames[tick+3].fetch, frames[tick+5].pc), (3, 3))
        expect("ISR", (last.r0, last.r1, last.r2, last.r3),
               (3, 7, 5, target) if case.nested else (1, 0, 0, 0))
        expect("main", (last.r4, last.r5, last.sp, last.busy), (1, target, case.sp, 0))
        expect("clear", sum(f.clear for f in frames), 1)
        expect("paired returns", activity(frames)["pins"]["INT0"]["returns"], 1)
        # A broken return can still balance SP. Check each DM1 word, including
        # the two direct calls within the ISR, then the first resumed decode.
        stack = [frames[tick+3].data] + ([5, 34] if case.nested else [])
        accesses = [f for f in frames if f.dm]
        pushes = [(case.sp+i, pc) for i, pc in enumerate(stack)]
        expect("stack", [(f.dm, f.addr, f.data) for f in accesses],
               [(2, *item) for item in pushes] + [(1, *item) for item in reversed(pushes)])
        if frames is guarded or not overlap:
            expect("save", stack[0], baseline[tick].pc)
            resume = frames[accesses[-1].clk+3]
            expect("resume", (resume.pc, resume.ir, resume.bubble), (stack[0], baseline[tick].ir, 0))
            expect("R6 writes", writes(frames), expected)
            expect("finish", (last.r6, last.r7), (sum(expected), 77))
    failed = writes(raw) != expected or raw[-1].r7 != 77
    return dict(case=case.name, pulse=pulse.start, issue=code if overlap else "",
                original="DIFF" if failed else "PASS", original_r6=raw[-1].r6,
                finished=int(raw[-1].r7 == 77), expected=sum(expected), guarded_r6=guarded[-1].r6,
                deferred=ready-request, resume=baseline[ready].pc, frames=len(raw)+len(guarded))


def verify(cross=False, report=None):
    rows = []
    TOOLS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-flow-") as tmp:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for case in cases():
            image = case.program()

            def run(pulses, guard=False):
                frames = capture_pins(work, iv, image, pulses, 115, guard=guard)
                if vl:
                    compare(case, frames, capture_pins(work, vl, image, pulses, 115, guard=guard))
                return frames

            baseline = run([])
            duration = 3 if case.kind == "jmp" else 4*case.size
            for start in range(15, 19+duration):
                pulse = Pulse(0, start, 1)
                row = check(case, pulse, baseline, run([pulse]), run([pulse], True))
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
    print(len(rows), "cases", sum(r["frames"] for r in rows), "stimulated frames",
          Counter((r["issue"], r["original"]) for r in rows))
