"""Two edge-triggered external sources competing at dsp_top, in external clock ticks."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import permutations
from pathlib import Path
import tempfile
from threading import local

from .assembler import ROOT, assemble
from .engine import TOOLS
from .interrupts import Pulse, VECTORS, activity, alternative, capture_pins, diagnose
from .verify_interrupts import compare
from .verify_top import compile_top
from .verify_verilator import compile_verilator


@dataclass(frozen=True)
class Trial:
    sleep: bool
    first: int
    second: int
    levels: str
    phase: int  # second request's arbitration tick relative to the first ACK

    @property
    def name(self):
        mode = "sleep" if self.sleep else "run"
        return f"{mode}_{self.first}{self.second}_{self.levels}_{self.phase:+d}"

    @property
    def ack(self):
        return 28 if self.sleep else 26

    @property
    def priority(self):
        return 5 + sum(0x1000 >> p for p, level in zip((self.first, self.second), self.levels)
                       if level == "H")

    @property
    def pulses(self):
        return Pulse(self.first, 22, 1), Pulse(self.second, self.ack + self.phase - 3, 1)

    @property
    def risk(self):
        if self.levels == "LH":
            if self.phase == 1:
                return "SOURCE_CHANGE"
            if 11 <= self.phase <= 13:
                return "RETI_OVERLAP"
        if (self.levels in ("LL", "HH") and self.second < min(2, self.first)
                and self.phase in (1, 2)):
            return "FOREIGN_CLEAR"
        return ""

    def services(self):
        """Expected (source, ACK, saved PC, pop, depth) for this seven-word ISR."""
        a, b, t = self.first, self.second, self.ack
        main = 0x88 if self.sleep else 0x95
        if self.phase <= 0 and (self.levels == "LH" or (self.levels in ("LL", "HH") and b < a)):
            a, b = b, a
        if self.levels == "LH" and 2 <= self.phase <= 10:
            # Before the first decode, preemption can save the preceding NOP.
            offset = self.phase - (3 if self.phase <= 3 else 4)
            nested = t + self.phase + 1
            return ((a, t, main, t + (27 if self.phase <= 3 else 28), 1),
                    (b, nested, VECTORS[a] + offset, nested + 12, 2))
        # A pending low request takes one extra tick after a high service.
        gap = 15 + int(self.levels == "HL" or (self.levels == "LH" and self.phase <= 0))
        second = t + max(gap, self.phase + 1)
        # The RETI replay can arrive after main has resumed issuing ADDNs.
        next_pc = main + max(0, second - t - 16)
        return ((a, t, main, t+12, 1), (b, second, next_pc, second+12, 1))


def trials():
    for sleep in (False, True):
        simultaneous = -3 if sleep else -1
        for a, b in permutations(range(6), 2):
            if a > b:
                for levels in ("LL", "HH"):
                    for phase in (simultaneous, 0, 1, 2, 3):
                        yield Trial(sleep, a, b, levels, phase)
            yield Trial(sleep, a, b, "HL", 7)
            for phase in (simultaneous, *range(15)):
                yield Trial(sleep, a, b, "LH", phase)


@lru_cache(maxsize=64)
def program(sleep, priority):
    source = (ROOT / "examples/irq_priority.asm").read_text("utf-8-sig")
    source = source.replace("set int_priority,0x0A85", f"set int_priority,{priority}")
    if not sleep:
        source = source.replace("\nsleep\n", "\nnop\n")
    return assemble(source)


def check_arbiter(case, frames):
    """Rank enabled flags from the preceding tick, including when the core is gated."""
    for prev, f in zip(frames, frames[1:]):
        if f.clk < 10:
            continue
        if f.priority != case.priority or f.enable != 0x9F80:
            raise RuntimeError(f"{case.name} CLK {f.clk} 中断配置不符")
        pending = [i for i in range(6) if prev.flags & (0x20 >> i)]
        high = [i for i in pending if case.priority & (0x1000 >> i)]
        winner = None
        if high and not f.busy & 2:
            winner = high[0]
        elif pending and not high and not prev.busy & 2 and not f.busy & 1:
            winner = pending[0]
        if (bool(f.req) != (winner is not None) or
                (winner is not None and (f.src, f.vector) != (VECTORS[winner] >> 3, VECTORS[winner]))):
            raise RuntimeError(f"{case.name} CLK {f.clk} 仲裁预期 {winner} 实测 {f.req}/{f.src}/{f.vector:04X}")


def effects(case, frames):
    """Independent of the simulator's ACK classifier and stack matching."""
    problems = []
    last = frames[-1]
    deltas = [b.r6-a.r6 for a, b in zip(frames, frames[1:]) if a.r6 != b.r6]
    if deltas != list(range(1, 33)) or last.r7 != 77:
        problems.append("MAIN")
    counts = Counter(p.pin for p in case.pulses)
    if any(getattr(last, f"r{i}") != counts[i] for i in range(6)):
        problems.append("ISR")
    stack = []
    pushes = 0
    balanced = True
    for f in frames:
        if f.dm == 2:
            balanced &= f.addr == 255 + len(stack)
            stack.append((f.addr, f.data))
            pushes += 1
        elif f.dm == 1:
            balanced &= bool(stack) and stack.pop() == (f.addr, f.data)
        if f.clk >= 7:
            balanced &= f.sp == 255 + len(stack)
    if not balanced or stack or pushes != len(case.pulses) or last.sp != 255:
        problems.append("STACK")
    if last.flags or last.req or last.busy or last.ack:
        problems.append("IRQ")
    return "+".join(problems) or "OK"


