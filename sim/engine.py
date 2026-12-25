"""Interactive Icarus backend. The RTL owns all architectural writes."""
from dataclasses import dataclass, field
from collections import deque
from itertools import accumulate, pairwise
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading

from .assembler import ROOT, VCS, CORE, SR_NAMES, PIPELINE_WINDOW, pipeline_hazard

NAMES = [f"R{i}" for i in range(32)] + [f"ACR{i}" for i in range(4)] + [s.upper() for s in SR_NAMES]
TOOLS = ROOT / ".tools"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def executable(name):
    path = TOOLS / "ucrt64/bin" / (name + ".exe")
    if os.name == "nt" and path.is_file():
        return str(path)
    if shutil.which(name):
        return shutil.which(name)
    raise RuntimeError("缺少 Icarus Verilog，请安装 iverilog 和 vvp 或运行 python setup_iverilog.py")


def environment():
    env = os.environ.copy()
    if os.name == "nt":
        env["PATH"] += os.pathsep + r"D:\msys64\ucrt64\bin"
    return env


MODELS = ("S55NLLG1PH_X64Y2D32.v", "S55NLLG1PH_X64Y4D24.v")
CELL_LIB = "../libcell/scc55nll_hd_hvt.v"
PORTS = ("PM", "DM0_Q", "DM1_Q", "DM0_D", "DM1_D", "MEM_EN")
MODES = {"macro": "55 nm 存储器宏", "fast": "简化 RAM", "compare": "逐拍对比"}
REG_DIGITS = [6]*32 + [14]*4 + [4]*32
REG_SLICES = [slice(a, b) for a, b in pairwise(accumulate(REG_DIGITS, initial=0))]
REG_HEX_LEN = sum(REG_DIGITS)


def display_hex(bits, name=None, unknown=None):
    """Keep exact four-state data alongside the debugger's hex rendering."""
    if "X" not in bits and "Z" not in bits:
        return f"{int(bits, 2):0{len(bits)//4}X}"
    if unknown is not None:
        unknown[name] = bits
    digits = []
    for i in range(0, len(bits), 4):
        nibble = bits[i:i+4]
        if "X" in nibble or "Z" in nibble:
            digits.append("Z" if nibble == "ZZZZ" else "X")
        else:
            digits.append(f"{int(nibble, 2):X}")
    return "".join(digits)


def unpack_registers(raw, unknown):
    data = raw[1:]
    if raw.startswith("H") and len(data) == REG_HEX_LEN and re.fullmatch("[0-9A-F]+", data):
        return tuple(data[s] for s in REG_SLICES)
    if raw.startswith("B") and len(data) == REG_HEX_LEN*4 and re.fullmatch("[01XZ]+", data):
        return tuple(display_hex(data[s.start*4:s.stop*4], name, unknown)
                     for name, s in zip(NAMES, REG_SLICES))
    raise RuntimeError("仿真核寄存器帧格式异常")


def rtl_sources(*, peripherals=False):
    files = (VCS / "hearing_soc_v.f").read_text("gbk", errors="replace").splitlines()
    groups = "core|jtag|periph" if peripherals else "core|jtag"
    pattern = re.compile(rf"^\.\./rtl/digital/(asip/({groups})|asic/lut_math)/")
    return [s.strip() for s in files if pattern.match(s.strip())]


def prepare_icarus(directory, src):
    # In Verilog concatenations Icarus requires explicitly sized constants.
    # Preserve the low 16 bits of the return PC without editing the user's RTL.
    core = (CORE / "dsp_core.v").read_bytes()
    core = re.sub(rb"pm_addr([+-])1}", rb"pm_addr\g<1>16'd1}", core)
    (directory / "dsp_core.v").write_bytes(core)
    tmp = Path(os.path.relpath(directory, VCS)).as_posix()
    src[src.index("../rtl/digital/asip/core/dsp_core.v")] = tmp + "/dsp_core.v"
    return tmp


def compile_core(directory, memory):
    if not (VCS / CELL_LIB).is_file():
        raise RuntimeError("缺少 rtl_code/libcell/scc55nll_hd_hvt.v，无法例化 HVT_CLKLANQHDV2")
    src = rtl_sources()
    tmp = prepare_icarus(directory, src)
    options = []
    if memory == "macro":
        for name in MODELS:
            model = "../mem/" + name
            if not (VCS / model).is_file():
                raise RuntimeError(f"缺少 rtl_code/mem/{name}，请补齐模型或选择 fast 模式")
            src.append(model)
    elif memory == "fast":
        options.append("-DASIP_FAST")
    else:
        raise ValueError(f"未知存储器模式 {memory}")
    cmd = [executable("iverilog"), "-g2005", "-gno-specify", "-I../../sim", *options,
           "-s", "bridge", "-o", tmp + "/core.vvp",
           CELL_LIB, "../../sim/bridge.v", *src]
    result = subprocess.run(cmd, cwd=VCS, env=environment(), creationflags=HIDDEN,
                            capture_output=True, timeout=30)
    if result.returncode:
        code = result.returncode & 0xffffffff
        raise RuntimeError(f"RTL 编译失败 (iverilog 0x{code:08X})\n"
                           + (result.stderr + result.stdout).decode(errors="replace")[:2000])


