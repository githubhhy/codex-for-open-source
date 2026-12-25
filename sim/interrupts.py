"""Pin-level batch simulation, with optional guarded delivery at the core interface."""
from collections import deque, namedtuple
from dataclasses import dataclass, replace
from pathlib import Path
import re
import tempfile

from .engine import TOOLS
from .verify_top import compile_top, reference_trace

VECTORS = (0x03, 0x13, 0x2B, 0x33, 0x43, 0x53)
Frame = namedtuple("Frame", "clk pins edge fetch pc bubble ir sleep mem enable priority flags "
                   "req src vector ack clear busy sp dm addr data r0 r1 r2 r3 r4 r5 r6 r7 guard",
                   defaults=[0])


@dataclass(frozen=True)
class Pulse:
    pin: int
    start: int
    width: int

    @classmethod
    def parse(cls, text):
        match = re.fullmatch(r"(?:INT)?([0-5])@([1-9]\d*)x([1-9]\d*)", text, re.I)
        if not match:
            raise ValueError(f"无效中断 {text!r}，请用 INT0@22x3 指定引脚、起始拍和持续拍数")
        return cls(*map(int, match.groups()))

    def __str__(self):
        return f"INT{self.pin}@{self.start}x{self.width}"


@dataclass(frozen=True)
class Issue:
    clk: int
    code: str
    vector: int
    message: str


def validate(pulses, limit, *, guard=False):
    if not 1 <= limit < 2**31-1:
        raise ValueError("中断观察窗口超出范围")
    if guard and len({p.pin for p in pulses}) != 1:
        raise ValueError("中断保护仅支持同一外部引脚，可重复指定该引脚的脉冲")
    for p in pulses:
        if not (0 <= p.pin <= 5 and p.start >= 1 and p.width >= 1 and p.start+p.width-1 <= limit):
            raise ValueError(f"{p} 引脚、脉宽无效或超出观察窗口 {limit}")


def pin_masks(pulses, limit, *, guard=False):
    validate(pulses, limit, guard=guard)
    pins = bytearray(limit + 1)
    for p in pulses:
        for t in range(p.start, p.start+p.width):
            pins[t] |= 1 << p.pin
    return pins


def capture_pins(work, command, image, pulses, limit, *, guard=False):
    pins = pin_masks(pulses, limit, guard=guard)
    (work / "pins.hex").write_text("".join(f"{mask:x}\n" for mask in pins[1:]), "ascii")
    args = [*command, "+irq"]
    if guard:
        args.append("+guard_irq")
    rows = reference_trace(work, args, image, limit)
    frames = []
    for t, line in enumerate(rows):
        parts = line.split()
        try:
            if len(parts) != len(Frame._fields) - int(not guard):
                raise ValueError("中断帧字段数不匹配")
            frame = Frame(int(parts[0]), *(int(x, 16) for x in parts[1:]))
            if frame.guard not in range(5):
                raise ValueError("无效的中断保护状态")
        except (ValueError, IndexError, TypeError) as exc:
            raise RuntimeError(f"CLK {t} 非法中断帧或含 X/Z · {line}") from exc
        if frame.clk != t or frame.pins != pins[t]:
            raise RuntimeError(f"CLK {t} 外部时钟或引脚回读不一致")
        frames.append(frame)
    return frames


def vector_push(first, second, current):
    """A stable two-edge ACK is followed by a DM1 write at the old SP."""
    return (first.ack and first.req and second.ack and not current.ack
            and current.dm == 2 and current.addr == second.sp
            and current.sp == (second.sp + 1) & 0xffff)