def check_services(case, image, frames):
    def expect(t, **values):
        for k, wanted in values.items():
            got = getattr(frames[t], k)
            if got != wanted:
                raise RuntimeError(f"{case.name} CLK {t} {k} 预期 {wanted:#x} 实测 {got:#x}")

    services = case.services()
    acks, clears, stack, busy = set(), set(), {}, Counter()
    for pin, ack, resume, pop, depth in services:
        vector = VECTORS[pin]
        expect(ack, req=1, vector=vector, src=vector >> 3)
        expect(ack+2, fetch=vector)
        expect(pop-2, edge=1, bubble=0, pc=vector+6, ir=image.words[vector+6])
        expect(pop+1, fetch=resume)
        expect(pop+3, edge=1, bubble=0, pc=resume, ir=image.words.get(resume, 0x81000000))
        acks.update((ack, ack+1))
        clears.add(pop+1)
        stack[ack+2] = (2, 254+depth, resume)
        stack[pop] = (1, 254+depth, resume)
        for t in range(ack+1, pop+2):
            busy[t] |= 2 if case.priority & (0x1000 >> pin) else 1
    for f in frames:
        dm, addr, data = stack.get(f.clk, (0, 0, 0))
        expect(f.clk, ack=int(f.clk in acks), clear=int(f.clk in clears), busy=busy[f.clk],
               dm=dm, addr=addr, data=data)
    observed = activity(frames)["responses"]
    paired = [(r["vector"], r["ack"], r["resume"], r["pop"], r["depth"]) for r in observed]
    if paired != [(VECTORS[p], *s) for p, *s in services]:
        raise RuntimeError(f"{case.name} 应答及嵌套配对异常 {paired}")