@dataclass(frozen=True)
class Frame:
    cycle: int
    fetch: int
    pc: int
    bubble: bool
    sleep: bool
    word: str
    values: tuple
    accesses: tuple
    changes: dict
    ports: tuple
    unknown: dict = field(default_factory=dict)

    @property
    def pm_address(self):
        return self.pc & 0x7ff


def compare_frames(macro, fast):
    """Compare the same sampling point on both cores and identify the first difference."""
    if macro == fast:
        return
    checks = [(key, getattr(macro, key), getattr(fast, key))
              for key in ("cycle", "fetch", "pc", "bubble", "sleep", "word", "accesses")]
    checks.extend(zip(PORTS, macro.ports, fast.ports))
    checks.extend(zip(NAMES, macro.values, fast.values))
    for name in sorted(macro.unknown.keys() | fast.unknown.keys()):
        checks.append((name + " bits", macro.unknown.get(name), fast.unknown.get(name)))
    checks.append(("changes", macro.changes, fast.changes))
    for name, a, b in checks:
        if a != b:
            raise RuntimeError(f"逐拍对比失败 · CLK {macro.cycle} · PC {macro.pc:04X} · "
                               f"{name} · macro={a} · fast={b}")
    raise RuntimeError(f"逐拍对比失败 · CLK {macro.cycle} · 数据长度不一致")


