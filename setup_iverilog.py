"""Optional restoration of this workstation's local Windows Icarus package."""
from pathlib import Path
import hashlib
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
NAME = "mingw-w64-ucrt-x86_64-iverilog-1~12.0-1-any.pkg.tar.zst"
SHA256 = "e48d22330f9d8510e1485e2b0ca95b74d3ecd4eac87f1e9d216faf1d59d7dd12"


def restore():
    if sys.platform != "win32":
        raise SystemExit("请在系统中安装 iverilog 和 vvp。")
    dest = ROOT / ".tools"
    dest.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as d:
        package = Path(d) / NAME
        subprocess.run(["curl.exe", "-fsSL", "--max-time", "90",
                        "https://repo.msys2.org/mingw/ucrt64/" + NAME, "-o", str(package)], check=True)
        if hashlib.sha256(package.read_bytes()).hexdigest() != SHA256:
            raise SystemExit("Icarus 包校验失败，未解压。")
        subprocess.run(["tar.exe", "-xf", str(package), "-C", str(dest), "ucrt64"], check=True)
    from sim.engine import environment, executable
    for tool in ("iverilog", "vvp"):
        subprocess.run([executable(tool), "-V"], env=environment(), check=True)


if __name__ == "__main__":
    restore()

