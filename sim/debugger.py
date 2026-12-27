"""Source stepping on a bounded, read-ahead window of real RTL snapshots."""
from collections import ChainMap, deque
from dataclasses import dataclass

from .assembler import dual_load_targets, matches
from .engine import NAMES, Simulation, initial_dm, read_dm_word


@dataclass(frozen=True)
class Result:
    cycle: int
    name: str
    value: str


@dataclass(frozen=True)
class Preview:
    line: int
    pc: int
    issued: int
    results: tuple
    note: str = ""
    missing: tuple = ()  # expected dual-load writeback ports absent at the sampled edge

    @property
    def target(self):
        return max((r.cycle for r in self.results + self.missing), default=self.issued)


@dataclass(frozen=True)
class Panels:
    """Register and memory view at a stop. The underlying RTL state stays untouched."""
    values: tuple
    dm: tuple
    accesses: tuple


@dataclass(frozen=True)
class Stage:
    """An instruction slot at the visible edge. P1 has not reached decode yet."""
    pc: int
    word: str
    line: int | None
    decoded_at: int | None
    bubble: bool = False


def _sr_target(word):
    if matches(word, "set_2") or matches(word, "move_2"):
        return 36 + (word >> 17 & 31)
    if matches(word, "setb") or matches(word, "clrb"):
        return 36 + (word >> 8 & 31)
    return None


