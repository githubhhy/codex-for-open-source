"""Interrupt live calls, returns, butterfly memory traffic and long hardware loops."""
import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from pathlib import Path
import tempfile

from .assembler import assemble_scheduled
from .engine import TOOLS
from .interrupts import Pulse, VECTORS, activity, capture_pins, diagnose
from .verify_interrupts import compare
from .verify_irq_flow import writes
from .verify_top import compile_top
from .verify_verilator import compile_verilator


def adds(values):
    return [f"addn r6,r6,{i}" for i in values]


@dataclass(frozen=True)
class Program:
    kind: str
    call: int = 0
    ret: int = 0
    count: int = 32
    sp: int = 255
    main: int = 128
    pin: int = 0

    @property
    def name(self):
        if self.kind == "stack":
            return f"call{self.call}_ret{self.ret}"
        if self.kind == "loop":
            return f"rep4x{self.count}"
        return self.kind

    def source(self, blocks=1):
        lines = ["jmp main", f".org {VECTORS[self.pin]}", "addn r0,r0,1",
                 *(["set int_flag,0"] if self.pin >= 2 else []), "reti",
                 f".org {self.main}", f"main: set sp,{self.sp}",
                 "set int_priority,5", f"set int_en,{0x8000 | (0x1000 >> self.pin)}"]
        if self.kind == "butterfly":
            lines += [".dm0 0,10,2", ".dm1 0,20,4", "set ar1,1", "set stp1,1",
                      "set r27,1", "set r26,0"]
        else:
            lines += ["nop"]*4
        lines += adds(range(1, 9))
        if self.kind == "stack":
            lines += [f"call.d{self.call} sub"] + adds(range(9, 13))
        elif self.kind == "butterfly":
            lines += ["butterfly.s7 4,4", *adds(range(9, 14)),
                      "ld r1,dm0(0)", "ld r2,dm0(1)", "ld r3,dm1(0)", "ld r4,dm1(1)"]
        else:
            if blocks <= 0 or self.count % blocks:
                raise ValueError("循环次数必须能整分为各个块")
            lines += [f".reg r8,{self.count//blocks}"]
            lines += ["rep 4,r8", *adds(range(9, 13))]*blocks
        lines += [*adds(range(20, 40)), "set r7,77", "park: jmp park"]
        if self.kind == "stack":
            lines += ["sub: addn r6,r6,13", "addn r6,r6,14", "addn r6,r6,15",
                      f"ret.d{self.ret}", *adds(range(16, 20))]
        return "\n".join(lines)

    def expected(self):
        if self.kind == "stack":
            middle = [*range(9, 9+self.call), *range(13, 16+self.ret), *range(9+self.call, 13)]
        elif self.kind == "butterfly":
            middle = list(range(9, 14))
        else:
            middle = list(range(9, 13))*self.count
        return [*range(1, 9), *middle, *range(20, 40)]

    def trials(self):
        # Sweep both sides of the sequence. The issue clocks are 19 for
        # CALL, butterfly and REP, and 26 for the subroutine's RET.
        if self.kind == "stack":
            for start in range(15, 21):
                yield "CALL", (start,), 1
            for start in range(22, 30):
                yield "RET", (start,), 1
        elif self.kind == "butterfly":
            for start in range(15, 25):
                yield "BUTTERFLY", (start,), 1
        else:
            # A pending flag can only represent one edge. Test additional
            # arrivals before the flag clears, in service, and after return.
            end = 20+4*(self.count-1)
            yield "REP", (18,), 1
            yield "REP", (18, 25, 40), 1
            yield "REP", (18, 25, end+4), 2
            yield "REP", (18, 40, end+6, end+26), 3


def programs():
    for call in range(4):
        for ret in range(4):
            yield Program("stack", call, ret)
    yield Program("butterfly")
    for count in (16, 32, 64):
        yield Program("loop", count=count)


def effects(p, frames):
    """Check data and stack independently of the overlap classifier."""
    bad = []
    last = frames[-1]
    if writes(frames) != p.expected() or last.r7 != 77:
        bad.append("MAIN")
    stack = []
    for prev, f in zip(frames, frames[1:]):
        if not f.dm:
            continue
        # DM1 is sampled on the edge following the AGU selection. Exclude
        # butterfly transactions and the two explicit result reads only.
        if p.kind == "butterfly" and (prev.butterfly or (f.dm == 1 and f.addr in (0, 1))):
            continue
        if f.dm == 2:
            if f.addr != p.sp+len(stack):
                bad.append("STACK")
                break
            stack.append((f.addr, f.data))
        elif not stack or stack.pop() != (f.addr, f.data):
            bad.append("STACK")
            break
    if (stack or last.sp != p.sp) and "STACK" not in bad:
        bad.append("STACK")
    if p.kind == "butterfly":
        outputs = [(f.addr, f.data) for prev, f in zip(frames, frames[1:]) if prev.butterfly and f.dm == 2]
        if outputs != [(0, 24), (1, 16)] or (last.r1, last.r2, last.r3, last.r4) != (12, 8, 24, 16):
            bad.append("DATA")
    if last.busy or last.req or last.guard or last.r0 != sum(f.clear for f in frames):
        bad.append("IRQ")
    return "+".join(bad) or "OK"


