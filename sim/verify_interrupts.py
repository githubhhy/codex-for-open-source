"""Pin-driven interrupts on the original dsp_top. Time is in external clock ticks."""
import argparse
import csv
from dataclasses import dataclass
from pathlib import Path
import tempfile

from .assembler import assemble
from .engine import TOOLS
from .interrupts import Frame, Pulse, VECTORS, capture_pins
from .verify_top import compile_top
from .verify_verilator import compile_verilator


@dataclass(frozen=True)
class Service:
    pin: int
    request: int
    ack: int
    resume: int
    pop: int


@dataclass(frozen=True)
class Case:
    name: str
    enable: int
    pulses: tuple  # (pin number, first tick, width)
    services: tuple
    sleep: bool = True
    priority: int = 5
    sp: int = 0x100
    plain_ret: bool = False
    level: bool = False
    nested: bool = False

    def mask(self, t):
        return sum(1 << p for p, start, width in self.pulses if start <= t < start + width)

    @property
    def status(self):
        if self.plain_ret:
            return "RET_CONTROL"
        if self.level and not self.services:
            return "HAZARD" if self.pulses[0][2] == (3 if self.sleep else 1) else "WAKE_ONLY"
        return "PASS"


def cases():
    for pin in range(6):
        enable = 0x8000 | (0x1000 >> pin)
        for sleep, mode, ack, resume in [(True, "sleep", 28, 0x88), (False, "run", 26, 0x95)]:
            # INT2..5 need one extra instruction to clear the flag.
            service = Service(pin, 25, ack, resume, ack + 7 + (pin >= 2))
            yield Case(f"edge_{mode}_{pin}", enable, ((pin, 22, 1),), (service,), sleep,
                       sp=0x5FF if pin == 5 else 0x100)
            if pin < 2:
                if sleep:
                    # Same three-tick stimulus as the level-sensitive wake hazard.
                    yield Case(f"edge_sleep_{pin}_w3", enable, ((pin, 22, 3),), (service,))
                for width in range(1, 7):
                    accepted = width >= (4 if sleep else 2)
                    yield Case(f"level_{mode}_{pin}_w{width}", enable, ((pin, 22, width),),
                               (service,) if accepted else (), sleep, priority=0, level=True)

    first = Service(0, 25, 28, 0x88, 35)
    yield Case("idle", 0x9000, (), ())
    yield Case("global_mask", 0x1000, ((0, 22, 3),), ())
    yield Case("source_mask", 0x8800, ((0, 22, 3),), ())
    yield Case("early_edge", 0x9000, ((0, 10, 1),), (Service(0, 13, 16, 0x88, 23),))
    yield Case("late_edge", 0x9000, ((0, 70, 8),), (Service(0, 73, 76, 0x88, 83),))
    twice = ((0, 22, 3), (0, 45, 3))
    yield Case("reti_again", 0x9000, twice, (first, Service(0, 48, 49, 0x92, 56)))
    yield Case("ret_again", 0x9000, twice, (first,), plain_ret=True)
    both = ((0, 22, 3), (1, 22, 3))
    yield Case("same_priority", 0x9800, both, (first, Service(1, 37, 38, 0x88, 45)))
    yield Case("high_first", 0x9800, both, (Service(1, 25, 28, 0x88, 35),
               Service(0, 38, 39, 0x88, 46)), priority=0x805)
    yield Case("preemption", 0x9800, ((0, 22, 3), (1, 32, 3)),
               (Service(0, 25, 28, 0x88, 53), Service(1, 35, 36, 0x06, 43)),
               priority=0x805, nested=True, sp=0xFF)


def program(case):
    lines = ["jmp main"]
    for pin, vector in enumerate(VECTORS):
        lines.extend([f".org {vector}", f"addn r{pin},r{pin},1"])
        if pin >= 2:
            lines.append("set int_flag,0")  # only one such source stimulated at a time
        if case.nested and pin == 0:
            lines.extend(["nop"] * 7)
        lines.append("ret" if case.plain_ret else "reti")
    lines.extend([".org 128", f"main: set sp,{case.sp}", f"set int_priority,{case.priority}",
                  f"set int_en,{case.enable}", "nop", "nop", "sleep" if case.sleep else "nop"])
    lines.extend(f"addn r6,r6,{i}" for i in range(1, 33))
    lines.extend(["set r7,77", "park: jmp park"])
    return assemble("\n".join(lines))


def capture(work, command, case, image):
    limit = max([100] + [s.pop + 45 for s in case.services])
    pulses = tuple(Pulse(*p) for p in case.pulses)
    return capture_pins(work, command, image, pulses, limit)


def compare(case, left, right):
    for a, b in zip(left, right, strict=True):
        for name, x, y in zip(Frame._fields, a, b):
            if x != y:
                raise RuntimeError(f"{case.name} CLK {a.clk} {name} Icarus={x:x} Verilator={y:x}")


