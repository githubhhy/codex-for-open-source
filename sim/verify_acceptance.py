"""Batch acceptance of local assembly programs against independent JSON cases."""
import argparse
from contextlib import ExitStack, closing
from hashlib import sha256
from itertools import chain
import json
from pathlib import Path
import platform
import subprocess
import sys

from .acceptance import Audit, Mismatch, parse_case
from .assembler import ROOT, VCS, assemble
from .debugger import DebugSession
from .engine import CELL_LIB, HIDDEN, MODELS, Simulation, environment, executable, rtl_sources

EXAMPLES = ROOT / "examples/acceptance"
REPORT_TYPE = "asip-acceptance-v1"


def fingerprint(files):
    digests = sorted(sha256(path.read_bytes()).digest() for path in files)
    return sha256(b"".join(digests)).hexdigest()


def metadata():
    """Use the handover's digest convention. Never embed RTL or program text."""
    modules = [VCS / name for name in rtl_sources(peripherals=True)]
    modules += [VCS / CELL_LIB] + [VCS / "../mem" / name for name in MODELS]
    modules += [p for p in (VCS / "system_defines").iterdir() if p.is_file()]
    sources = ("assembler.py", "engine.py", "bridge.v", "memory.vh", "debugger.py",
               "golden.py", "acceptance.py", "verify_acceptance.py")
    result = dict(python=platform.python_version(), memory="compare", debugger="macro",
                  simulator_sha256=fingerprint(ROOT / "sim" / name for name in sources),
                  filelist_sha256=sha256((VCS / "hearing_soc_v.f").read_bytes()).hexdigest())
    if all(p.is_file() for p in modules):
        result.update(rtl_files=len(modules), rtl_sha256=fingerprint(modules))
    for tool in ("iverilog", "vvp"):
        output = subprocess.run([executable(tool), "-V"], env=environment(), creationflags=HIDDEN,
                                capture_output=True, timeout=15)
        lines = (output.stdout + output.stderr).decode(errors="replace").splitlines()
        result[tool] = lines[0] if lines else f"exit {output.returncode}"
    return result


class Sessions(ExitStack):
    """Reuse compiled models within a batch. Each reset starts fresh RTL processes."""
    def __init__(self):
        super().__init__()
        self.pairs = {}

    def load(self, program, x_dm):
        if x_dm not in self.pairs:
            sim = self.enter_context(Simulation(program, "compare", x_dm, startup=True))
            debug = self.enter_context(closing(DebugSession(program, "macro", x_dm, startup=True)))
            self.pairs[x_dm] = sim, debug
        else:
            sim, debug = self.pairs[x_dm]
            sim.reset(program, startup=True)
            debug.reset(program, startup=True)
        return sim, debug


def dsp_cases():
    """Build deterministic inputs and independent output streams entirely in memory."""
    from .verify_dsp import cases
    for name, (lines, expected) in cases():
        case = dict(program=f"dsp_{name}.asm", reference=f"sim.verify_dsp.cases · {name} · seed 5501",
                    format="24 位带符号输出字", x_dm=True, limit=2000,
                    writes={"DM0": [], "DM1": list(enumerate(expected))},
                    final={f"DM1[{addr}]": v for addr, v in enumerate(expected)})
        yield Path(f"dsp_{name}.json"), json.dumps(case).encode(), "\n".join(lines).encode()


def verify_case(path, sessions, raw=None, source=None):
    report = dict(case=path.name, status="未开始", outcome="ERROR")
    try:
        if raw is None:
            raw = path.read_bytes()
        else:
            report["generator"] = "sim.verify_dsp.cases"
        report["case_sha256"] = sha256(raw).hexdigest()
        case = parse_case(raw.decode("utf-8-sig"))
        if source is None:
            source = (path.parent / case["program"]).read_bytes()
        report.update(program=Path(case["program"]).name, source_sha256=sha256(source).hexdigest(),
                      reference=case["reference"], format=case.get("format", "整数"),
                      x_dm=case["x_dm"], limit=case["limit"], stop=case["stop"],
                      expected_cycles=case.get("cycles"))
        program = assemble(source.decode("utf-8-sig"))
        report.update(padding=program.padding, warnings=program.warnings, assembly="source")
        if program.padding or program.words.keys() != program.lines.keys():
            raise RuntimeError("验收要求源码与指令逐一对应，检测到额外指令")
        audit = Audit(case, program, report)
        sim, debug = sessions.load(program, case["x_dm"])
        try:
            audit.run(sim, debug)
        finally:
            report["pipeline_risks"] = list(sim.pipeline_risks.values())
        report["outcome"] = "PASS"
    except Mismatch as exc:
        report.update(outcome="FAIL", error=str(exc))
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        report["error"] = str(exc)
    return report


def save_report(path, report):
    # Allow a repeat run to replace its own report, never an assembly file or case.
    if path.exists():
        try:
            previous = json.loads(path.read_text("utf-8-sig"))
        except ValueError:
            previous = None
        if not isinstance(previous, dict) or previous.get("type") != REPORT_TYPE:
            raise ValueError(f"已有文件不是验收报告，已保留 {path}")
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description="核对独立预期、RTL 连续运行与单步预览")
    parser.add_argument("cases", nargs="*", type=Path, help="JSON 用例路径，省略则运行内置示例")
    parser.add_argument("--dsp", action="store_true", help="追加七组定点 DSP 算法的输出序列和最终值检查")
    parser.add_argument("--report", type=Path, help="保存包含检查值和首个差异位置的 JSON 报告")
    args = parser.parse_args(argv)
    paths = args.cases or sorted(EXAMPLES.glob("*.json"))
    if not paths:
        parser.error("没有找到验收用例")
    results = []
    inputs = ((path, None, None) for path in paths)
    with Sessions() as sessions:
        for path, raw, source in chain(inputs, dsp_cases() if args.dsp else ()):
            row = verify_case(path, sessions, raw, source)
            results.append(row)
            detail = row.get("error")
            if detail is None:
                detail = (f"{row['cycles']} 拍 · {row['previews']} 次源码预览 · "
                          f"{row['results']} 项预览结果 · {len(row['checks'])} 项数值核对")
            print(f"{row['outcome']}  {path.name} · {detail}", flush=True)
            for risk in row.get("pipeline_risks", []):
                print(f"      CLK {risk['first_cycle']}  {risk['code']}  "
                      f"PC {risk['producer']:04X} → {risk['consumer']:04X}  {risk['message']}")
            for item in row.get("failure", {}).get("context", []):
                label = f"第 {item['line']} 行" if item["line"] else "补拍"
                print(f"      PC {item['pc']:04X}  {item['word']}  {label}")
    passed = sum(r["outcome"] == "PASS" for r in results)
    print(f"通过 {passed}/{len(results)} 个用例")
    if args.report:
        try:
            report = dict(type=REPORT_TYPE, passed=passed, cases=results)
            try:
                report["environment"] = metadata()
                if args.dsp:
                    report["environment"]["generator_sha256"] = sha256(
                        (ROOT / "sim/verify_dsp.py").read_bytes()).hexdigest()
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                report["environment_error"] = str(exc)
                print(f"环境信息不完整 · {exc}", file=sys.stderr)
            save_report(args.report, report)
            print(f"报告已保存到 {args.report}")
        except (OSError, ValueError) as exc:
            print(f"报告保存失败 · {exc}", file=sys.stderr)
            return 2
    if any(r["outcome"] == "ERROR" for r in results):
        return 2
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