class Simulation:
    def __init__(self, program, memory="macro", x_dm=False):
        self.memory = memory
        self.x_dm = x_dm
        TOOLS.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-")
        self.work = Path(self.temp.name)
        self.proc = None
        self.reference = None
        try:
            compile_core(self.work, "macro" if memory == "compare" else memory)
            self.reset(program)
        except Exception:
            self.close()
            raise

    def reset(self, program):
        self.stop_process()
        self.program = program
        self.end = max(program.words)
        self.pipeline_risks = {}
        self._recent = deque(maxlen=PIPELINE_WINDOW)
        self.draining = 0
        self.reason = ""
        self.dm = tuple({a: f"{v:06X}" for a, v in bank.items()} for bank in program.dm)
        self.dm_unknown = ({}, {})
        with (self.work / "image.txt").open("w", encoding="ascii") as file:
            for kind, space in enumerate((program.words, *program.dm, program.initial)):
                for a, val in space.items():
                    file.write(f"{kind} {a:x} {val:x}\n")
        cmd = [executable("vvp"), "-n", "core.vvp"]
        if self.x_dm:
            cmd.append("+x_dm")
        self.proc = subprocess.Popen(cmd, cwd=self.work,
                                     env=environment(), creationflags=HIDDEN, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
        self.lines = queue.Queue()
        self.reader = threading.Thread(target=self._pump, args=(self.proc, self.lines), daemon=True)
        self.reader.start()
        self.frame = self._read(0)
        if self.memory == "compare":
            if self.reference is None:
                self.reference = Simulation(program, "fast", self.x_dm)
            else:
                self.reference.reset(program)
            compare_frames(self.frame, self.reference.frame)
        return self.frame

    def read_dm(self, bank, address):
        if 0x600 <= address < 0x800:
            return "000000"
        return self.dm[bank].get(address, "XXXXXX" if self.x_dm else "000000")

    def verify_dm(self):
        """Read back all 3072 implemented words without advancing the clock."""
        self.proc.stdin.write(b"-1\n")
        try:
            response = self.lines.get(timeout=5)
        except queue.Empty:
            raise RuntimeError("读取片内 DM 超时") from None
        if response != "DUMP":
            raise RuntimeError(f"读取片内 DM 失败 · {response}")
        words = (self.work / "banks.bin").read_text("ascii").upper().splitlines()
        if len(words) != 3072:
            raise RuntimeError(f"片内 DM 读回长度异常 · {len(words)}")
        for i, actual in enumerate(words):
            bank, address = divmod(i, 1536)
            value = self.read_dm(bank, address)
            if address in self.dm_unknown[bank]:
                expected = self.dm_unknown[bank][address]
                if display_hex(expected) != value:
                    raise RuntimeError(f"CLK {self.frame.cycle} · DM{bank}[{address:04X}] · "
                                       f"面板={value} · 四态记录={expected}")
            elif value == "XXXXXX":
                expected = "X"*24
            else:
                expected = f"{int(value, 16):024b}"
            if actual != expected:
                raise RuntimeError(f"CLK {self.frame.cycle} · DM{bank}[{address:04X}] · "
                                   f"存储器={actual} · 面板={expected}")
        if self.reference is not None:
            self.reference.verify_dm()

    @staticmethod
    def _pump(proc, lines):
        # Read blocks instead of doing a system call per character on Windows.
        pending = b""
        try:
            while data := proc.stdout.read(65536):
                chunks = (pending + data).split(b"\n")
                pending = chunks.pop()
                for line in chunks:
                    lines.put(line.decode(errors="replace").strip())
        finally:
            lines.put(None)

    def _read(self, cycle):
        accesses, messages, ports, unknown = [], [], (), {}
        while True:
            try:
                line = self.lines.get(timeout=5)
            except queue.Empty:
                self.stop_process()
                raise RuntimeError("仿真核 5 秒未返回，已暂停。请检查程序和 RTL。") from None
            if line is None:
                raise RuntimeError("仿真核异常停止 " + "\n".join(messages[-5:]))
            parts = line.upper().split()
            if parts[:1] == ["M"]:
                _, bank, write, address, bits = parts
                if (not re.fullmatch("[0-9A-F]{4}", address) or write not in ("0", "1")
                        or not re.fullmatch("[01XZ]{24}", bits) or bank not in ("0", "1")):
                    raise RuntimeError(f"DM 总线含未知值 · {line}")
                b, addr = int(bank), int(address, 16)
                key = f"DM{b}_DATA"
                value = display_hex(bits, key, unknown)
                if write == "1" and not 0x600 <= addr < 0x800:
                    self.dm[b][addr] = value
                    if key in unknown:
                        self.dm_unknown[b][addr] = bits
                    else:
                        self.dm_unknown[b].pop(addr, None)
                accesses.append((b, addr, write == "1", value))
            elif parts[:1] == ["P"]:
                if len(parts) != 7 or not all(re.fullmatch("[01XZ]{24}", b) for b in parts[2:6]):
                    raise RuntimeError(f"仿真核端口帧格式异常 · {line}")
                data = [display_hex(b, name, unknown) for name, b in zip(PORTS[1:5], parts[2:6])]
                ports = (parts[1], *data, parts[6])
            elif parts[:1] == ["S"]:
                _, fetch, pc, bubble, sleep, word, raw = parts
                values = unpack_registers(raw, unknown)
                if (len(ports) != len(PORTS) or ports[-1] not in ("0", "1")
                        or not re.fullmatch("[0-9A-F]{8}", fetch + pc)
                        or not re.fullmatch("[0-9A-F]{16}", word + ports[0])
                        or bubble not in ("0", "1") or sleep not in ("0", "1")):
                    raise RuntimeError(f"仿真核控制信号异常 · {line[:80]}")
                changes = {} if cycle == 0 else {
                    name: val for name, val, old in zip(NAMES, values, self.frame.values)
                    if val != old or unknown.get(name) != self.frame.unknown.get(name)}
                return Frame(cycle, int(fetch, 16), int(pc, 16), bubble == "1", sleep == "1",
                             word, values, tuple(accesses), changes, ports, unknown)
            else:
                messages.append(line)

    def _observe_pipeline(self, frame):
        # Consume the actual decoded instruction on its execution edge.
        # A flush consumes time but cannot introduce a producer or consumer.
        if frame.bubble:
            return
        word = int(frame.word, 16)
        for clk, pc, prev in reversed(self._recent):
            distance = frame.cycle-clk
            if distance > PIPELINE_WINDOW:
                break
            risk = pipeline_hazard(prev, word, distance)
            if risk:
                code, message = risk
                key = (code, pc, frame.pc, distance)
                if key not in self.pipeline_risks:
                    self.pipeline_risks[key] = dict(code=code, producer=pc, consumer=frame.pc,
                        first_cycle=frame.cycle, distance=distance, count=0, message=message)
                self.pipeline_risks[key]["count"] += 1
        self._recent.append((frame.cycle, frame.pc, word))

    def step(self):
        if self.reason:
            return self.frame
        if self.proc is None:
            raise RuntimeError("需要重新加载程序")
        self._observe_pipeline(self.frame)
        self.proc.stdin.write(b"1\n")
        f = self.frame = self._read(self.frame.cycle + 1)
        if self.reference is not None:
            compare_frames(f, self.reference.step())
        self.draining = self.draining + 1 if f.pm_address > self.end else 0
        # The clock controller registers the SLEEP request twice before gating CK.
        if f.ports[-1] == "0":
            self.reason = "SLEEP 已关钟"
        elif self.draining >= 8:
            self.reason = ("已进入未实装 PM，硬件返回零指令字" if f.pm_address >= 1408
                           else "程序结束，流水线已排空")
        if self.reason and self.reference is not None:
            self.verify_dm()
        return f

    def run(self, limit=10000):
        for _ in range(limit):
            if self.reason:
                return
            yield self.step()

    def stop_process(self):
        if self.proc is not None:
            proc, self.proc = self.proc, None
            proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            self.reader.join(timeout=1)
            proc.stdout.close()

    def close(self):
        if self.reference is not None:
            self.reference.close()
            self.reference = None
        self.stop_process()
        self.temp.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

