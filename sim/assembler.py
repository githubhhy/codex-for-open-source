"""Two-pass ASIP assembler. Opcode prefixes come from the project's own RTL."""
from dataclasses import dataclass, field
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
VCS = ROOT / "rtl_code/vcs"
CORE = ROOT / "rtl_code/rtl/digital/asip/core"


def macros(file, width):
    text = (VCS / "system_defines" / file).read_text("gbk", errors="replace")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return {k.lower(): v.replace("_", "") for k, v in
            re.findall(r"^\s*\x60define\s+(\w+)\s+" + str(width) + r"'b([01?_]+)", text, re.M)}


PREFIX = macros("mnemonics.h", 10)
DEFS = macros("registers.h", 5)
SR_NAMES = list(DEFS)[list(DEFS).index("ar0"):][:32]
assert [int(DEFS[k], 2) for k in SR_NAMES] == list(range(32))
SPR = {k: i for i, k in enumerate(SR_NAMES)}
COND = {k: int(v, 2) for k, v in DEFS.items()
        if k not in SPR and k != "unused"}
for k, val in list(COND.items()):
    COND.update(dict.fromkeys(k.split("_"), val))
SHIFTS = "asr asl lsr lsl ror rol rcr rcl".split()
ALU = "add addn adds addc sub subn subs subc cmp min max and andn or orn xor xorn".split()
SPECIAL = "sqrt exp log2 recip ledl".split()
IRQ_VECTORS = (0x03, 0x13, 0x2B, 0x33, 0x43, 0x53)


class AssemblyError(ValueError):
    def __init__(self, line, message):
        self.line = line
        super().__init__(f"第 {line} 行 · {message}")


@dataclass
class Program:
    words: dict = field(default_factory=dict)
    lines: dict = field(default_factory=dict)
    symbols: dict = field(default_factory=dict)
    dm: tuple = field(default_factory=lambda: ({}, {}))
    initial: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    padding: dict = field(default_factory=dict)  # source line -> added NOPs
    origins: set = field(default_factory=set)  # explicit .org boundaries

    def hex(self):
        return "".join(f"{self.words.get(i, 0x81000000):08X}\n"
                       for i in range(max(self.words) + 1))


def check(ok, message):
    if not ok:
        raise ValueError(message)


def number(s, symbols):
    s = s.removeprefix("#")
    if s in symbols:
        return symbols[s]
    try:
        return int(s, 0 if re.match(r"[+-]?0[bx]", s) else 10)
    except ValueError:
        raise ValueError(f"无法识别整数或符号 {s}") from None


def bits(v, width, signed=False):
    lo = -(1 << (width - 1)) if signed else 0
    check(lo <= v < 1 << width, f"{v} 超出 {width} 位字段范围 {lo}…{(1<<width)-1}")
    return v & ((1 << width) - 1)


def reg(s, kind="r"):
    if kind == "sr" and s in SPR:
        return SPR[s]
    m = re.fullmatch(kind + r"(\d+)", s)
    check(m, f"需要 {kind.upper()} 寄存器，收到 {s}")
    return bits(int(m[1]), 2 if kind in ("acr", "ar") else 5)


def isr(s):
    return bool(re.fullmatch(r"r\d+", s))


def half(s):
    base, _, part = s.partition(".")
    check(part in ("h", "l"), f"{s} 需指定 .h 或 .l")
    return base, int(part == "h")


def pair(s):
    a, sep, b = s.partition(":")
    check(sep, "需要寄存器对 rA:rB")
    return reg(a) << 12 | reg(b) << 7


def memory(s, symbols, compact=False, bank=None):
    """Return DM index, mode, AR number and single-load low field."""
    m = re.fullmatch(r"dm([01])\((.+)\)", s)
    check(m, f"地址应写成 dm0(...) 或 dm1(...)，收到 {s}")
    q, x = int(m[1]), m[2]
    check(bank is None or bank == q, f"此操作数需要 DM{bank}")
    ar = re.fullmatch(r"(--)?(ar[0-3]|sp)(.*)", x)
    if not ar:
        check(not compact, "此格式仅支持 AR 寻址")
        if isr(x):
            return q, 0, 0, reg(x) << 7
        return q, 6, 0, bits(number(x, symbols), 16)
    pre, base, tail = ar.groups()
    sp = base == "sp"
    idx = 0 if sp else reg(base, "ar")
    field = sp << 15 | idx << 13
    if pre:
        check(not tail, "前减地址多出后缀")
        mode = 3
    elif tail in ("++", "++%", "++br"):
        mode = {"++": 2, "++%": 5, "++br": 7}[tail]
    elif re.fullmatch(r"\+r\d+", tail):
        check(not compact, "此格式无索引寄存器字段")
        mode = 1
        field |= reg(tail[1:]) << 7
    else:
        check(not tail or (not compact and tail[0] in "+-"), f"无效地址 {x}")
        mode = 4
        if tail:
            offset = number(tail[1:], symbols) * (-1 if tail[0] == "-" else 1)
            check(-4096 <= offset <= 4095, "地址偏移范围为 −4096…4095")
            field |= offset & 8191
    check(not sp or (not compact and mode in (2, 3, 4)), "此模式不支持 SP")
    return q, mode, idx, field