def diagnose(frames):
    """Identify protocol risks from observed signals, without assuming a particular ISR or result."""
    issues = []
    active = deque(maxlen=3)
    for f in frames:
        if not f.edge:
            continue
        prev = frames[f.clk-1]
        if f.ack and not prev.ack and not f.req:
            issues.append(Issue(f.clk, "SHORT_ACK", prev.vector,
                                "应答开始时请求已撤销，可能漏压栈并干扰主程序写回"))
        if f.ack and prev.ack and f.req and prev.req and f.vector != prev.vector:
            issues.append(Issue(f.clk, "SOURCE_CHANGE", f.vector,
                                "连续应答期间中断来源改变，可能重复或遗漏服务"))
        # Do not attribute a push to a single source across a longer ACK burst.
        if len(active) == 3 and not active[0].ack and vector_push(active[1], active[2], f):
            target = active[1].vector
            if f.fetch != target:
                issues.append(Issue(f.clk, "VECTOR_MISS", target,
                                    f"已压栈到 DM1[{f.addr:04X}]，取指地址 {f.fetch:04X} 未转到中断向量"))
        # RETI clear is three core clocks after decode. A request first asserted
        # during those stages can interrupt the pending return. Ignore idle clocks.
        active.append(f)
        if f.clear:
            for r in active:
                if r.req and not frames[r.clk-1].req:
                    issues.append(Issue(r.clk, "RETI_OVERLAP", r.vector,
                                        f"新请求与 RETI 返回重叠，第 {f.clk} 拍清除，可能破坏返回地址"))
                    break
    return issues


def activity(frames):
    """Describe physical pin transitions and observed core events, not requested pulse counts."""
    starts = [[] for _ in VECTORS]
    active = deque(maxlen=3)
    responses, stack = [], []
    last_clear = None
    for f in frames[1:]:
        prev = frames[f.clk-1]
        rising = f.pins & ~prev.pins
        if rising:
            for pin in range(len(VECTORS)):
                if rising & (1 << pin):
                    starts[pin].append(f.clk)
        if not f.edge:
            continue
        if f.ack and not prev.ack:
            responses.append(dict(ack=f.clk, vector=f.vector if f.req else prev.vector,
                                  push=None, fetch=None, clear=None))
        if (len(active) == 3 and not active[0].ack and vector_push(active[1], active[2], f)
                and responses and responses[-1]["ack"] == active[1].clk):
            response = responses[-1]
            response.update(push=f.clk, fetch=f.fetch)
            stack.append((f.addr, f.data, response))
        if f.clear:
            last_clear = f.clk
            if stack and active and active[-1].dm == 1:
                pop = active[-1]
                if (pop.addr, pop.data) == stack[-1][:2]:
                    stack.pop()[2]["clear"] = f.clk
        active.append(f)

    last = frames[-1]
    # Include the pin synchronizer, pending enabled flags and the return refill.
    pending = (last.flags & (last.enable >> 7)) if last.enable & 0x8000 else 0
    recent = any(f.pins for f in frames[-3:])
    deferred = [f.clk for f in frames[1:] if f.guard == 1 and frames[f.clk-1].guard != 1]
    retained = [f.clk for f in frames[1:] if f.guard == 3 and frames[f.clk-1].guard == 0]
    buffered = [r["push"] for r in responses if r["push"] is not None
                and frames[r["ack"]].guard and not frames[r["push"]].busy]
    opened = bool(recent or pending or last.req or last.ack or last.busy or last.guard
                  or any(frames[r["ack"]].guard and r["clear"] is None for r in responses)
                  or (last_clear is not None and last.clk < last_clear+2))
    pins, notes = {}, []
    for pin, ticks in enumerate(starts):
        if not ticks:
            continue
        name = f"INT{pin}"
        events = [r for r in responses if r["vector"] == VECTORS[pin]]
        entries = [r for r in events if r["fetch"] == VECTORS[pin]]
        pins[name] = dict(starts=ticks, acks=len(events), pushes=sum(r["push"] is not None for r in events),
                          vector_fetches=len(entries), returns=sum(r["clear"] is not None for r in events))
        samples = [frames[t+2] for t in ticks if t+2 < len(frames)]
        edge_mode = [pin >= 2 or bool(f.priority & (1 << (2*pin))) for f in samples]
        enabled = all(f.enable & 0x8000 and f.enable & (0x1000 >> pin) for f in samples)
        overlapping = any(frames[t+1].flags & (0x20 >> pin) for t in ticks[1:] if t+1 < len(frames))
        if (not opened and enabled and all(edge_mode) and overlapping
                and 0 < len(entries) == len(events) < len(ticks)):
            notes.append(dict(code="EDGE_COALESCED", pin=name,
                              message=f"{name} 有 {len(ticks)} 个有效边沿，观察到 {len(entries)} 次向量取指，"
                                      "后续边沿到达时已有挂起标志"))
        if samples and not any(edge_mode) and len(entries) > len(ticks):
            notes.append(dict(code="LEVEL_REPEAT", pin=name,
                              message=f"{name} 有 {len(ticks)} 段有效电平，观察到 {len(entries)} 次向量取指"))
    if buffered:
        notes.append(dict(code="BUFFERED_SERVICE", pin=None,
                          message=f"第 {buffered} 拍内核接受缓存请求，压栈时控制器服务标志为 0"))
    if opened:
        notes.append(dict(code="WINDOW_OPEN", pin=None,
                          message="窗口末尾仍有近期引脚活动、待处理请求、服务或返回过程，建议增大 --limit 复查"))
    return dict(pins=pins, responses=responses, notes=notes, window_open=opened,
                deferred=deferred, retained=retained, buffered_pushes=buffered)


