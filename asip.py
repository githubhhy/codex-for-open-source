"""ASIP user interface and CLI."""
import argparse
import json
from pathlib import Path
import sys

from sim.assembler import assemble, assemble_scheduled
from sim.engine import Simulation, NAMES, MODES


def schedule_summary(program):
    return {"added_nops": sum(program.padding.values()), "before_line": program.padding}


def response_summary(event):
    sources = " → ".join(f"{s['clk']} 拍 {s['vector']:04X}" for s in event["sources"])
    ack = f"ACK {event['ack']}…{event['ack_last']} · 请求向量 {sources or '未采到有效请求'}"
    if event["push"] is None:
        return f"{ack} · 无法确认压栈归属"
    pop = f"{event['pop']} 拍退栈" if event["pop"] is not None else "未配对返回"
    return (f"{ack} · 取指 {event['fetch']:04X} · 第 {event['depth']} 层 · "
            f"{event['push']} 拍压栈 DM1[{event['address']:04X}]={event['resume']:04X} · {pop}")


def run_interrupts(program, args):
    from sim.interrupts import Pulse, simulate
    original, other = simulate(program, [Pulse.parse(p) for p in args.irq], args.limit,
                               replay=args.irq_replay, guard=args.irq_guard, queue=args.irq_queue)
    selected = "queued" if args.irq_queue else "guarded" if args.irq_guard else "original"
    output = {"mode": "dsp_top", "selected": selected, "replay": None, "guarded": None,
              "schedule": schedule_summary(program)}
    comparison = ("guarded", "模拟器保护（相同引脚）") if args.irq_guard else ("replay", "调整输入对照")
    if args.irq_queue:
        comparison = ("queued", "测试台边沿排队（改变 RTL 引脚时刻）")
    for key, label, run in (("original", "原始输入", original), (*comparison, other)):
        if not run:
            continue
        output[key] = run.summary()
        print(label, *run.pulses, flush=True)
        if args.trace:
            for f in run.frames:
                print(f"CLK {f.clk:6} PC={f.pc:04X} IR={f.ir:08X} EDGE={f.edge} "
                      f"PINS={f.pins:02X} FLAGS={f.flags:02X} FLAG_CLR={f.flag_clear:02X} "
                      f"REQ={f.req} ACK={f.ack} CLR={f.clear} FLOW={f.flow} BF={f.butterfly} "
                      f"VEC={f.vector:04X} SP={f.sp:04X} DM1={f.dm}/{f.addr:04X}/{f.data:06X}"
                      + (f" GUARD={f.guard}" if key in ("guarded", "queued") else "")
                      + (f" DRIVEN={f.driven:02X}" if key == "queued" else ""))
            output[key]["trace"] = [f._asdict() for f in run.frames]
        for issue in run.issues:
            print(f"{label} · CLK {issue.clk} · 向量 {issue.vector:04X} · {issue.code} · "
                  f"{issue.message}", file=sys.stderr)
        activity = output[key]["activity"]
        if key in ("guarded", "queued"):
            for hold in activity["holds"]:
                reason = "+".join(hold["reasons"]) or "等待递送"
                end = f"第 {hold['offer']} 拍递送" if hold["offer"] is not None else "窗口结束时仍在等待"
                print(f"{reason} · 第 {hold['start']} 拍暂存，等待 {hold['clocks']} 个内核拍，{end}")
            if activity["retained"]:
                print("应答开始时保持已撤销请求的拍号", activity["retained"])
        for name, pin in activity["pins"].items():
            print(f"{name} · 有效段 {len(pin['starts'])} · 应答段 {pin['acks']} · "
                  f"压栈 {pin['pushes']} · 向量取指 {pin['vector_fetches']} · 配对返回 {pin['returns']}")
        if len(activity["pins"]) > 1:
            for event in activity["responses"]:
                print(response_summary(event))
        timing = activity["edge_timing"]
        for event in activity["queue"] or timing or []:
            merged = f" · 合并边沿 {event['merged']}" if event["merged"] else ""
            line = f"{event['pin']} · 第 {event['start']} 拍触发"
            if key == "queued":
                line += f"，第 {event['drive']} 拍送到 RTL" if event["drive"] else "，仍在排队"
            if event["latency"] is not None:
                line += f"，第 {event['vector_clk']} 拍向量取指，延迟 {event['latency']} 个外部时钟拍"
            print(line + merged)
        if args.irq_deadline is not None and (not args.irq_queue or key == "queued"):
            passed = None if timing is None else all(
                not e["merged"] and e["latency"] <= args.irq_deadline for e in timing)
            output[key]["deadline"] = dict(clocks=args.irq_deadline, passed=passed)
            status = {None: "无法判定，请检查边沿模式、标志清除和观察窗口", True: "通过",
                      False: "存在超时或合并边沿"}[passed]
            print(f"{label} · 逐边沿向量取指时限 {args.irq_deadline} 拍 · {status}")
        for note in activity["notes"]:
            print(f"{label} · {note['code']} · {note['message']}", file=sys.stderr)
        print(f"外部时钟 {args.limit} 拍 · 内核 {output[key]['core_edges']} 拍 · "
              f"检测到 {len(run.issues)} 项中断风险")
        print("  ".join(f"{k}={v}" for k, v in output[key]["registers"].items()))
    if args.irq_replay and original.issues and not other:
        print("没有可用的单次对照激励，保留原始结果。", file=sys.stderr)
    if args.json:
        args.json.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf8")
    if output[selected]["issues"]:
        return 1
    if args.irq_deadline is not None:
        return {True: 0, False: 1, None: 2}[output[selected]["deadline"]["passed"]]
    if (args.irq_guard or args.irq_queue) and output[selected]["activity"]["window_open"]:
        return 2
    return 0