def encode(mnemonic, args, symbols):
    op, *mods = mnemonic.split(".")
    op = {"jump": "jmp", "led": "led0", "recipe": "recip"}.get(op, op)

    def take(choices, default=0):
        found = [s for s in mods if s in choices]
        check(len(found) <= 1, f"重复或冲突的后缀 {found}")
        if not found:
            return default
        mods.remove(found[0])
        return choices[found[0]]

    def flag(name, pos):
        return take({name: 1 << pos})

    def cond():
        return take(COND)

    def scale(low, high, limit=16):
        n = take({f"s{i}": i for i in range(limit)})
        return (n & 7) << low | (n >> 3) << high

    def sign():
        return take({"ss": 3, "su": 2, "us": 1, "uu": 0}, 3)

    def post():
        return flag("rnd", 6) | flag("sat", 5)

    def emit(name, fields=0):
        check(not mods, f"{op} 不支持后缀 {', '.join(mods)}")
        prefix = PREFIX[name]
        word = int(prefix.replace("?", "0"), 2) << 22 | fields
        assert re.fullmatch(prefix.replace("?", "."), f"{word:032b}"[:10]), name
        return word

    def need(n):
        check(len(args) == n, f"{op} 需要 {n} 个操作数")

    def imm(s, n, signed=False):
        return bits(number(s, symbols), n, signed)

    if op == "set":
        need(2)
        dst, val = args
        normal = isr(dst)
        return emit("set_1" if normal else "set_2",
                    reg(dst, "r" if normal else "sr") << 17 | imm(val, 16, True))
    if op == "move":
        need(2)
        d, a = args
        if d.startswith("acr"):
            t, h = half(d)
            return emit("move_4", reg(t, "acr") << 17 | h << 19 | reg(a) << 12 | cond())
        if a.startswith("acr"):
            return emit("move_3", reg(d) << 17 | reg(a, "acr") << 12 |
                        scale(8, 7) | post() | cond())
        if isr(d):
            return emit("move_1", reg(d) << 17 | reg(a, "sr") << 12)
        return emit("move_2", reg(d, "sr") << 17 | reg(a) << 12)
    if op in ("setb", "clrb"):
        need(2)
        return emit(op, reg(args[0], "sr") << 8 | imm(args[1], 4))
    if op in ("in", "out"):
        raise ValueError("当前 dsp_core 未连接 IO 单元，IN/OUT 无有效外设模型")
    if op in ("ld", "st"):
        need(2)
        d, mem = args if op == "ld" or isr(args[0]) else args[::-1]
        q, mode, _, field = memory(mem, symbols)
        return emit(op, mode << 27 | reg(d) << 17 | q << 16 | field)
    if op in ("dblld", "dblst"):
        need(4)
        if op == "dblld":
            d, x, a, y = args
            check(reg(d) != reg(a), "双载入需要两个不同目标")
        else:
            x, d, y, a = args
        _, m, i, _ = memory(x, symbols, True, 0)
        _, n, j, _ = memory(y, symbols, True, 1)
        return emit(op, m << 27 | reg(d) << 17 | reg(a) << 12 | n << 9 | i << 7 | j << 5)

    if op in ALU + SHIFTS:
        need(2 if op == "cmp" else 3)
        a, b = args[-2:]
        if op.startswith("sub"):
            a, b = b, a
        f = (0 if op == "cmp" else reg(args[0]) << 17) | reg(a) << 12
        if isr(b):
            return emit(op + "_1", f | reg(b) << 7 | cond())
        if op in SHIFTS:
            n = imm(b, 5)
            if op.startswith("r"):
                check(n <= (24 if op.startswith("rc") else 23), "旋转量超出 RTL 支持范围")
            return emit(op + "_2", f | n << 7 | cond())
        v = imm(b, 16 if op == "cmp" else 12, True)
        return emit(op + "_2", f | (v >> 12) << 17 | (v & 4095))
    if op in ("abs", "led0", "led1", "ledx"):
        need(2)
        f = reg(args[0]) << 17 | reg(args[1]) << 12 | cond()
        if op == "abs":
            return emit(op, f | flag("sat", 5))
        return emit({"led0": "led_1", "led1": "led_2", "ledx": "led_3"}[op], f)
    if op in ("andf", "orf", "xorf"):
        need(1)
        return emit(op, imm(args[0], 5) << 7)
    if op in ("jmp", "call", "ret", "reti"):
        f = take({f"d{i}": i for i in range(4)}) << 27
        if op in ("ret", "reti"):
            need(0)
            return emit(op, f)
        need(1)
        if op == "jmp":
            f |= cond()
            op = "jump"
        target = args[0]
        if isr(target):
            return emit(op + "_1", f | reg(target) << 12)
        return emit(op + "_2", f | imm(target, 16) << 6)
    if op == "rep":
        need(2)
        n = imm(args[0], 7)
        check(n, "REP 块长度不能为 0")
        return emit(op, reg(args[1]) << 8 | n)
    if op == "sleep" and args:
        need(1)
        return emit("sleep_2", imm(args[0], 16) << 6)
    if op in ("sleep", "nop"):
        need(0)
        return emit("sleep_1" if op == "sleep" else op)

    if op in ("addl", "subl", "cmpl"):
        need(2 if op == "cmpl" else 3)
        left, right = args[-2:]
        if op != "cmpl" and isr(args[0]):
            if op == "subl":
                right, left = left, right
            b, h = half(right)
            check(h or op == "addl", "SUBL 写 R 时只支持 .h")
            f = reg(args[0]) << 17 | reg(left, "acr") << 12 | reg(b) << 7 | post()
            return emit(op + ("_5" if h else "_6"), f | (cond() if op == "addl" else 0))
        f = cond() | (0 if op == "cmpl" else reg(args[0], "acr") << 17)
        u = reg(left, "acr")
        if ":" in right:
            return emit(op + "_4", f | u << 5 | pair(right))
        f |= u << 12
        if right.startswith("acr"):
            return emit(op + "_1", f | reg(right, "acr") << 10)
        b, h = half(right)
        return emit(op + ("_2" if h else "_3"), f | reg(b) << 7)
    if op in ("addlst", "sublst"):
        need(5)
        d, src, u, mem, rb = args
        b, h = half(src)
        q, mode, i, _ = memory(mem, symbols, True)
        check(mode == 2, "并行存储需要 arN++")
        check(h or op == "sublst", "ADDLST 只支持 .h")
        return emit(op + ("_1" if h else "_2"), reg(d) << 17 | q << 16 | i << 14 |
                    reg(u, "acr") << 12 | reg(b) << 7 | post() | reg(rb))
    if op in ("absl", "negl", "movel", "clr", "postop"):
        need(1 if op == "clr" else 2)
        f = reg(args[0], "acr") << 17 | cond()
        if op == "clr":
            return emit(op, f)
        src = args[1]
        if op == "postop":
            return emit(op, f | reg(src, "acr") << 10 | scale(19, 7) | post())
        if op == "movel":
            if ":" in src:
                return emit("movel_1", f | pair(src))
        else:
            f |= flag("sat", 5)
            if src.startswith("acr"):
                return emit(op + "_1", f | reg(src, "acr") << 12)
        a, h = half(src)
        return emit(op + "_2", f | reg(a) << 12 | h << 6)
    if op in ("mul", "mac", "mdm", "mulld", "macld", "muldblld", "conv"):
        need(5 if op.endswith("ld") else 3)
        t, a, b = args[:3]
        f = reg(t, "acr") << 17
        if op == "conv":
            _, m, i, _ = memory(a, symbols, True, 0)
            _, n, j, _ = memory(b, symbols, True, 1)
            return emit(op, f | m << 14 | i << 12 | n << 9 | j << 7 |
                        sign() << 5 | flag("sub", 3) | scale(19, 0))
        f |= reg(a) << 12 | reg(b) << 7
        if not op.endswith("ld"):
            return emit(op, f | sign() << 5 | scale(19, 0))
        d = reg(args[3])
        f |= d << 2
        if op == "muldblld":
            r = reg(args[4])
            check(d != r, "双载入需要两个不同目标")
            return emit(op, f | (r >> 2) << 19 | (r & 3) | flag("br0", 26) | flag("br1", 25))
        q, mode, idx, _ = memory(args[4], symbols, True)
        return emit(op, f | q << 1 | mode << 19 | idx << 25)
    if op in SPECIAL:
        need(2)
        dest, src = args
        f = cond() | (1 << 5 if op == "ledl" else SPECIAL.index(op) << 27)
        variant = 1
        if isr(dest):
            f |= reg(dest) << 17
        else:
            variant += 1
            f |= reg(dest, "acr") << 17
        if ":" in src:
            f |= pair(src)
        else:
            variant += 2
            f |= reg(src, "acr") << 10
        return emit(f"acc1_{variant}", f)
    if op == "butterfly":
        need(2)
        return emit(op, imm(args[0], 3) << 27 | imm(args[1], 3) << 9 |
                    scale(13, 0, 8) | flag("sat", 3) | flag("rnd", 2) | sign())
    raise ValueError(f"未知指令 {op}")