def check(case, image, frames):
    for pulse in case.pulses:
        sample = frames[pulse.start+2]
        if not sample.flags & (0x20 >> pulse.pin):
            raise RuntimeError(f"{case.name} CLK {sample.clk} {pulse} 未置位")
    check_arbiter(case, frames)
    issues = diagnose(frames)
    effect = effects(case, frames)
    if [i.code for i in issues] != ([case.risk] if case.risk else []) or bool(issues) != (effect != "OK"):
        raise RuntimeError(f"{case.name} 预期风险 {case.risk} 诊断 {issues} 程序结果 {effect}")
    if issues:
        issue = issues[0]
        tick = case.ack + case.phase + int(case.risk == "FOREIGN_CLEAR")
        if issue.vector != VECTORS[case.second] or issue.clk != tick:
            raise RuntimeError(f"{case.name} 风险来源或拍号错误 {issue}")
        if case.risk == "RETI_OVERLAP":
            expected = "MAIN" if case.phase == 13 else "MAIN+STACK"
        elif case.risk == "SOURCE_CHANGE":
            expected = "ISR" if case.second < 2 else "ISR+STACK"
        else:
            expected = "ISR" if case.first == 1 and case.phase == 1 else "ISR+STACK"
        if effect != expected:
            raise RuntimeError(f"{case.name} 预期 {expected} 实测 {effect}")
    else:
        check_services(case, image, frames)
    return effect, issues


def run_trials(cases, evaluate, cross, report, jobs):
    TOOLS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-priority-") as tmp:
        root = Path(tmp)
        iv = compile_top(root, "icarus")
        iv[-1] = "../" + iv[-1]
        vl = compile_verilator(root) if cross else None
        worker = local()

        def verify_trial(case):
            # Simulators share the compiled model, never the pin, image or trace files.
            if not hasattr(worker, "work"):
                worker.work = Path(tempfile.mkdtemp(dir=root))
            work = worker.work
            image = program(case.sleep, case.priority)

            def run(pulses, limit=150, *, queue=False):
                frames = capture_pins(work, iv, image, pulses, limit, queue=queue)
                if vl:
                    compare(case, frames, capture_pins(work, vl, image, pulses, limit, queue=queue))
                return frames

            return evaluate(case, image, run)

        with ThreadPoolExecutor(max_workers=jobs) as pool:
            rows = list(pool.map(verify_trial, cases))
    if report:
        with report.open("w", encoding="utf8", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=rows[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    return rows


def verify(cross=False, report=None, jobs=1):
    def evaluate(case, image, run):
        frames = run(case.pulses)
        effect, issues = check(case, image, frames)
        other = alternative(case.pulses, frames, issues)
        if issues:
            if not other:
                raise RuntimeError(f"{case.name} 缺少对照激励")
            replay = run(other)
            adjusted = replace(case, phase=other[1].start + 3 - case.ack)
            if other != adjusted.pulses or check(adjusted, image, replay)[0] != "OK":
                raise RuntimeError(f"{case.name} 对照失败 {other}")
        return dict(
            case=case.name, pulses=" ".join(map(str, case.pulses)),
            priority=f"{case.priority:04X}", frames=len(frames),
            ack=" ".join(f"{f.clk}:{f.vector:02X}" if f.req else f"{f.clk}:-"
                         for f in frames if f.ack),
            stack=" ".join(f"{f.clk}:{'W' if f.dm == 2 else 'R'}{f.addr:04X}={f.data:04X}"
                           for f in frames if f.dm),
            fetch=" ".join(f"{f.clk}:{f.fetch:04X}" for f in frames if f.dm == 2),
            clear=" ".join(f"{f.clk}:{f.fetch:04X}" for f in frames if f.clear),
            counts=" ".join(str(getattr(frames[-1], f"r{i}")) for i in range(6)),
            r6=frames[-1].r6, effect=effect, risk=issues[0].code if issues else "",
            risk_clk=issues[0].clk if issues else "",
            replay=" ".join(map(str, other or ())), replay_effect="OK" if other else "",
            backend="Icarus+Verilator" if cross else "Icarus")

    return run_trials(trials(), evaluate, cross, report, jobs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cross", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--jobs", type=int, default=1, help="并行运行的独立用例数")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs 必须为正数")
    rows = verify(args.cross, args.report, args.jobs)
    print(rows[0]["backend"], len(rows), "cases", sum(r["frames"] for r in rows), "original frames")
    print(dict(Counter(r["risk"] or "OK" for r in rows)))