def check(p, trial, base, raw, guarded):
    phase, starts, count = trial
    name = f"{p.name} {starts}"

    def expect(key, actual, wanted):
        if actual != wanted:
            raise RuntimeError(f"{name} {key}: {actual} != {wanted}")

    request = starts[0]+3
    first, end, code = {
        "CALL": (20, 23, "BRANCH_OVERLAP"), "RET": (27, 31, "RET_OVERLAP"),
        "BUTTERFLY": (20, 26, "BUTTERFLY_OVERLAP"), "REP": (20, 20+4*(p.count-1), "REP_OVERLAP")
    }[phase]
    ready = end if first <= request < end else request
    issues = diagnose(raw)
    stats = activity(guarded)
    expect("original risk", [(i.clk, i.code) for i in issues[:1]],
           [(request, code)] if ready != request else [])
    expect("same pins", [f.pins for f in guarded], [f.pins for f in raw])
    if ready == request:
        compare(p, raw, guarded)
    else:
        expect("hold", stats["holds"][0], dict(start=request, offer=ready, clocks=ready-request,
                                               reasons=[code.removesuffix("_OVERLAP")]))
    expect("control", effects(p, base), "OK")
    expect("guarded", effects(p, guarded), "OK")
    expect("guard risk", diagnose(guarded), [])
    expect("window", stats["window_open"], False)
    expect("services", guarded[-1].r0, count)
    expect("notes", [n["code"] for n in stats["notes"]], ["EDGE_COALESCED"] if len(starts)>count else [])
    expect("returns", stats["pins"][f"INT{p.pin}"]["returns"], count)
    # For this two-word ISR the main stream pauses for 11 core clocks.
    # Reconstruct each return address from an uninterrupted execution.
    offers = [ready]
    for start in starts[1:]:
        if start >= ready:
            offers.append(max(start+3, offers[-1]+11))
    expect("distinct requests", len(offers), count)
    expect("ACK", [f.clk for f in guarded if f.ack], [t+i for t in offers for i in (1, 2)])
    for i, t in enumerate(offers):
        pc = base[t-11*i].pc
        push, pop, resume = guarded[t+3], guarded[t+8], guarded[t+11]
        slot = p.sp+int(p.kind == "stack" and 19 < t <= 26)
        expect("push", (push.dm, push.addr, push.data, push.sp, push.fetch),
               (2, slot, pc, slot+1, VECTORS[p.pin]))
        expect("pop", (pop.dm, pop.addr, pop.data, pop.sp), (1, slot, pc, slot))
        if t+11 not in offers:
            expect("resume", (resume.pc, resume.bubble, resume.ir), (pc, 0, base[t-11*i].ir))
    if p.kind == "stack":
        caller = [(f.dm, f.addr, f.data) for f in guarded if f.dm and f.clk not in (ready+3, ready+8)]
        expect("caller", caller, [(op, p.sp, p.main+16+p.call) for op in (2, 1)])
    return dict(program=p.name, phase=phase, pulses=" ".join(map(str, starts)),
                risk=" ".join(i.code for i in issues), original=effects(p, raw),
                raw_services=raw[-1].r0, raw_sp=raw[-1].sp, raw_r6=raw[-1].r6,
                guarded_services=guarded[-1].r0, merged=len(starts)-count,
                first_wait=ready-request, guarded_r6=guarded[-1].r6, expected=sum(p.expected()),
                frames=len(raw)+len(guarded))


def verify(cross=False, report=None):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-resources-") as tmp:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for p in programs():
            image = assemble_scheduled(p.source())
            limit = 4*p.count+132 if p.kind == "loop" else 95

            def run(pulses, guard=False):
                frames = capture_pins(work, iv, image, pulses, limit, guard=guard)
                if vl:
                    compare(p, frames, capture_pins(work, vl, image, pulses, limit, guard=guard))
                return frames

            base = run([])
            for trial in p.trials():
                pulses = [Pulse(p.pin, t, 1) for t in trial[1]]
                row = check(p, trial, base, run(pulses), run(pulses, True))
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
          Counter((r["phase"], r["original"]) for r in rows))