PIPELINE_WINDOW = 5  # The butterfly owns the AGU for issue plus five clocks.
# All users of the shared address generator, including implicit stack traffic.
_AGU_OPS = ("ld", "st", "dblld", "dblst", "in", "out", "mulld", "macld", "muldblld",
            "conv", "addlst_1", "sublst_1", "sublst_2", "call_1", "call_2", "ret",
            "reti", "butterfly")
_PATTERNS = {name: (int(bits.replace("?", "0"), 2), int(bits.replace("0", "1").replace("?", "0"), 2))
             for name, bits in PREFIX.items()}


def matches(word, entry):
    value, mask = _PATTERNS[entry]
    return word is not None and (word >> 22) & mask == value


# P6 writers compete with both P5 load ports, even when the P6 predicate
# ultimately disables its own write. All use bits [21:17] for the GPR.
_P6_WRITERS = ("move_3", "addl_5", "addl_6", "subl_5", "addlst_1", "sublst_1",
               "sublst_2", "acc1_1", "acc1_3")
_P6_PREFIXES = {prefix for prefix in range(1024)
                if any(matches(prefix << 22, op) for op in _P6_WRITERS)}

# Five-bit register fields actually read, excluding immediates and destinations.
_READ_OPS = {
    (12,): "move_2 move_4 jump_1 call_1 abs led_1 led_2 led_3 absl_2 negl_2 movel_2".split()
           + [op+"_2" for op in ALU+SHIFTS],
    (7,): "addl_2 addl_3 subl_2 subl_3 cmpl_2 cmpl_3 addl_5 addl_6 subl_5".split(),
    (12, 7): "addl_4 subl_4 cmpl_4 movel_1 acc1_1 acc1_2 mul mac mdm mulld macld muldblld".split()
             + [op+"_1" for op in ALU+SHIFTS],
    (7, 0): ["addlst_1", "sublst_1", "sublst_2"],
    (17, 12): ["dblst"],
    (8,): ["rep"],
}
_READ_FIELDS = {prefix: fields for fields, entries in _READ_OPS.items()
                for prefix in range(1024) if any(matches(prefix << 22, op) for op in entries)}


