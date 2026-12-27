"""Independent expectations for core programs. Values are raw fixed-point words."""
from collections import defaultdict, deque
from dataclasses import replace
import json
import re

from .assembler import check, dual_load_targets
from .engine import ASLEEP, DRAINED, NAMES, REG_DIGITS, RESET_CYCLE, compare_frames, read_dm_word
from .golden import signed

WIDTH = {name: digits * 4 for name, digits in zip(NAMES, REG_DIGITS)}
STOPS = {"drain": DRAINED, "sleep": ASLEEP}
BANKS = ("DM0", "DM1")
WRITE_REGS = frozenset(NAMES[:36])


def unique_fields(items):
    data = {}
    for key, value in items:
        check(key not in data, f"重复的 JSON 字段 {key}")
        data[key] = value
    return data


def dm_location(name):
    match = re.fullmatch(r"DM([01])\[(0|[1-9][0-9]*)\]", name)
    check(match and int(match[2]) <= 65535, f"未知寄存器或无效 DM 地址 {name}")
    return int(match[1]), int(match[2])


def expectation(raw, width):
    """Interpret both values in the same signed domain, without wrapping the error."""
    tolerance = 0
    if isinstance(raw, dict):
        check(set(raw) == {"value", "tolerance_lsb"}, f"需要 value 和 tolerance_lsb，收到 {raw}")
        tolerance = raw["tolerance_lsb"]
        check(type(tolerance) is int and 0 <= tolerance < 1 << width, "tolerance_lsb 超出范围")
        raw = raw["value"]
    if isinstance(raw, str) and re.fullmatch(r"0[xX][0-9a-fA-F]+", raw):
        raw = int(raw, 16)
    check(type(raw) is int and -(1 << (width-1)) <= raw < 1 << width,
          f"预期值 {raw} 不是有效的 {width} 位整数")
    return signed(raw, width), tolerance


def parse_case(text):
    case = json.loads(text, object_pairs_hook=unique_fields)
    check(isinstance(case, dict), "用例应为 JSON 对象")
    allowed = {"program", "reference", "format", "x_dm", "limit", "stop", "cycles",
               "final", "writes", "checkpoints"}
    extra = case.keys() - allowed
    check(not extra, f"未知验收字段 {sorted(extra)}")
    for key in ("program", "reference", "format"):
        value = case.get(key, "整数" if key == "format" else "")
        check(isinstance(value, str) and value.strip(), f"{key} 需要非空文本")
    check(type(case.setdefault("x_dm", False)) is bool, "x_dm 需要布尔值")
    limit = case.setdefault("limit", 10000)
    check(type(limit) is int and limit > 0, "limit 需要正整数")
    cycles = case.get("cycles", limit)
    check(type(cycles) is int and 0 < cycles <= limit, "cycles 应在 1 到 limit 之间")
    check(case.setdefault("stop", "drain") in tuple(STOPS), "stop 只能是 drain 或 sleep")
    for key in ("final", "writes", "checkpoints"):
        check(isinstance(case.setdefault(key, {}), dict), f"{key} 需要 JSON 对象")
    check(case["final"] or case["writes"] or case["checkpoints"], "至少需要一项独立预期")

    def validate_values(values):
        check(isinstance(values, dict) and values, "检查点需要至少一个目标值")
        for name, raw in values.items():
            if name not in WIDTH:
                dm_location(name)
            expectation(raw, WIDTH.get(name, 24))

    if case["final"]:
        validate_values(case["final"])
    for clock, values in case["checkpoints"].items():
        check(re.fullmatch(r"0|[1-9][0-9]*", clock) and int(clock) <= cycles, f"无效检查拍 {clock}")
        validate_values(values)
    for name, series in case["writes"].items():
        check(name in WRITE_REGS or name in BANKS, f"不支持追踪 {name} 的写使能")
        check(isinstance(series, list), f"writes.{name} 需要数组")
        for item in series:
            if name in BANKS:
                check(isinstance(item, list) and len(item) == 2 and
                      type(item[0]) is int and 0 <= item[0] <= 65535, f"{name} 需要 [字地址, 预期值]")
                item = item[1]
            expectation(item, WIDTH.get(name, 24))
    return case


class Mismatch(RuntimeError):
    """The report retains the first failure with the dynamic origin of the write."""


