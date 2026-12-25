"""Fixed-point reference for scheduled ASIP programs. No RTL, encoder or trace imports."""
from dataclasses import dataclass, field
import math
import re

MASK = (1 << 24) - 1
SCALE = (0, 1, 2, 3, -1, -2, -3, 24, 10, 12, 14, 20, -10, -12, -14, -24)
ARITH = "add adds addc addn sub subs subc subn cmp".split()
LOGIC = "max min and andn or orn xor xorn".split()
SHIFTS = "asr asl lsr lsl ror rol rcr rcl".split()


def signed(value, width=24):
    half = 1 << (width - 1)
    return (value + half) % (2 * half) - half


def conditions(flags):
    """Truth values for the 23 defined encodings, one name per encoding."""
    z, n, c, v, mz, mn, ms = (bool(flags & (1 << k)) for k in range(7))
    less = n != v
    return dict(ut=True, eq=z, ne=not z, ugt=c and not z, uge=c,
                ule=z or not c, ult=not c, sgt=not (z or less), sge=not less,
                sle=z or less, slt=less, mi=n, pl=not n, vs=v, vc=not v,
                meq=mz, mne=not mz, mgt=not (mz or mn), mge=not mn,
                mle=mz or mn, mlt=mn, mvs=ms, mvc=not ms)


def clamp(value, width):
    half = 1 << (width - 1)
    return max(-half, min(half - 1, value))


def scale(value, code):
    shift = SCALE[code]
    return value << shift if shift >= 0 else value >> -shift


MV, MS, MN, MZ = 0x80, 0x40, 0x20, 0x10


@dataclass(frozen=True)
class MacResult:
    value: int
    overflow: bool
    saturated: bool

    def flags(self, old, enable=MV | MS | MN | MZ):
        """MS/MV accumulate events. MN/MZ describe only the latest enabled result."""
        updated = old & (MV | MS)
        if self.saturated:
            updated |= MS
        elif self.overflow:
            updated |= MV
        if self.value < 0:
            updated |= MN
        if self.value == 0:
            updated |= MZ
        return (old & ~enable) | (updated & enable)


def mac_result(value, *, code=0, acc=0, subtract=False, rnd=False, sat=False):
    """Keep both 56-bit overflow events, even if later arithmetic cancels one."""
    exact = scale(value, code)
    operand = signed(exact, 56)
    total = acc - operand if subtract else acc + operand
    if rnd:
        total = ((total + (1 << 23)) >> 24) << 24
    wrapped = signed(total, 56)
    result = clamp(wrapped, 48) if sat else wrapped
    return MacResult(result, operand != exact or wrapped != total, result != wrapped)


def post(value, code=0, rnd=False, sat=False):
    return mac_result(value, code=code, rnd=rnd, sat=sat).value


def product(a, b, mode):
    x, y = (signed(v) if s == "s" else v & MASK for v, s in zip((a, b), mode))
    return x * y


def multiply(a, b, mode="ss", code=0, acc=0, subtract=False):
    return mac_result(product(a, b, mode), code=code, acc=acc, subtract=subtract).value