def reads_gpr(word, regno):
    if matches(word, "ld") or matches(word, "st"):
        indexed = (word >> 27 & 7) in (0, 1)
        return ((indexed and (word >> 7 & 31) == regno) or
                (matches(word, "st") and (word >> 17 & 31) == regno))
    if matches(word, "butterfly"):
        return regno in (26, 27)
    return any((word >> shift & 31) == regno for shift in _READ_FIELDS.get(word >> 22, ()))


def _nonzero_immediate(word):
    """P3 immediate bus also supplies the butterfly's DM1 offset at P6/P7."""
    if matches(word, "set_1") or matches(word, "set_2"):
        return bool(word & 0xffff)
    if matches(word, "jump_2") or matches(word, "sleep_2"):
        return bool(word >> 6 & 0xffff)
    if matches(word, "setb") or matches(word, "clrb"):
        return True  # one-hot bit mask, even for bit zero
    if matches(word, "cmp_2"):
        return bool(word & 0x1e0fff)
    if any(matches(word, op+"_2") for op in ALU):
        return bool(word & 0xfff)
    if (any(matches(word, op+"_2") for op in SHIFTS)
            or any(matches(word, op) for op in ("andf", "orf", "xorf"))):
        return bool(word >> 7 & 31)
    return False


def dual_load_targets(word):
    """The two destination fields are packed differently in DBLLD and MULDBLLD."""
    if matches(word, "dblld"):
        return (word >> 17 & 31, word >> 12 & 31)
    if matches(word, "muldblld"):
        return (word >> 2 & 31, (word >> 17 & 28) | (word & 3))
    return ()