class DebugSession:
    """The GUI consumes snapshots in order, even after inspecting a future write.

    No new input is possible between clock edges in the core debugger. Editing
    the program or changing memory settings discards the entire window.
    """
    def __init__(self, program, memory="macro", x_dm=False, *, startup=False):
        self.memory, self.x_dm = memory, x_dm
        self._core = Simulation(program, memory, x_dm, track_writes=True, startup=startup)
        self._start()

    def _start(self):
        self.program = self._core.program
        self.frame = self._core.frame
        self.reason = ""
        self.dm = tuple(bank.copy() for bank in self._core.dm)
        self._ahead = deque()
        self._fault = None
        self._history = deque(maxlen=6)
        self.edge_risks = ()
        self.first_risk = ""

    @property
    def current_line(self):
        """The next source instruction to issue, including explicit NOPs and delay slots."""
        if not self.reason and not self.frame.startup and not self.frame.bubble:
            return self.program.lines.get(self.frame.pm_address)
        return None

    def next_source(self):
        """Return the next real instruction, even during a flush or an .org gap."""
        if self.reason or self.frame.startup:
            return None
        if self.current_line:
            return self.frame
        # A straight run of empty addresses cannot exceed the implemented PM.
        # Include the return flush, and stop immediately at a fault or shutdown.
        for distance in range(1, 1408 + 6):
            self._fill(distance)
            if len(self._ahead) < distance:
                break
            f, reason, _ = self._ahead[distance - 1]
            if reason:
                break
            if not f.bubble and f.pm_address in self.program.lines:
                return f
        return None

    def reset(self, program, *, startup=False):
        self._core.reset(program, startup=startup)
        self._start()

    def close(self):
        self._core.close()

    def read_dm(self, bank, address):
        return read_dm_word(self.dm, self.dm_unknown_by_default, bank, address)

    @property
    def dm_unknown_by_default(self):
        return self.x_dm or not self.frame.image_ready

    def _fill(self, clocks):
        while len(self._ahead) < clocks and not self._core.reason and self._fault is None:
            try:
                f = self._core.step()
            except (RuntimeError, OSError) as exc:
                # The user can still inspect every successful edge before the
                # failure, including breakpoints inside the look-ahead window.
                cycle = self.frame.cycle + len(self._ahead) + 1
                self._fault = f"CLK {cycle} · {exc}"
                break
            self._ahead.append((f, self._core.reason, self._core.edge_risks))

    def step(self):
        if self.reason:
            return self.frame
        self._fill(1)
        if not self._ahead:
            raise RuntimeError(self._fault)
        prev = self.frame
        if not prev.startup:
            self._history.append(prev)
        self.frame, self.reason, self.edge_risks = self._ahead.popleft()
        if not prev.image_ready and self.frame.image_ready:
            self.dm = initial_dm(self.program)
        if self.edge_risks and not self.first_risk:
            self.first_risk = self.risk_text()
        for bank, addr, write, value in self.frame.accesses:
            if write and not 0x600 <= addr < 0x800:
                self.dm[bank][addr] = value
        return self.frame

    def risk_text(self):
        def position(pc):
            line = self.program.lines.get(pc & 0x7ff)
            return f"第 {line} 行" if line else f"PC {pc:04X}"

        return "  ".join(f"{code} · {position(src)} → {position(dst)} · {message}"
                         for code, src, dst, message in self.edge_risks)

    def write_sources(self):
        origins = {}
        for delay, index in self.frame.writes:
            if delay <= len(self._history):
                source = self._history[-delay]
                line = self.program.lines.get(source.pm_address)
                if line and not source.bubble:
                    origins[NAMES[index]] = line
        return origins

    def stages(self):
        """P1 through P6, using the sampled PM address and actual decode history.

        P1 is speculative. Older slots follow dynamic instructions (including
        repeats and flushes), never adjacent source lines or look-ahead frames.
        Only expose the P6 late port when selected. Writes are sampled separately.
        """
        f = self.frame
        pc = f.pipeline.pm_latch
        addr = pc & 0x7ff
        word = self.program.words.get(addr, 0x81000000 if addr < 1408 else 0)
        slots = [Stage(pc, f"{word:08X}", self.program.lines.get(addr), None)]
        if f.startup:
            # The boot NOP is a testbench input. Neither it nor reset
            # address zero owns a source line or a downstream slot.
            return (slots[0] if f.startup.p1_valid else None, None, None, None, None, None)
        for age in range(5):
            if age > len(self._history) or (age == 4 and f.pipeline.late_port != "1"):
                slots.append(None)
                continue
            src = self._history[-age] if age else f
            line = None if src.bubble else self.program.lines.get(src.pm_address)
            slots.append(Stage(src.pc, src.word, line, src.cycle, src.bubble))
        return tuple(slots)

    def panels(self, instruction=False):
        """Show either the visible edge or the effects of already issued instructions.

        At visible CLK C, the instruction at C has NOT run. A write observed at
        C+d belongs to the instruction view only when its decode was before C.
        Rebuild from the bounded window at each stop, so F5, breakpoints, REP
        and changing views don't require separate copies of the simulation.
        """
        current = self.frame
        if not instruction or self.reason or not self._history:
            return Panels(current.values, self.dm, current.accesses)
        self._fill(5)  # longest write is six clocks from decode, one already elapsed
        values = list(current.values)
        stores = ({}, {})
        accesses = []
        last = self._history[-1]
        last_word = None if last.bubble else int(last.word, 16)
        next_word = None if current.bubble else int(current.word, 16)
        butterflies = {f.cycle for f in self._history
                       if not f.bubble and matches(int(f.word, 16), "butterfly")}

        for offset, (edge, _, _) in enumerate(self._ahead, 1):
            if offset > 5:
                break
            # AR post-increment, stack and loop sequencing are visible at T+2.
            # Explicit SR writes and the ALU's FL0 results arrive at T+3.
            if offset == 1:
                values[36:] = edge.values[36:]
            if offset == 2:
                idx = _sr_target(last_word)
                if idx is not None:
                    values[idx] = edge.values[idx]
                values[48] = edge.values[48]
                # GUARDS01/23 are aliases of the top bytes of the four ACRs.
                for idx in range(32, 36):
                    values[idx] = edge.values[idx][:2] + values[idx][2:]
            # MAC writes only its own nibble at T+4. Don't borrow a younger
            # instruction's ALU flags, or its explicit write of all of FL0.
            if offset == 3 and _sr_target(next_word) != 48:
                values[48] = values[48][:2] + edge.values[48][2] + values[48][3]
            for age, idx in edge.writes:
                if age > offset:
                    values[idx] = edge.values[idx]

            # Ordinary memory requests arrive at T+2. Butterfly owns the
            # shared ports for several clocks, with stores at T+5 and T+6.
            owner = next((t for t in butterflies if 2 <= edge.cycle - t <= 6),
                         edge.cycle - 2)
            if owner >= current.cycle:
                continue
            for bank, addr, write, value in edge.accesses:
                if owner == last.cycle:
                    accesses.append((bank, addr, write, value))
                if write and not 0x600 <= addr < 0x800:
                    stores[bank][addr] = value
            if edge.cycle - 6 in butterflies:
                values[37] = edge.values[37]  # final butterfly AR1 update
        values[54] = values[32][:2] + values[33][:2]
        values[55] = values[34][:2] + values[35][:2]
        return Panels(tuple(values), tuple(ChainMap(new, old) for new, old in zip(stores, self.dm)),
                      tuple(accesses))

    def preview(self):
        """Read the just-selected dynamic instruction's effects, never a later writer."""
        current = self.frame
        line = self.current_line
        if not line:
            return None
        word = int(current.word, 16)

        def is_op(*ops):
            return any(matches(word, op) for op in ops)

        def observed(results=(), note=""):
            return Preview(line, current.pc, current.cycle, tuple(results), note)

        if is_op("nop"):
            return observed(note="NOP · 无写回")
        if is_op("butterfly", "conv"):
            horizon = 6
        elif is_op("set_2", "move_2", "setb", "clrb", "andf", "orf", "xorf",
                   "cmp_1", "cmp_2", "sleep_1", "sleep_2"):
            horizon = 3
        elif is_op("rep", "st", "dblst"):
            horizon = 2
        elif is_op("jump_1", "jump_2", "call_1", "call_2"):
            horizon = 4
        else:
            horizon = 5
        self._fill(horizon)
        samples = []
        for delay, (f, _, _) in enumerate(self._ahead, 1):
            if delay > horizon:
                break
            for age, idx in f.writes:
                if age == delay:
                    samples.append(Result(f.cycle, NAMES[idx], f.values[idx]))
            if ((delay == 2 and is_op("st", "dblst", "addlst_1", "sublst_1", "sublst_2",
                                      "call_1", "call_2")) or
                    (delay in (5, 6) and is_op("butterfly"))):
                for bank, addr, write, value in f.accesses:
                    if write:
                        suffix = "未实装" if 0x600 <= addr < 0x800 else ""
                        samples.append(Result(f.cycle, f"DM{bank}[{addr:04X}]{suffix}", value))
            # These are register or control snapshots, not inferred write enables.
            if delay == 2 and is_op("rep"):
                for idx in (50, 51, 52):
                    samples.append(Result(f.cycle, NAMES[idx], f.values[idx]))
            if delay == 3 and is_op("set_2", "move_2", "setb", "clrb"):
                idx = _sr_target(word)
                samples.append(Result(f.cycle, NAMES[idx], f.values[idx]))
            if ((delay == 3 and is_op("andf", "orf", "xorf", "cmp_1", "cmp_2")) or
                    (delay == 4 and is_op("cmpl_1", "cmpl_2", "cmpl_3", "cmpl_4"))):
                samples.append(Result(f.cycle, "FL0", f.values[48]))
            if delay == 3 and is_op("sleep_1", "sleep_2"):
                samples.append(Result(f.cycle, "MEM_EN", f.ports[-1]))
            if ((delay == 4 and is_op("jump_1", "jump_2", "call_1", "call_2")) or
                    (delay == 5 and is_op("ret", "reti"))):
                samples.append(Result(f.cycle, "DECODE", "----" if f.bubble else f"{f.pc:04X}"))
        targets = dual_load_targets(word)
        if targets and len(self._ahead) >= 4:
            # Both load ports normally commit at T+4. A simultaneous older
            # operation can win one port even if the bypass still sees the load.
            edge = self._ahead[3][0]
            missing = tuple(Result(edge.cycle, NAMES[i], edge.values[i]) for i in targets
                            if (4, i) not in edge.writes)
            if missing:
                return Preview(line, current.pc, current.cycle, tuple(samples), missing=missing)
        if self._fault and len(self._ahead) < horizon and not samples:
            return observed(note="预览不完整，可逐拍查看至出错前一拍")
        if not samples:
            if len(self._ahead) < horizon:
                return observed(note="仿真已结束，未观察到写回")
            return observed(note="未观察到目标写回，请检查条件和同拍写入")
        return observed(samples)