def special(op, operand):
    """Return the GPR and ACR encodings from the mathematical quantization rules.

    The input is the signed accumulator or sign-extended register pair before
    guard-byte clipping. No lookup-table contents are imported.
    """
    x = operand if 0 <= operand < 1 << 48 else (1 << 48)-1
    lead = max(0, x.bit_length()-1)
    if op == "ledl":
        return lead, lead
    if op == "exp":
        # Unsigned Q6.12. Quantize two factors separately before truncating.
        exponent = (x >> 12) & 63
        coarse, fine = divmod(x & 4095, 64)
        a = round((2 ** (coarse / 64)) * (1 << 14))
        b = round((2 ** (fine / 4096)) * (1 << 20))
        mantissa = (a*b) >> 20
    else:
        # Leading one and nine following bits. Zero also selects address zero.
        address = ((x << 9) >> lead) & 511
        normalized = 1 + address / 512
        if op == "sqrt":
            exponent = lead // 2
            mantissa = round(math.sqrt(normalized) * (1 << 14))
            if lead % 2:
                mantissa = mantissa * round(math.sqrt(2) * (1 << 15)) >> 15
        elif op == "recip":
            exponent = 48 - lead
            mantissa = min(16383, round((1 << 14) / normalized))
        elif op == "log2":
            exponent = lead
            # The fractional precision changes at the nearest grid points
            # to log2(u) = 1/4 and 1/2 (addresses 97 and 212).
            lost = sum(address >= round((2**p - 1)*512) for p in (0.25, 0.5))
            mantissa = round(math.log2(normalized) * (1 << (14-lost))) << lost
        else:
            raise ValueError(op)
    packed = (exponent << 18) | mantissa
    corrected = ((exponent << 14) + mantissa if op == "log2"
                 else mantissa << min(exponent, 32))
    return packed, corrected


def alu(op, a, b, flags=0):
    """Inputs in assembly order. CMP computes second minus first."""
    x, y = signed(a), signed(b)
    carry = (flags >> 2) & 1
    overflow = 0
    if op in ARITH:
        if op == "cmp":
            x, y = y, x
        if op.startswith("add"):
            extra = carry if op == "addc" else 0
            value = x + y + extra
            carry = int((x & MASK) + (y & MASK) + extra > MASK)
        else:
            borrow = 1-carry if op == "subc" else 0
            value = x - y - borrow
            carry = int((x & MASK) >= (y & MASK) + borrow)
        overflow = int(signed(value) != value)
        if op in ("adds", "subs"):
            value, carry, overflow = clamp(value, 24), overflow, 0
    elif op in LOGIC:
        value = {"max": max(x, y), "min": min(x, y), "and": x & y,
                 "or": x | y, "xor": x ^ y}[op if op == "min" else op.removesuffix("n")]
        carry = 0
    elif op in SHIFTS:
        overflow = (flags >> 3) & 1
        n, bits = y & 31, x & MASK
        if op in ("asl", "lsl"):
            value = bits << n
            carry = (value >> 24) & 1
        elif op in ("asr", "lsr"):
            source = x if op == "asr" else bits
            value = source >> n
            carry = (source >> (n-1)) & 1 if n else 0
        else:
            width = 25 if op.startswith("rc") else 24
            if n >= width:
                raise ValueError("旋转量越界")
            if width == 25:
                bits |= carry << 24
            left = n if op.endswith("l") else width-n
            value = ((bits << left) | (bits >> (width-left))) % (1 << width)
            carry = value >> 24 if width == 25 else (value >> (0 if op == "rol" else 23)) & 1
    else:
        raise ValueError(op)
    value &= MASK
    if op not in ("max", "min") and not op.endswith("n"):
        flags = (flags & ~15) | overflow*8 | carry*4 | ((value >> 23)*2) | int(value == 0)
    return value, flags


def reverse_address(address, code):
    width = 4 + (code & 7)
    mask = (1 << width)-1
    mid = (address >> 1) & mask
    return (address & ~(mask << 1)) | (int(f"{mid:0{width}b}"[::-1], 2) << 1)


def butterfly(upper, lower, weight):
    """Unscaled, integer complex radix-2 butterfly."""
    a, b = upper
    c, d = lower
    e, f = weight
    real, imag = c*e-d*f, c*f+d*e
    return ((a+real, b+imag), (a-real, b-imag))


@dataclass(frozen=True)
class Transfer:
    index: int  # index into pcs, excluding flushed words
    op: str
    slots: int
    target: int
    stack: tuple | None  # (address, write, data)