def pipeline_hazard(prev, word, distance):
    """Decode dependencies using elapsed clocks, including flushed words."""
    if prev is None or word is None or not 1 <= distance <= PIPELINE_WINDOW:
        return None
    if matches(prev, "butterfly"):
        for entry in _AGU_OPS:
            if matches(word, entry):
                op = entry.split("_")[0].upper()
                effect = "栈访问和返回地址" if op in ("CALL", "RET", "RETI") else "访存及蝶形写回"
                return f"BUTTERFLY-{op}", f"蝶形运算仍占用访存通路，{op} 可能影响{effect}，建议至少间隔 5 拍"
        if distance in (3, 4) and _nonzero_immediate(word):
            return "BUTTERFLY-IMM", "立即数可能偏移蝶形的 DM1 写地址，请避开蝶形译码后的第 3、4 拍"
    if distance != 1:
        return None
    if prev >> 22 in _P6_PREFIXES:
        dest = prev >> 17 & 31
        stale = reads_gpr(word, dest)
        if targets := dual_load_targets(word):
            second = targets[1]
            extra = f"，同时可能读到 R{dest} 旧值" if stale else ""
            return "P6-DUAL", f"长运算与双载入同拍写回，第二路 R{second} 可能漏写{extra}"
        if stale:
            code = "MOVE-ST" if matches(prev, "move_3") and matches(word, "st") else "P6-RAW"
            return code, f"长运算结果尚不可用，后条指令可能读到 R{dest} 旧值"
    if matches(prev, "set_2") and (prev >> 17 & 31) in (SPR["stp0"], SPR["stp1"]):
        if matches(word, "conv"):
            ports = ((word >> 12 & 3, word >> 14 & 7), (word >> 7 & 3, word >> 9 & 7))
        elif matches(word, "dblld"):
            ports = ((word >> 7 & 3, word >> 27 & 7), (word >> 5 & 3, word >> 9 & 7))
        else:
            return None
        if any(ar < 2 and mode in (2, 3, 5, 7) for ar, mode in ports):
            return "STP-DUAL", "设置 STP 后立即双路寻址可能使用旧步长"
    return None


def pipeline_conflicts(program):
    """Check straight-line code and potential direct targets without changing PM."""
    for addr, word in program.words.items():
        if addr not in program.lines:
            continue  # inserted NOP without a source line
        line = program.lines[addr]
        for distance in range(1, PIPELINE_WINDOW+1):
            risk = pipeline_hazard(program.words.get(addr-distance), word, distance)
            if risk:
                yield addr, f"第 {line} 行 · {risk[1]}"
        if not (matches(word, "jump_2") or matches(word, "call_2")):
            continue
        target = (word >> 6) & 0x7ff
        slots = (word >> 27) & 3
        # The target follows JMP/CALL by four clocks regardless of slot count.
        if target == addr+slots+1:
            continue
        for offset in range(PIPELINE_WINDOW):
            dest = target + offset
            for src in range(addr+4+offset-PIPELINE_WINDOW, addr+slots+1):
                risk = pipeline_hazard(program.words.get(src), program.words.get(dest), addr+4+offset-src)
                if risk:
                    yield dest, (f"第 {line} 行 · 若跳转至 {target:04X}，第 {program.lines[src]} 行到"
                                 f"第 {program.lines[dest]} 行 · {risk[1]}")


def pipeline_warnings(program):
    for _, message in pipeline_conflicts(program):
        yield message


