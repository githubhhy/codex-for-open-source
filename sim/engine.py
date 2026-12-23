"""Interactive Icarus backend. The RTL owns all architectural writes."""
from dataclasses import dataclass
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading

from .assembler import ROOT, VCS, CORE, SR_NAMES

NAMES = [f"R{i}" for i in range(32)] + [f"ACR{i}" for i in range(4)] + [s.upper() for s in SR_NAMES]
TOOLS = ROOT / ".tools"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def executable(name):
    path = TOOLS / "ucrt64/bin" / (name + ".exe")
    if path.is_file():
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


def compile_core(directory, memory):
    if not (VCS / CELL_LIB).is_file():
        raise RuntimeError("缺少 rtl_code/libcell/scc55nll_hd_hvt.v，无法例化 HVT_CLKLANQHDV2")
    # In Verilog concatenations Icarus requires explicitly sized constants.
    # Preserve the low 16 bits of the return PC without editing the user's RTL.
    core = (CORE / "dsp_core.v").read_bytes()
    core = re.sub(rb"pm_addr([+-])1}", rb"pm_addr\g<1>16'd1}", core)
    (directory / "dsp_core.v").write_bytes(core)
    files = (VCS / "hearing_soc_v.f").read_text("gbk", errors="replace").splitlines()
    src = [s.strip() for s in files if re.match(r"^\.\./rtl/digital/(asip/(core|jtag)|asic/lut_math)/", s)]
    tmp = Path(os.path.relpath(directory, VCS)).as_posix()
    src[src.index("../rtl/digital/asip/core/dsp_core.v")] = tmp + "/dsp_core.v"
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
        raise RuntimeError("RTL 编译失败\n" + (result.stderr + result.stdout).decode(errors="replace")[:2000])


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
        self.draining = 0
        self.reason = ""
        self.dm = tuple({a: f"{v:06X}" for a, v in bank.items()} for bank in program.dm)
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
        words = (self.work / "banks.hex").read_text("ascii").upper().splitlines()
        if len(words) != 3072:
            raise RuntimeError(f"片内 DM 读回长度异常 · {len(words)}")
        for i, actual in enumerate(words):
            bank, address = divmod(i, 1536)
            expected = self.read_dm(bank, address)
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
        accesses, messages, ports = [], [], ()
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
                _, bank, write, address, value = parts
                if not re.fullmatch("[0-9A-F]{4}", address) or write not in ("0", "1"):
                    raise RuntimeError(f"DM 总线含未知值 · {line}")
                b, addr = int(bank), int(address, 16)
                if write == "1" and not 0x600 <= addr < 0x800:
                    self.dm[b][addr] = value
                accesses.append((b, addr, write == "1", value))
            elif parts[:1] == ["P"]:
                ports = tuple(parts[1:])
            elif parts[:1] == ["S"]:
                _, fetch, pc, bubble, sleep, word, *values = parts
                if (len(ports) != len(PORTS) or ports[-1] not in ("0", "1")
                        or len(values) != len(NAMES) or not re.fullmatch("[0-9A-F]{8}", fetch + pc)
                        or bubble not in ("0", "1") or sleep not in ("0", "1")):
                    raise RuntimeError(f"仿真核控制信号异常 · {line[:80]}")
                changes = {} if cycle == 0 else {
                    name: val for name, val, old in zip(NAMES, values, self.frame.values) if val != old}
                return Frame(cycle, int(fetch, 16), int(pc, 16), bubble == "1", sleep == "1",
                             word, tuple(values), tuple(accesses), changes, ports)
            else:
                messages.append(line)

    def step(self):
        if self.reason:
            return self.frame
        if self.proc is None:
            raise RuntimeError("需要重新加载程序")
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