def alternative(pulses, frames, issues):
    """One explicit counterfactual run. Never replace the original capture or guess an ambiguous source."""
    if len(issues) != 1:
        return None
    issue = issues[0]
    if issue.vector not in VECTORS:
        return None
    pin = VECTORS.index(issue.vector)
    # On this top the external synchronizer plus arbitration adds three clocks.
    t = issue.clk
    if issue.code == "SHORT_ACK":
        if pin > 1 or frames[t-1].priority & (1 << (2*pin)):
            return None
        matches = [p for p in pulses if p.pin == pin and p.start+p.width+3 == t]
    elif issue.code in ("SOURCE_CHANGE", "RETI_OVERLAP"):
        matches = [p for p in pulses if p.pin == pin and p.start+3 == t]
    else:
        return None
    if len(matches) != 1:
        return None
    old = matches[0]
    if issue.code == "SHORT_ACK":
        new = replace(old, width=old.width+1)
    elif issue.code == "SOURCE_CHANGE":
        # Wait until the first service can reach its vector before a second pin edge.
        new = replace(old, start=t+3)
    elif issue.code == "RETI_OVERLAP":
        clear = next((f.clk for f in frames[t:] if f.clear), None)
        if clear is None:
            return None
        new = replace(old, start=clear+1)
    else:
        return None
    if new.start + new.width > len(frames):
        return None
    if any(p.pin == pin and p != old and p.start <= new.start+new.width
           and p.start+p.width >= min(old.start, new.start) for p in pulses):
        return None
    return tuple(new if p == old else p for p in pulses)


@dataclass
class Capture:
    pulses: tuple
    frames: list
    issues: list

    def summary(self):
        f = self.frames[-1]
        return dict(pulses=list(map(str, self.pulses)), cycles=f.clk,
                    core_edges=sum(r.edge for r in self.frames),
                    activity=activity(self.frames),
                    registers={**{f"R{i}": f"{getattr(f, f'r{i}'):06X}" for i in range(8)},
                               "SP": f"{f.sp:04X}", "INT_EN": f"{f.enable:04X}",
                               "INT_PRIORITY": f"{f.priority:04X}"},
                    last_frame=f._asdict(), issues=[vars(i) for i in self.issues],
                    dm1=[dict(clk=r.clk, write=r.dm == 2, address=r.addr, data=r.data)
                         for r in self.frames if r.dm])


def simulate(program, pulses, limit, *, replay=False, guard=False):
    pulses = tuple(pulses)
    validate(pulses, limit, guard=guard)
    if guard and replay:
        raise ValueError("中断保护和调整输入对照不能同时使用")
    TOOLS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-pins-") as tmp:
        work = Path(tmp)
        command = compile_top(work, "icarus")

        def run(schedule, guarded=False):
            frames = capture_pins(work, command, program, schedule, limit, guard=guarded)
            return Capture(schedule, frames, diagnose(frames))

        original = run(pulses)
        if guard:
            return original, run(pulses, guarded=True)
        other = alternative(pulses, original.frames, original.issues) if replay else None
        return original, run(other) if other else None