def _encode_image(source, _padding=None):
    """Encode an individual layout pass. Also used to probe raw RTL in tests."""
    p = Program(padding=dict(_padding or {}))
    pc, pending, line = 0, [], 1

    def define(name, value):
        check(re.fullmatch(r"[a-z_]\w*", name), f"无效符号 {name}")
        check(not re.fullmatch(r"(?:r|sr|acr|ar)\d+|sp", name), "寄存器名不能作为标签")
        check(name not in p.symbols, f"重复定义 {name}")
        p.symbols[name] = value

    try:
        for line, raw in enumerate(source.splitlines(), 1):
            s = re.split(r";|//", raw)[0].strip().lower()
            label = re.match(r"^([a-z_]\w*)\s*:", s)
            if label:
                define(label[1], pc)
                s = s[label.end():].strip()
            if not s:
                continue
            op, *rest = s.split(None, 1)
            args = [a.strip() for a in rest[0].split(",")] if rest else []
            check(all(args), "缺少操作数")
            if op == ".org":
                check(len(args) == 1, ".org 需要一个地址")
                pc = bits(number(args[0], p.symbols), 11)
                p.origins.add(pc)
            elif op == ".equ":
                check(len(args) == 2, ".equ 需要名称和值")
                define(args[0], number(args[1], p.symbols))
            else:
                if op not in (".dm0", ".dm1", ".reg"):
                    for _ in range(p.padding.get(line, 0)):
                        check(pc < 1408 and pc not in p.lines, "调度后 PM 空间不足或地址冲突")
                        p.words[pc], p.lines[pc] = 0x81000000, line
                        pc += 1
                    check(pc < 1408, "超出本版 PM 实装的 1408 字")
                    check(pc not in p.lines, f"地址 0x{pc:04X} 重复")
                    p.lines[pc] = line
                    pending.append((line, pc, op, args))
                    pc += 1
                else:
                    pending.append((line, pc, op, args))
        for line, pc, op, args in pending:
            if op in (".dm0", ".dm1"):
                check(len(args) >= 2, "需要起始地址和至少一个数据")
                start = bits(number(args[0], p.symbols), 16)
                bank = p.dm[int(op[-1])]
                for i, s in enumerate(args[1:], start):
                    check(not 0x600 <= i < 0x800, "DM 0x0600…0x07ff 未实装")
                    check(i < 65536 and i not in bank, f"DM 地址 {i} 越界或重复")
                    bank[i] = bits(number(s, p.symbols), 24, True)
            elif op == ".reg":
                check(len(args) == 2, ".reg 需要通用寄存器和值")
                idx = reg(args[0])
                check(idx not in p.initial, f"重复初始化 R{idx}")
                p.initial[idx] = bits(number(args[1], p.symbols), 24, True)
            elif op == ".word":
                check(len(args) == 1, ".word 需要一个指令字")
                p.words[pc] = bits(number(args[0], p.symbols), 32, True)
            else:
                p.words[pc] = encode(op, args, p.symbols)
        check(p.words, "没有可执行指令")
        p.warnings.extend(pipeline_warnings(p))
    except ValueError as exc:
        raise AssemblyError(line, str(exc)) from None
    return p


def _writes_gpr(word, regno):
    """Kill a known indirect target whenever the register might be overwritten."""
    if targets := dual_load_targets(word):
        return regno in targets
    if matches(word, "mulld") or matches(word, "macld"):
        return regno == (word >> 2 & 31)
    if (word >> 17 & 31) != regno:
        return False
    return word >> 22 in _P6_PREFIXES or any(matches(word, op) for op in
        ("set_1", "move_1", "ld", "arith_16b", "logic_16b", "shift_16b"))


_TRANSFERS = ("jump_1", "jump_2", "call_1", "call_2", "ret", "reti")


def _writes_sr(word, sr):
    return (((matches(word, "set_2") or matches(word, "move_2")) and (word >> 17 & 31) == sr)
            or ((matches(word, "setb") or matches(word, "clrb")) and (word >> 8 & 31) == sr))


def _table_values(image, load, cache):
    """Only fold preloaded on-chip words that no program write can alias."""
    bank, mode = load >> 16 & 1, load >> 27 & 7
    if mode == 6:
        addresses = (load & 0xffff,)
    elif mode == 0:
        addresses = _register_values(image, load >> 7 & 31, cache)
    else:
        return None
    data = image.dm[bank]
    if not addresses or any(a >= 0x600 or a not in data for a in addresses):
        return None
    for word in image.words.values():
        if matches(word, "dblst") or matches(word, "butterfly"):
            return None
        # CALL and external interrupts push into DM1 independently of ST.
        if bank and (matches(word, "call_1") or matches(word, "call_2")
                     or _writes_sr(word, SPR["int_en"])):
            return None
        if (word >> 16 & 1) != bank:
            continue
        if any(matches(word, op) for op in ("addlst_1", "sublst_1", "sublst_2")):
            return None
        if matches(word, "st") and ((word >> 27 & 7) != 6 or (word & 0xffff) in addresses):
            return None
    return tuple(data[a] & 0xffff for a in addresses)


def _register_values(image, regno, cache):
    """Preserve all 16 address bits until a PM fetch, including reset and skipped writes."""
    if regno in cache:
        return cache[regno]
    cache[regno] = None  # recursion through a writer is not a constant expression
    values = [image.initial.get(regno, 0) & 0xffff]
    for word in image.words.values():
        if not _writes_gpr(word, regno):
            continue
        if matches(word, "set_1"):
            values.append(word & 0xffff)
            continue
        if matches(word, "ld"):
            loaded = _table_values(image, word, cache)
            if loaded is None or len(values)+len(loaded) > 2048:
                return None
            values.extend(loaded)
            continue
        # Only operations whose low bits are independent of the flags and
        # high bits. SUB encodes the subtrahend in the first register field.
        op = next((op for op in ("add_1", "add_2", "addn_1", "addn_2",
                                 "sub_1", "sub_2", "subn_1", "subn_2")
                   if matches(word, op)), None)
        if op is None:
            return None
        a = _register_values(image, word >> 12 & 31, cache)
        imm = ((word & 0xfff) ^ 0x800) - 0x800
        b = (imm,) if op.endswith("_2") else _register_values(image, word >> 7 & 31, cache)
        # Bound products of alternatives, never discard just some paths.
        if a is None or b is None or len(values) + len(a)*len(b) > 2048:
            return None
        values.extend(((y-x if op.startswith("sub") else x+y) & 0xffff)
                      for x in a for y in b)
    cache[regno] = tuple(values)
    return cache[regno]