def check(case, image, frames):
    def expect(t, **values):
        for key, wanted in values.items():
            got = getattr(frames[t], key)
            if got != wanted:
                raise RuntimeError(f"{case.name} CLK {t} {key} 预期 {wanted:#x} 实测 {got:#x}")

    def instruction(t, pc):
        expect(t, edge=1, bubble=0, pc=pc, ir=image.words[pc])

    # Expected events are specified in external ticks, independent of sampled DUT signals.
    requests, acks, clears, flags, busy, stack = {}, set(), set(), {}, {}, {}
    for pin, start, width in case.pulses:
        end = len(frames)
        if case.level:
            end = start + width + 2
        else:
            service = next((s for s in case.services if s.pin == pin and s.ack >= start), None)
            if service:
                end = service.ack + 2 if pin < 2 else service.pop
        for t in range(start + 2, end):
            flags[t] = flags.get(t, 0) | (0x20 >> pin)

    if case.level and not case.services:
        pin, start, width = case.pulses[0]
        for t in range(start+3, start+3+width):
            requests[t] = pin
        if case.status == "HAZARD":
            acks.add(start+3+width)

    for s in case.services:
        vector = VECTORS[s.pin]
        for t in range(s.request, s.ack+1):
            requests[t] = s.pin
        acks.update([s.ack, s.ack+1])
        if not case.plain_ret:
            clears.add(s.pop+1)
        priority = 2 if case.priority & (0x1000 >> s.pin) else 1
        for t in range(s.ack+1, len(frames) if case.plain_ret else s.pop+2):
            busy[t] = busy.get(t, 0) | priority
        stack[s.ack+2] = (2, s.resume)
        stack[s.pop] = (1, s.resume)
        expect(s.ack+2, fetch=vector)
        instruction(s.ack+4, vector)
        instruction(s.pop-2, vector + 1 + (s.pin >= 2) + (7 if case.nested and s.pin == 0 else 0))
        expect(s.pop+1, fetch=s.resume)
        for t in range(s.pop-1, s.pop+3):
            expect(t, bubble=1)
        instruction(s.pop+3, s.resume)

    wake = min(requests, default=len(frames)) + 3 if case.sleep else 0
    entries = {s.ack+4 for s in case.services}
    sp = case.sp
    deltas = []
    for t, f in enumerate(frames):
        gated = case.sleep and 13 <= t < wake
        expect(t, clk=t, pins=case.mask(t), edge=int(t > 0 and not gated),
               sleep=int(case.sleep and t == 10), mem=int(not (case.sleep and 12 <= t < wake-1)),
               enable=case.enable if t >= 9 else 0, priority=case.priority if t >= 8 else 0,
               req=int(t in requests), flags=flags.get(t, 0), ack=int(t in acks),
               clear=int(t in clears), busy=busy.get(t, 0))
        if t in requests:
            vector = VECTORS[requests[t]]
            expect(t, src=vector >> 3, vector=vector)
        if f.edge and not f.bubble and f.pc in VECTORS and t not in entries:
            raise RuntimeError(f"{case.name} CLK {t} 意外进入向量 {f.pc:#x}")
        if gated:
            # FETCH is combinational and may change with the incoming request.
            expect(t, pc=0x88, ir=image.words[0x88], bubble=0)
            for i in range(8):
                expect(t, **{f"r{i}": 0})
        op, data = stack.get(t, (0, 0))
        if op == 1:
            sp -= 1
        expect(t, dm=op, addr=sp if op else 0, data=data)
        if op == 2:
            sp += 1
        expect(t, sp=sp if t >= 7 else 0)
        if t and f.r6 != frames[t-1].r6:
            deltas.append(f.r6 - frames[t-1].r6)

    expected = list(range(1, 33)) if wake < len(frames) else []
    ideal = sum(expected)
    if case.status == "HAZARD":
        # A withdrawn level request can suppress one ADDN and replay its successor.
        index = 2 if case.sleep else 15
        expected[index] = expected[index+1]
    if deltas != expected:
        raise RuntimeError(f"{case.name} R6 写回增量异常 {deltas}")
    last = frames[-1]
    expect(last.clk, sp=case.sp, r6=sum(expected), r7=77 if expected else 0,
           **{f"r{i}": sum(s.pin == i for s in case.services) for i in range(6)})
    return dict(case=case.name, status=case.status, frames=len(frames),
                int_en=f"{last.enable:04X}", int_priority=f"{last.priority:04X}",
                stimulus=" ".join(f"INT{p}@{t}x{width}" for p, t, width in case.pulses),
                gated_ticks=sum(1 for f in frames[1:] if not f.edge),
                ack=" ".join(str(f.clk) for f in frames if f.ack),
                vectors=" ".join(f"{f.clk}:{f.pc:04X}" for f in frames
                                 if f.edge and not f.bubble and f.pc in VECTORS),
                stack=" ".join(f"{f.clk}:{'W' if f.dm==2 else 'R'}{f.addr:04X}={f.data:04X}"
                               for f in frames if f.dm),
                clear=" ".join(str(f.clk) for f in frames if f.clear),
                resume=" ".join(f"{i+3}:{frames[i+3].pc:04X}" for i, f in enumerate(frames) if f.dm == 1),
                ideal_r6=ideal, actual_r6=last.r6)


def verify(cross=False, report=None):
    TOOLS.mkdir(exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-irq-") as tmp:
        work = Path(tmp)
        icarus = compile_top(work, "icarus")
        verilator = compile_verilator(work) if cross else None
        for case in cases():
            image = program(case)
            frames = capture(work, icarus, case, image)
            if cross:
                compare(case, frames, capture(work, verilator, case, image))
            row = check(case, image, frames)
            row["backend"] = "Icarus+Verilator" if cross else "Icarus"
            results.append(row)
    if report:
        with report.open("w", encoding="utf8", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=results[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(results)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--cross", action="store_true", help="逐拍对比 Icarus 与 Verilator")
    parser.add_argument("--strict", action="store_true", help="存在已知写回异常时也以非零状态退出")
    args = parser.parse_args()
    rows = verify(args.cross, args.report)
    print(rows[0]["backend"], len(rows), "cases", sum(r["frames"] for r in rows), "frames")
    for status in ("PASS", "RET_CONTROL", "WAKE_ONLY", "HAZARD"):
        group = [r["case"] for r in rows if r["status"] == status]
        print(status, len(group), "" if status == "PASS" else ", ".join(group))
    if args.strict and any(r["status"] == "HAZARD" for r in rows):
        raise SystemExit(1)
