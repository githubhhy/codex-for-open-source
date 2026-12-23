"""ASIP user interface and CLI."""
import argparse
import json
from pathlib import Path
import sys

from sim.assembler import assemble
from sim.engine import Simulation, NAMES, MODES


def run():
    parser = argparse.ArgumentParser(description="ASIP DSP 汇编与 RTL 仿真")
    parser.add_argument("file", nargs="?", type=Path, help="UTF-8 汇编文件，省略时打开图形界面")
    parser.add_argument("--gui", action="store_true", help="在图形界面打开")
    parser.add_argument("--hex", type=Path, help="导出逐字 PM HEX")
    parser.add_argument("--assemble-only", action="store_true", help="仅汇编")
    parser.add_argument("--trace", action="store_true", help="输出逐周期轨迹")
    parser.add_argument("--memory", choices=tuple(MODES), default="macro",
                        help="macro 使用原厂模型（默认），fast 简化 RAM，compare 同时运行并逐拍比较")
    parser.add_argument("--x-dm", action="store_true", help="未初始化的 DM 保留未知值 X")
    parser.add_argument("--limit", type=int, default=10000, help="周期上限")
    parser.add_argument("--json", type=Path, help="保存寄存器与 DM 快照")
    args = parser.parse_args()
    if args.gui or args.file is None:
        from sim.gui import launch
        launch(args.file, args.memory, args.x_dm)
        return 0
    if args.limit < 1:
        parser.error("--limit 必须大于零")
    for output in (args.hex, args.json):
        if output and output.resolve() == args.file.resolve():
            parser.error("输出文件不能覆盖源文件")
    program = assemble(args.file.read_text("utf-8-sig"))
    for warning in program.warnings:
        print(warning, file=sys.stderr)
    if args.hex:
        args.hex.write_text(program.hex(), encoding="ascii")
    if args.assemble_only:
        print(program.hex(), end="")
        return 0
    with Simulation(program, args.memory, args.x_dm) as sim:
        previous = sim.frame
        for frame in sim.run(args.limit):
            if args.trace:
                pc = "----" if previous.bubble else f"{previous.pc:04X}"
                print(f"{frame.cycle:6}  {pc}  {previous.word}  {frame.changes}  {frame.accesses}  "
                      f"Q={frame.ports[1:3]} D={frame.ports[3:5]} MEM_EN={frame.ports[5]}")
            previous = frame
        if args.memory == "compare" and not sim.reason:
            sim.verify_dm()
        regs = dict(zip(NAMES, sim.frame.values))
        state = {"cycles": sim.frame.cycle, "status": sim.reason or "达到周期上限",
                 "memory": args.memory, "uninitialized_dm": "X" if args.x_dm else "0",
                 "fetch": sim.frame.fetch, "decode": sim.frame.pc, "registers": regs,
                 "dm": [{f"{a:04X}": v for a, v in sorted(bank.items())} for bank in sim.dm]}
        if args.json:
            args.json.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf8")
        print(f"{state['status']} · {sim.frame.cycle} 周期 · {MODES[args.memory]}"
              + ("一致" if args.memory == "compare" else ""))
        for i in range(0, len(NAMES), 4):
            print("  ".join(f"{k}={regs[k]}" for k in NAMES[i:i+4]))
        for b, bank in enumerate(state["dm"]):
            print(f"DM{b}", bank)
        return 0 if sim.reason else 2


if __name__ == "__main__":
    try:
        sys.exit(run())
    except (OSError, RuntimeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)