def _targets(image, pc, calls, cache):
    """Return known PM targets, or None for a computed destination."""
    word = image.words[pc]
    if matches(word, "jump_2") or matches(word, "call_2"):
        return (word >> 6 & 0x7ff,)
    if matches(word, "jump_1") or matches(word, "call_1"):
        values = _register_values(image, word >> 12 & 31, cache)
        return None if values is None else tuple(v & 0x7ff for v in values)
    if calls and matches(word, "ret"):
        return calls
    # Standalone returns can have a preloaded SP and stack. Do not infer
    # pointers from arbitrary data that happens to look like a PM address.
    for addr in range(pc-1, -1, -1):
        value = image.words.get(addr, 0x81000000)
        if any(matches(value, op) for op in _TRANSFERS):
            break
        if (value >> 17 & 31) == SPR["sp"]:
            if matches(value, "move_2"):
                break
            if matches(value, "set_2"):
                slot = (value-1) & 0xffff
                if slot in image.dm[1]:
                    return (image.dm[1][slot] & 0x7ff,)
                break
    return None


def _layout(image, original, padding):
    """Adjust field widths for the original logical blocks, including added words."""
    physical = {line: pc for pc, line in image.lines.items()}
    for pc, word in original.words.items():
        repeat = matches(word, "rep")
        if not repeat and not any(matches(word, op) for op in _TRANSFERS):
            continue
        count = word & 127 if repeat else word >> 27 & 3
        line = original.lines[pc]
        extra = 0
        for i in range(pc+1, pc+count+1):
            member = original.lines.get(i)
            extra += padding.get(member, 0)
            if member and physical[member] != physical[line]+i-pc+extra:
                raise AssemblyError(line, "固定地址阻止扩展循环或延迟槽")
        if not extra:
            continue
        if repeat:
            if count+extra > 127:
                raise AssemblyError(line, "补足间隔后 REP 块超过 127 个字")
            image.words[physical[line]] = (word & ~127) | (count+extra)
        else:
            if count+extra > 3:
                raise AssemblyError(line, "补足间隔需要超过 3 个延迟槽，请移出有依赖的指令")
            image.words[physical[line]] = (image.words[physical[line]] & ~(3 << 27)) | ((count+extra) << 27)
    return physical


def _irq_returns(image, edges, calls):
    """Recognize isolated handlers whose direct subcalls preserve the IRQ stack."""
    # Exclude code entered by normal execution, including delayed transfers.
    reachable, todo = set(), [0]
    while todo:
        pc = todo.pop()
        if pc in reachable or pc >= 1408:
            continue
        reachable.add(pc)
        word = image.words.get(pc)
        # Only a reachable CALL contributes a normal continuation. Following
        # every RET to every caller would connect main to unrelated ISR calls.
        if matches(word, "call_1") or matches(word, "call_2"):
            todo.append(pc+1+(word >> 27 & 3))
        if calls and matches(word, "ret") and not (word >> 27 & 3):
            continue
        todo.extend(dest for dest, _ in edges.get(pc, ((pc+1, 1),)) if dest is not None)
    # Summarize a helper only after its matching RET. Never follow the
    # all-callers approximation here, or a recursive/unbalanced path could
    # incorrectly qualify as a hardware return.
    balanced = set()
    for vector in image.origins.intersection(IRQ_VECTORS):
        pc = vector
        stack = []
        active = set()
        while pc in image.words and pc not in reachable:
            word = image.words[pc]
            if matches(word, "reti"):
                if not stack and not (word >> 27 & 3):
                    yield image.lines[pc]
                break
            if matches(word, "call_2") and not (word >> 27 & 3):
                target = word >> 6 & 0x7ff
                if target in active:
                    break
                if target in balanced:
                    pc += 1
                else:
                    active.add(target)
                    stack.append((target, pc+1))
                    pc = target
                continue
            if matches(word, "ret") and stack and not (word >> 27 & 3):
                target, pc = stack.pop()
                active.remove(target)
                balanced.add(target)
                continue
            if matches(word, "ld") and (word >> 27 & 7) in (0, 6):
                pc += 1
                continue
            if (any(matches(word, op) for op in _TRANSFERS + _AGU_OPS + ("rep",))
                    or _writes_sr(word, SPR["sp"])):
                break
            pc += 1