@dataclass
class Reference:
    """Source-level subset. No implicit NOPs, stalls, or delayed writeback."""
    r: list = field(default_factory=lambda: [0]*32)
    acr: list = field(default_factory=lambda: [0]*4)
    sr: dict = field(default_factory=lambda: dict.fromkeys(
        "ar0 ar1 ar2 ar3 sp stp0 stp1 btm0 btm1 top0 top1 bitrev fl0".split(), 0))
    dm: tuple = field(default_factory=lambda: ({}, {}))
    pcs: list = field(default_factory=list)
    transfers: list = field(default_factory=list)

    def read(self, name):
        if name in self.sr:
            return self.sr[name]
        if name.startswith("r"):
            return self.r[int(name[1:])]
        return int(name.removeprefix("#"), 0)

    def long_operand(self, name):
        if re.fullmatch(r"acr[0-3]", name):
            return self.acr[int(name[3:])]
        if ":" in name:
            high, low = name.split(":")
            return (signed(self.read(high)) << 24) | (self.read(low) & MASK)
        reg, part = name.split(".")
        return signed(self.read(reg)) << {"h": 24, "l": 0}[part]

    def address(self, operand):
        match = re.fullmatch(r"dm([01])\((.+)\)", operand)
        if not match:
            raise ValueError(operand)
        bank, addr = match.groups()
        bank = int(bank)
        ptr = re.fullmatch(r"(--)?(ar[0-3]|sp)(\+\+%?|\+\+br|[+-]\d+|\+r\d+)?", addr)
        if not ptr:
            return bank, self.read(addr) & 65535
        pre, base, suffix = ptr.groups()
        a = self.sr[base]
        step = self.sr["stp"+base[-1]] if base in ("ar0", "ar1") else 1
        if pre:
            a = self.sr[base] = (a-step) & 65535
        elif suffix and suffix.startswith("++"):
            nxt = a + signed(step, 16)
            if suffix == "++%":
                lo, hi = self.sr["btm"+base[-1]], self.sr["top"+base[-1]]
                if hi < lo:
                    raise ValueError("无效环形区间")
                nxt = lo + (nxt-lo) % (hi-lo+1)
            self.sr[base] = nxt & 65535
            if suffix == "++br":
                a = reverse_address(a, self.sr["bitrev"])
        elif suffix:
            a += self.read(suffix.removeprefix("+"))
        return bank, a & 65535

    def transfer(self, reg, operand, store=False):
        b, a = self.address(operand)
        index = int(reg[1:])
        if store:
            if not 0x600 <= a < 0x800:
                self.dm[b][a] = self.r[index]
        else:
            self.r[index] = self.dm[b].get(a, 0)

    def run(self, source, limit=10000):
        labels, code = {}, []
        for line in source.lower().splitlines():
            line = re.split(r";|//", line)[0].strip()
            label = re.match(r"^(\w+):", line)
            if label:
                labels[label[1]] = len(code)
                line = line[label.end():].strip()
            if not line:
                continue
            mnemonic, *args = re.split(r"[\s,]+", line)
            if mnemonic == ".reg":
                self.r[int(args[0][1:])] = self.read(args[1]) & MASK
            elif mnemonic in (".dm0", ".dm1"):
                for address, value in enumerate(args[1:], self.read(args[0])):
                    self.dm[int(mnemonic[-1])][address] = self.read(value) & MASK
            else:
                code.append((mnemonic, args))

        pc, repeat, pending = 0, None, None
        while 0 <= pc < len(code) or pending is not None:
            if len(self.pcs) >= limit:
                raise RuntimeError("参考模型超出执行上限")
            self.pcs.append(pc)
            name, args = code[pc] if pc < len(code) else ("nop", [])
            op, *mods = name.split(".")
            pc += 1
            if pending is not None and op in ("jmp", "jump", "call", "ret", "reti", "rep"):
                raise ValueError("参考模型不支持在延迟槽内再次改变控制流")
            if op in ("jmp", "jump", "call", "ret", "reti"):
                if repeat:
                    raise ValueError("参考模型不支持在 REP 块内改变控制流")
                op = "jmp" if op == "jump" else op
                delays = [m for m in mods if re.fullmatch(r"d[0-3]", m)]
                predicates = [m for m in mods if m not in delays]
                if len(delays) > 1 or len(predicates) > 1 or (predicates and op != "jmp"):
                    raise ValueError(name)
                slots = int(delays[0][1]) if delays else 0
                resume = pc + slots
                stack = None
                # Resolve the target and predicate before executing the slots.
                if op in ("ret", "reti"):
                    sp = self.sr["sp"] = (self.sr["sp"]-1) & 65535
                    data = self.dm[1].get(sp, 0)
                    target = data & 65535
                    stack = (sp, False, data)
                else:
                    target = labels[args[0]] if args[0] in labels else self.read(args[0]) & 65535
                    if op == "call":
                        sp = self.sr["sp"]
                        self.dm[1][sp] = resume
                        self.sr["sp"] = (sp+1) & 65535
                        stack = (sp, True, resume)
                    elif predicates:
                        pred = predicates[0]
                        cond = {"cs": "uge", "cc": "ult", "mpl": "mge", "mmi": "mlt",
                                "uge_cs": "uge", "ult_cc": "ult", "mge_mpl": "mge",
                                "mlt_mmi": "mlt"}.get(pred, pred)
                        flags = conditions(self.sr["fl0"])
                        if cond not in flags:
                            raise ValueError(name)
                        if not flags[cond]:
                            target = resume
                self.transfers.append(Transfer(len(self.pcs)-1, op, slots, target, stack))
                pending = (resume, target)
                name, op, mods = "nop", "nop", []
            if mods and mods[-1] in conditions(0):
                predicate = mods.pop()
                if not conditions(self.sr["fl0"])[predicate]:
                    op, mods, args = "nop", [], []
                name = ".".join([op, *mods])
            if name == "nop":
                pass
            elif name == "rep":
                size, count = map(self.read, args)
                if repeat or count < max(1, 4-size):
                    raise ValueError("不支持嵌套或次数不足的 REP")
                repeat = (pc, pc+size, count)
            elif name in ARITH + LOGIC + SHIFTS:
                a, b = map(self.read, args[-2:])
                if not args[-1].startswith("r") and name not in SHIFTS:
                    b = signed(b, 16 if name == "cmp" else 12)
                if name.startswith("sub") and not args[-2].startswith("r"):
                    a = signed(a, 12)
                value, self.sr["fl0"] = alu(name, a, b, self.sr["fl0"])
                if name != "cmp":
                    self.r[int(args[0][1:])] = value
            elif name in ("andf", "orf", "xorf"):
                flags, mask = self.sr["fl0"], self.read(args[0]) & 15
                low = {"andf": flags & mask, "orf": flags | mask, "xorf": flags ^ mask}[name]
                self.sr["fl0"] = (flags & ~15) | (low & 15)
            elif name in ("setb", "clrb") and args[0] == "fl0":
                bit = 1 << self.read(args[1])
                if name == "setb":
                    self.sr["fl0"] |= bit
                else:
                    self.sr["fl0"] &= ~bit
            elif op in ("set", "move", "postop"):
                dest, src = args
                if any(m not in ("rnd", "sat") and not re.fullmatch(r"s\d+", m) for m in mods):
                    raise ValueError(name)
                if src.startswith("acr"):
                    code_id = next((int(m[1:]) for m in mods if re.fullmatch(r"s\d+", m)), 0)
                    result = mac_result(self.long_operand(src), code=code_id,
                                        rnd="rnd" in mods, sat="sat" in mods)
                    if op == "postop":
                        self.acr[int(dest[3:])] = result.value
                        self.sr["fl0"] = result.flags(self.sr["fl0"])
                    else:
                        self.r[int(dest[1:])] = (result.value >> 24) & MASK
                        self.sr["fl0"] = result.flags(self.sr["fl0"], MS)
                else:
                    value = self.read(src)
                    if op == "set":
                        value = signed(value, 16)
                    if dest in self.sr:
                        self.sr[dest] = value & 65535
                    else:
                        if src == "fl0":
                            value = signed(value, 16)
                        self.r[int(dest[1:])] = value & MASK
            elif name in ("ld", "dblld", "st", "dblst"):
                for j in range(0, len(args), 2):
                    if name.endswith("st"):
                        self.transfer(args[j+1], args[j], True)
                    else:
                        self.transfer(args[j], args[j+1])
            elif op in ("addl", "subl", "addlst", "sublst") and args[0].startswith("r"):
                left, right = map(self.long_operand, args[1:3])
                result = mac_result(right, acc=left, subtract=op.startswith("sub"),
                                    sat="sat" in mods, rnd="rnd" in mods)
                # The parallel store reads its operand before Rd is updated.
                if op.endswith("st"):
                    self.transfer(args[4], args[3], True)
                self.r[int(args[0][1:])] = result.value >> 24 & MASK
                self.sr["fl0"] = result.flags(self.sr["fl0"])
            elif op in ("addl", "subl", "cmpl", "absl", "negl", "movel", "clr"):
                if op != "cmpl" and not args[0].startswith("acr"):
                    raise ValueError(f"尚无参考语义 {name} 写通用寄存器")
                source = self.long_operand(args[-1]) if op != "clr" else 0
                acc = self.long_operand(args[-2]) if op in ("addl", "subl", "cmpl") else 0
                negate = op in ("subl", "cmpl", "negl") or (op == "absl" and source < 0)
                result = mac_result(source, acc=acc, subtract=negate, sat=op == "cmpl" or "sat" in mods)
                if op != "cmpl":
                    self.acr[int(args[0][3:])] = result.value
                self.sr["fl0"] = result.flags(self.sr["fl0"])
            elif op in ("mul", "mac", "mdm", "conv", "mulld", "macld", "muldblld"):
                dest = int(args[0][3:])
                if op == "conv":
                    a, b = [self.dm[q].get(k, 0) for q, k in map(self.address, args[1:])]
                else:
                    a, b = map(self.read, args[1:3])
                if op in ("mulld", "macld"):
                    self.transfer(args[3], args[4])
                elif op == "muldblld":
                    for bank, reg in enumerate(args[3:]):
                        suffix = "br" if f"br{bank}" in mods else ""
                        self.transfer(reg, f"dm{bank}(ar{bank}++{suffix})")
                mode = next((m for m in mods if m in ("ss", "su", "us", "uu")), "ss")
                code_id = next((int(m[1:]) for m in mods if re.fullmatch(r"s\d+", m)), 0)
                result = mac_result(product(a, b, mode), code=code_id,
                                    acc=0 if op.startswith("mul") else self.acr[dest],
                                    subtract=op == "mdm" or "sub" in mods)
                self.acr[dest] = result.value
                if op != "conv":
                    self.sr["fl0"] = result.flags(self.sr["fl0"], MV | MN | MZ)
            elif name in ("sqrt", "exp", "log2", "recip", "ledl"):
                dest, src = args
                packed, corrected = special(name, self.long_operand(src))
                if dest.startswith("acr"):
                    self.acr[int(dest[3:])] = corrected
                    self.sr["fl0"] = MacResult(corrected, False, False).flags(self.sr["fl0"])
                else:
                    self.r[int(dest[1:])] = packed
            elif name == "butterfly.s7" and args == ["4", "4"] and self.sr["ar1"] == 1:
                samples = [tuple(signed(bank.get(i, 0)) for bank in self.dm) for i in range(2)]
                outputs = butterfly(*samples, (signed(self.r[27]), signed(self.r[26])))
                for i, pair in enumerate(outputs):
                    for bank, sample in zip(self.dm, pair):
                        bank[i] = sample & MASK
                self.sr["ar1"] += 2*self.sr["stp1"]
            else:
                raise ValueError(f"尚无参考语义 {name}")
            if pending is not None and pc == pending[0]:
                pc, pending = pending[1], None
            if repeat and pc == repeat[1]:
                begin, end, n = repeat
                if n > 1:
                    pc, repeat = begin, (begin, end, n-1)
                else:
                    repeat = None
        return self