def run():
    parser = argparse.ArgumentParser(description="ASIP DSP 汇编与 RTL 仿真，默认按源码原样执行",
                                     allow_abbrev=False)
    parser.add_argument("file", nargs="?", type=Path, help="UTF-8 汇编文件，省略时打开图形界面")
    parser.add_argument("--gui", action="store_true", help="在图形界面打开")
    parser.add_argument("--hex", type=Path, help="导出逐字 PM HEX")
    parser.add_argument("--assemble-only", action="store_true", help="仅汇编")
    parser.add_argument("--schedule", action="store_true",
                        help="仅供命令行对照实验，允许插入 NOP 并重算地址，默认关闭")
    parser.add_argument("--trace", action="store_true", help="输出逐周期轨迹")
    parser.add_argument("--memory", choices=tuple(MODES), default="macro",
                        help="macro 使用原厂模型（默认），fast 简化 RAM，compare 同时运行并逐拍比较")
    parser.add_argument("--x-dm", action="store_true", help="未初始化的 DM 保留未知值 X")
    parser.add_argument("--limit", type=int, default=10000, help="周期上限")
    parser.add_argument("--json", type=Path, help="保存寄存器与 DM 快照")
    parser.add_argument("--irq", action="append", metavar="INT0@22x3",
                        help="在原版顶层注入外部中断，可重复指定。拍数由 --limit 决定")
    parser.add_argument("--irq-deadline", type=int, metavar="N",
                        help="检查单引脚或排队模式下每个有效边沿是否在 N 个外部时钟拍内独立取到向量")
    irq_options = parser.add_mutually_exclusive_group()
    irq_options.add_argument("--irq-replay", action="store_true", help="检测到单个风险时另用调整后的输入试跑")
    irq_options.add_argument("--irq-guard", action="store_true", help="另跑单引脚保护仿真，保持应答握手并保护返回过程，按保护结果退出")
    irq_options.add_argument("--irq-queue", action="store_true",
                             help="另跑测试台边沿队列，按固定优先级调整送到 RTL 的时刻，支持多引脚")
    args = parser.parse_args()
    if args.schedule and (args.gui or not args.file):
        parser.error("--schedule 仅用于指定文件的命令行对照，图形调试始终按源码执行")
    if args.irq_deadline is not None:
        from sim.interrupts import Pulse
        if args.irq_deadline < 1 or (not args.irq_queue and len({Pulse.parse(p).pin for p in args.irq or []}) != 1):
            parser.error("--irq-deadline 需要正整数和单一引脚激励或 --irq-queue")
    if args.irq_queue and not args.irq:
        parser.error("--irq-queue 需要 --irq")
    if args.irq_replay and not args.irq:
        parser.error("--irq-replay 需要 --irq")
    if args.irq_guard and not args.irq:
        parser.error("--irq-guard 需要 --irq")
    if args.irq and (args.gui or not args.file or args.assemble_only or args.memory != "macro" or args.x_dm):
        parser.error("--irq 需要命令行汇编文件和默认宏存储器，不支持 GUI、仅汇编或未初始化 DM")
    if args.gui or args.file is None:
        from sim.gui import launch
        launch(args.file, args.memory, args.x_dm)
        return 0
    if args.limit < 1:
        parser.error("--limit 必须大于零")
    for output in (args.hex, args.json):
        if output and output.resolve() == args.file.resolve():
            parser.error("输出文件不能覆盖源文件")
    source = args.file.read_text("utf-8-sig")
    program = assemble_scheduled(source) if args.schedule else assemble(source)
    if program.padding:
        print(f"调度对照 · 已插入 {sum(program.padding.values())} 条 NOP · 已重算标签地址", file=sys.stderr)
        for line, count in sorted(program.padding.items()):
            print(f"第 {line} 行前增加 {count} 条 NOP", file=sys.stderr)
    for warning in program.warnings:
        print(warning, file=sys.stderr)
    if args.hex:
        args.hex.write_text(program.hex(), encoding="ascii")
    if args.assemble_only:
        print(program.hex(), end="")
        return 0
    if args.irq:
        return run_interrupts(program, args)
    with Simulation(program, args.memory, args.x_dm) as sim:
        previous = sim.frame
        for frame in sim.run(args.limit):
            if args.trace:
                pc = "----" if previous.bubble else f"{previous.pc:04X}"
                line = None if previous.bubble else program.lines.get(previous.pm_address)
                print(f"{frame.cycle:6}  {pc}  {previous.word}  {frame.changes}  {frame.accesses}  "
                      f"行={line or '-'}  "
                      f"Q={frame.ports[1:3]} D={frame.ports[3:5]} MEM_EN={frame.ports[5]}")
            previous = frame
        if args.memory == "compare" and not sim.reason:
            sim.verify_dm()
        regs = dict(zip(NAMES, sim.frame.values))
        risks = list(sim.pipeline_risks.values())
        for risk in risks:
            print(f"执行路径 · CLK {risk['first_cycle']} · {risk['code']} · "
                  f"PC {risk['producer']:04X} → {risk['consumer']:04X} · "
                  f"相距 {risk['distance']} 拍，共 {risk['count']} 次 · {risk['message']}", file=sys.stderr)
        state = {"cycles": sim.frame.cycle, "status": sim.reason or "达到周期上限",
                 "pipeline_risks": risks,
                 "memory": args.memory, "uninitialized_dm": "X" if args.x_dm else "0",
                 "fetch": sim.frame.fetch, "decode": sim.frame.pc, "registers": regs,
                 "dm": [{f"{a:04X}": v for a, v in sorted(bank.items())} for bank in sim.dm]}
        state["schedule"] = schedule_summary(program)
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