class Audit:
    def __init__(self, case, program, report):
        self.case, self.program, self.report = case, program, report
        self.pending = defaultdict(dict)
        self.displayed = {}
        self.absent = defaultdict(dict)
        self.counts = dict.fromkeys(case["writes"], 0)
        self.origins = {}
        self.last_source = None
        report.update(checks=[], previews=0, results=0, cycles=0, write_counts=self.counts)

    def fail(self, message, origin=None):
        clk = self.report["cycles"]
        issued, pc = origin if origin is not None else self.decode
        line = self.program.lines.get(pc & 0x7ff) if pc is not None else None
        context = []
        if pc is not None:
            for addr in range((pc & 0x7ff)-1, (pc & 0x7ff)+2):
                if addr in self.program.words:
                    context.append(dict(pc=addr, line=self.program.lines.get(addr),
                                        word=f"{self.program.words[addr]:08X}"))
        self.report["failure"] = dict(cycle=clk, message=message, decode_cycle=issued,
                                      pc=pc, line=line, context=context, last_source=self.last_source)
        where = f"PC {pc:04X}" if pc is not None else ("启动" if clk < 0 else "冲刷")
        if line:
            where += f" · 第 {line} 行"
        elif self.last_source:
            where += f" · 最近译码第 {self.last_source['line']} 行"
        if issued != clk:
            where += f" · 译码 CLK {issued}"
        raise Mismatch(f"CLK {clk} · {where} · {message}")

    def check_value(self, kind, name, raw, actual):
        width = WIDTH.get(name, 24)
        expected, tolerance = expectation(raw, width)
        value = None if set(actual) & {"X", "Z"} else signed(int(actual, 16), width)
        error = None if value is None else value - expected
        passed = error is not None and abs(error) <= tolerance
        self.report["checks"].append(dict(cycle=self.report["cycles"], kind=kind, target=name,
                                          expected=expected, tolerance_lsb=tolerance, actual=value,
                                          hex=actual, error_lsb=error, passed=passed))
        if not passed:
            observed = actual if value is None else f"{value} (0x{actual})"
            self.fail(f"{kind} {name} 预期 {expected} ± {tolerance} LSB，实际 {observed}",
                      self.origins.get(name))

    def snapshot(self, sim, kind, values):
        for name, raw in values.items():
            actual = (sim.frame.values[NAMES.index(name)] if name in WIDTH else
                      sim.read_dm(*dm_location(name)))
            self.check_value(kind, name, raw, actual)

    def write(self, name, value, origin, address=None):
        target = name if address is None else f"{name}[{address}]"
        self.origins[target] = origin
        if name not in self.counts:
            return
        index = self.counts[name]
        self.counts[name] += 1
        series = self.case["writes"][name]
        if index == len(series):
            self.fail(f"{name} 多出第 {index+1} 次写入 {target}=0x{value}", origin)
        raw = series[index]
        if address is not None:
            expected_address, raw = raw
            if address != expected_address:
                self.fail(f"{name} 第 {index+1} 次写地址预期 {expected_address}，实际 {address}", origin)
        self.check_value(f"写入 #{index+1}", target, raw, value)

    def capture(self, debug):
        """Issue a preview at each source decode, including repeated PCs in REP."""
        f = debug.frame
        view = debug.preview()
        line = None if f.bubble else self.program.lines.get(f.pm_address)
        if not line:
            if view is not None:
                self.fail("冲刷或空位出现了预览")
            return
        if not view or (view.issued, view.pc, view.line) != (f.cycle, f.pc, line):
            self.fail("预览与当前译码不一致")
        self.last_source = dict(cycle=f.cycle, pc=f.pc, line=line)
        self.report["previews"] += 1
        if view.missing:
            targets = {NAMES[i] for i in dual_load_targets(int(f.word, 16))}
            for result in view.missing:
                if result.cycle != f.cycle + 4 or result.name not in targets:
                    self.fail(f"无效的未写回提示 {result.name} CLK {result.cycle}")
                targets.remove(result.name)
                self.absent[result.cycle][result.name] = (result.value, self.decode)
        for result in view.results:
            due = self.pending[result.cycle]
            if not f.cycle < result.cycle <= f.cycle + 6 or result.name in due:
                self.fail(f"无效或重复的结果拍 {result.name} CLK {result.cycle}")
            due[result.name] = (result.value, self.decode)
        return view

    def capture_panels(self, debug, view):
        """Remember the instruction display immediately after issue, before real writeback."""
        if not view:
            return
        panels = debug.panels(instruction=True)
        # Multiple stores from one instruction can alias. Only the last value
        # at each address is expected in the panel, all requests in the trace.
        for name, result in {r.name: r for r in view.results}.items():
            if name in WRITE_REGS:
                value = panels.values[NAMES.index(name)]
            elif address := re.fullmatch(r"DM([01])\[([0-9A-F]{4})\]", name):
                value = read_dm_word(panels.dm, debug.x_dm, int(address[1]), int(address[2], 16))
            else:
                continue
            self.displayed[result.cycle, name] = value

    def reconcile(self, frame):
        """At the visible edge check preview values and every R/ACR/DM write both ways."""
        due = self.pending.pop(frame.cycle, {})
        for name, (preview, origin) in self.absent.pop(frame.cycle, {}).items():
            index = NAMES.index(name)
            if (frame.cycle - origin[0], index) in frame.writes:
                self.fail(f"预览提示 {name} 未写回，实际发生写回", origin)
            if preview != frame.values[index]:
                self.fail(f"{name} 未写回时预览 {preview}，实际 {frame.values[index]}", origin)
            self.origins[name] = origin
        self.report["results"] += len(due)

        def consume(name, value, issued=None):
            if name not in due:
                self.fail(f"预览漏掉 {name}={value}")
            preview, origin = due.pop(name)
            if preview != value:
                self.fail(f"{name} 预览 {preview}，实际 {value}", origin)
            shown = self.displayed.pop((frame.cycle, name), None)
            if shown is not None and shown != value:
                self.fail(f"{name} 指令级面板 {shown}，实际 {value}", origin)
            if issued is not None and issued != origin[0]:
                self.fail(f"{name} 预览来源拍 {origin[0]}，实际来源拍 {issued}", origin)
            return origin

        missing = (frame.changes.keys() & WRITE_REGS) - {NAMES[i] for _, i in frame.writes}
        if missing:
            self.fail(f"寄存器变化缺少写回记录 {sorted(missing)}")
        for age, index in frame.writes:
            name, value = NAMES[index], frame.values[index]
            origin = consume(name, value, frame.cycle-age)
            self.write(name, value, origin)
        for bank, addr, wr, value in frame.accesses:
            if wr:
                suffix = "未实装" if 0x600 <= addr < 0x800 else ""
                origin = consume(f"DM{bank}[{addr:04X}]{suffix}", value)
                self.write(BANKS[bank], value, origin, addr)
        for name in list(due):
            if name == "DECODE":
                value = "----" if frame.bubble else f"{frame.pc:04X}"
            elif name == "MEM_EN":
                value = frame.ports[-1]
            elif name in NAMES[36:]:
                value = frame.values[NAMES.index(name)]
            else:
                self.fail(f"预览的 {name} 写入未发生", due[name][1])
            consume(name, value)

    def check_startup(self, f, debug):
        boot = f.startup
        released = f.cycle >= -2
        latched = f.cycle == -1
        if (f.cycle != RESET_CYCLE + self.report["startup_cycles"]
                or (boot.reset_n, boot.image_ready, boot.p1_valid) != (released, released, latched)
                or boot.state != (15 if not released else 0 if latched else 16)
                or (f.fetch, f.pipeline.pc_reg, f.pipeline.pm_latch, f.pc) != (int(latched), 0, 0, 0)
                or f.word != "81000000"):
            self.fail("启动时序、取指地址或启动 NOP 异常")
        p1, *slots = debug.stages()
        if (any(slots) or bool(p1) != latched or debug.current_line is not None
                or debug.next_source() or debug.preview() or debug.frame.writes or f.accesses):
            self.fail("启动期间出现提前译码、写回或访存")
        if latched and (p1.pc, p1.word) != (0, f"{self.program.words.get(0, 0x81000000):08X}"):
            self.fail("首次取指锁存值错误")
        if not released and (any(debug.dm) or debug.read_dm(0, 0) != "XXXXXX"):
            self.fail("预装前提前显示了 DM 内容")
        self.report["startup_cycles"] += 1

    def run(self, sim, debug):
        """Run an unbuffered compare session alongside the debugger's visible clock."""
        waiting = False
        arrow = None
        history = deque(maxlen=5)
        prefetch = None
        self.report["startup_cycles"] = 0
        while True:
            f = sim.frame
            self.decode = (f.cycle, None if f.bubble or f.startup else f.pc)
            self.report.update(cycles=f.cycle, status=sim.reason or "运行中")
            try:
                compare_frames(f, replace(debug.frame, writes=()), labels=("连续", "单步"))
            except RuntimeError as exc:
                self.fail(str(exc))
            if debug.dm != sim.dm or debug.reason != sim.reason:
                self.fail("单步与连续运行的可见 DM 或停止原因不同")
            if debug.edge_risks != sim.edge_risks:
                self.fail("单步与连续运行的当拍流水线风险不同")
            if f.startup:
                self.check_startup(f, debug)
                sim.step()
                debug.step()
                continue
            # Compare the visible slots with the independent, continuous stream.
            p1, *slots = debug.stages()
            if prefetch is not None:
                if (prefetch.pc, prefetch.word) != (f.pc, f.ports[0]):
                    self.fail("P1 取指与下一拍冲刷前的 PM 地址或数据不一致")
                if p1.pc != history[0].fetch or f.pipeline.pc_reg != history[0].fetch:
                    self.fail("P1 或 PC_REG 与上一拍 FETCH 不一致")
            prefetch = p1
            history.appendleft(f)
            for age, slot in enumerate(slots):
                if age >= len(history) or (age == 4 and f.pipeline.late_port != "1"):
                    if slot is not None:
                        self.fail(f"P{age+2} 应为空闲")
                    continue
                src = history[age]
                line = None if src.bubble else self.program.lines.get(src.pm_address)
                if slot is None or (slot.pc, slot.word, slot.line, slot.decoded_at, slot.bubble) != (
                        src.pc, src.word, line, src.cycle, src.bubble):
                    self.fail(f"P{age+2} 与 CLK {src.cycle} 的译码记录不一致")
            clock = debug.panels()
            if clock.values != f.values or clock.dm != sim.dm:
                self.fail("时钟周期级面板与当拍 RTL 不一致")
            upcoming = debug.next_source()
            target = (upcoming.cycle, upcoming.pc) if upcoming else None
            valid = not sim.reason and not f.bubble and f.pm_address in self.program.lines
            if (waiting and arrow != target) or (valid and target != (f.cycle, f.pc)) or (sim.reason and target):
                self.fail("PC 箭头与下一条有效源码不一致")
            waiting, arrow = not valid, target
            self.reconcile(debug.frame)
            if values := self.case["checkpoints"].get(str(f.cycle)):
                self.snapshot(sim, "检查点", values)
            if sim.reason:
                break
            if f.cycle == self.case["limit"]:
                self.report["status"] = "达到周期上限"
                sim.verify_dm()
                self.fail("达到周期上限，未按预期结束")
            if f.cycle == self.case.get("cycles"):
                self.fail("预期此拍结束，实际仍在运行")
            before = debug.frame
            view = self.capture(debug)
            if debug.frame is not before or debug.reason or debug.dm != sim.dm:
                self.fail("预览改变了可见帧、停止原因或 DM")
            try:
                sim.step()
                debug.step()
                self.capture_panels(debug, view)
            except (RuntimeError, OSError) as exc:
                self.report["cycles"] = f.cycle + 1
                self.fail(str(exc))

        if sim.reason != STOPS[self.case["stop"]]:
            self.fail(f"预期 {STOPS[self.case['stop']]}，实际 {sim.reason}")
        if f.cycle != self.case.get("cycles", f.cycle):
            self.fail(f"预期在 CLK {self.case['cycles']} 结束，实际提前结束")
        if self.pending or self.absent:
            self.fail(f"预览 CLK {min(self.pending.keys() | self.absent.keys())} 超出结束拍")
        for cycle in self.case["checkpoints"]:
            if int(cycle) > f.cycle:
                self.fail(f"未到达检查点 CLK {cycle}")
        for name, count in self.counts.items():
            expected = len(self.case["writes"][name])
            if count != expected:
                self.fail(f"{name} 预期写入 {expected} 次，实际 {count} 次", self.origins.get(name))
        self.snapshot(sim, "最终", self.case["final"])
