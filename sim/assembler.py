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


def assemble(source):
    p = Program()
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
            elif op == ".equ":
                check(len(args) == 2, ".equ 需要名称和值")
                define(args[0], number(args[1], p.symbols))
            else:
                pending.append((line, pc, op, args))
                if op not in (".dm0", ".dm1", ".reg"):
                    check(pc < 1408, "超出本版 PM 实装的 1408 字")
                    check(pc not in p.lines, f"地址 0x{pc:04X} 重复")
                    p.lines[pc] = line
                    pc += 1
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
        # MOVE_3 writes R at P6. An immediately following ST can sample stale data.
        for addr, word in p.words.items():
            if addr - 1 not in p.words:
                continue
            prev = p.words[addr - 1]
            if (re.fullmatch(PREFIX["move_3"].replace("?", "."), f"{prev:032b}"[:10])
                    and re.fullmatch(PREFIX["st"].replace("?", "."), f"{word:032b}"[:10])
                    and ((prev ^ word) >> 17 & 31) == 0):
                p.warnings.append(f"第 {p.lines[addr]} 行 · MOVE 后立即 ST 可能读到旧值，建议间隔一条 NOP")
    except ValueError as exc:
        raise AssemblyError(line, str(exc)) from None
    return p