def _edges(image):
    """Control-flow edges carry elapsed clocks, including flushes."""
    words = image.words
    calls = tuple(pc+1+(word >> 27 & 3) for pc, word in words.items()
                  if matches(word, "call_1") or matches(word, "call_2"))
    edges, transfers, cache = {}, {}, {}
    for pc, word in words.items():
        if matches(word, "rep"):
            end = pc + (word & 127)
            edges.setdefault(end, [(end+1, 1)]).append((pc+1, 1))
        elif any(matches(word, op) for op in _TRANSFERS):
            slots = word >> 27 & 3
            last = pc+slots
            distance = 4 + int(matches(word, "ret") or matches(word, "reti")) - slots
            targets = _targets(image, pc, calls, cache)
            transfers[image.lines[pc]] = targets
            paths = [(addr, distance) for addr in dict.fromkeys(targets or (None,))]
            if (matches(word, "jump_1") or matches(word, "jump_2")) and word & 31:
                paths.append((last+1, distance))
            edges[last] = paths
    if None in transfers.values() and image.origins.intersection(IRQ_VECTORS):
        for line in _irq_returns(image, edges, calls):
            # Keep the unknown edge for reservation checks. Hardware saves
            # the post-layout PC, so there is no literal pointer to relocate.
            if transfers[line] is None:
                transfers[line] = ()
    return edges, transfers


def _required_padding(image, edges):
    """Walk only as far as the longest resource reservation can reach."""
    required = {}
    words = image.words
    for start, producer in words.items():
        if matches(producer, "butterfly"):
            window = PIPELINE_WINDOW
        elif producer >> 22 in _P6_PREFIXES or matches(producer, "set_2"):
            window = 1
        else:
            continue
        todo, seen = [(start, 0)], set()
        while todo:
            pc, elapsed = todo.pop()
            if (pc, elapsed) in seen:
                continue
            seen.add((pc, elapsed))
            for dest, clocks in edges.get(pc, ((pc+1, 1),)):
                distance = clocks+elapsed
                if distance > window:
                    continue
                if dest is None:
                    if any(pipeline_hazard(producer, w, distance) for w in words.values()):
                        raise AssemblyError(image.lines[start], "间接转移目标未知，无法保证跨分支间隔，请使用标签或调整延迟槽")
                    continue
                risk = pipeline_hazard(producer, words.get(dest), distance)
                if risk:
                    line = image.lines[dest]
                    safe = 5 if risk[0] == "BUTTERFLY-IMM" else window+1
                    required[line] = max(required.get(line, 0), safe-distance)
                    continue  # recheck the resulting path after relocation
                if distance < window:
                    todo.append((dest, distance))
    return required


def assemble(source):
    """Encode exactly the supplied instructions. Diagnostics never change the image."""
    return _encode_image(source)


def assemble_scheduled(source):
    """Explicit compiler experiment for comparing a different, rescheduled image."""
    original = assemble(source)
    image = original
    physical = {line: pc for pc, line in original.lines.items()}
    padding = {}
    edges, initial = _edges(original)
    while True:
        needed = _required_padding(image, edges)
        if not needed:
            image.warnings.clear()
            # Inserted NOPs have no source breakpoint of their own.
            image.lines = {pc: line for line, pc in physical.items()}
            return image
        for line, count in needed.items():
            padding[line] = padding.get(line, 0) + count
            if padding[line] > PIPELINE_WINDOW:
                raise AssemblyError(line, "无法在固定布局中满足流水线间隔")
        image = _encode_image(source, padding)
        physical = _layout(image, original, padding)
        edges, current = _edges(image)
        for line, targets in initial.items():
            if targets is None:
                if any(physical[n]-padding.get(n, 0) != pc for pc, n in original.lines.items()):
                    raise AssemblyError(line, "动态目标可能因地址移动而失效，请使用可重定位的标签")
                continue
            relocated = tuple(physical[original.lines[t]]-padding.get(original.lines[t], 0)
                              if t in original.lines else t for t in targets)
            if relocated != current[line] or any(t not in original.lines and t in image.words for t in targets):
                raise AssemblyError(line, "补足间隔会改变固定跳转或栈目标，请用标签指定程序地址")
