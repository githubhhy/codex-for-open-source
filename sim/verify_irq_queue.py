"""Compare original and queued edge delivery on the same external timeline."""
import argparse
from collections import Counter
from dataclasses import dataclass
from itertools import combinations, permutations
from pathlib import Path

from .interrupts import Pulse, VECTORS, activity, diagnose
from . import verify_irq_priority as priority


@dataclass(frozen=True)
class Case:
    name: str
    sleep: bool
    priority: int
    pulses: tuple


def trials():
    # All previously observed two-source hazards.
    yield from (c for c in priority.trials() if c.risk)
    for sleep in (False, True):
        mode = "sleep" if sleep else "run"
        ack = 28 if sleep else 26
        for group in combinations(range(6), 3):
            name = "".join(map(str, group))
            yield Case(f"simultaneous_{mode}_{name}", sleep, 0xa85,
                       tuple(Pulse(p, 22, 1) for p in group))
        for a, b, c in permutations(range(6), 3):
            # One high-priority source, two low. Exercise both ACK and RETI
            # boundaries and a second edge on a pin that is already pending.
            for label, start in (("ack", ack-2), ("reti", ack+8)):
                pulses = ((a, 22), (b, start), (c, start), (b, start+2))
                yield Case(f"{label}_{mode}_{a}{b}{c}", sleep, 5 | (0x1000 >> b),
                           tuple(Pulse(p, t, 1) for p, t in pulses))
        yield Case(f"six_{mode}", sleep, 0xa85,
                   tuple(Pulse(p, t, 1) for t in (22, 24) for p in range(6)))


def check_queue(case, image, raw, frames):
    def expect(label, got, wanted):
        if got != wanted:
            raise RuntimeError(f"{case.name} {label} 预期 {wanted} 实测 {got}")

    expect("外部输入", [f.pins for f in frames], [f.pins for f in raw])
    expect("程序结果", priority.effects(case, frames), "OK")
    expect("风险", diagnose(frames), [])
    stats = activity(frames)
    expect("窗口", stats["window_open"], False)
    events = stats["queue"]
    expect("有效边沿", len(events), len(case.pulses))
    expect("配对返回", sum(f.clear for f in frames), len(events))
    expect("应答拍数", sum(f.ack for f in frames), 2*len(events))
    expect("总递送次数", sum(bool(f.driven) for f in frames), len(events))

    waiting = list(case.pulses)
    events = sorted(events, key=lambda e: e["drive"])
    services = stats["responses"]
    expect("应答段", len(services), len(events))
    for event, service in zip(events, services):
        drive, ack, pop = event["drive"], service["ack"], service["pop"]
        def rank(p):
            return (not (case.priority & (0x1000 >> p.pin)), p.pin, p.start)
        ready = [p for p in waiting if p.start <= drive]
        if not ready:
            raise RuntimeError(f"{case.name} CLK {drive} 无可用边沿")
        winner = min(ready, key=rank)
        waiting.remove(winner)
        p = winner.pin
        vector = VECTORS[p]
        expect("仲裁", (event["pin"], event["start"], frames[drive].driven),
               (f"INT{p}", winner.start, 1 << p))
        expect("挂起", bool(frames[drive+2].flags & (0x20 >> p)), True)
        expect("应答", (frames[ack].req, frames[ack].src, service["vector"], service["ack_last"]),
               (1, vector >> 3, vector, ack+1))
        expect("入口", (service["push"], service["fetch"], event["latency"]),
               (ack+2, vector, ack+2-winner.start))
        expect("向量译码", (frames[ack+4].pc, frames[ack+4].bubble, frames[ack+4].ir),
               (vector, 0, image.words[vector]))
        depth = 1 + int(frames[ack].busy == 1)
        expect("优先级", frames[ack].busy, 1 if depth == 2 and not rank(winner)[0] else 0)
        expect("栈", (service["depth"], service["address"]), (depth, 254+depth))
        expect("服务标志", frames[ack+2].busy, frames[ack].busy | (1 if rank(winner)[0] else 2))
        resume = service["resume"]
        expect("返回", (frames[pop-2].pc, frames[pop-2].ir, service["clear"],
                        frames[pop+1].fetch, frames[pop+3].pc, frames[pop+3].bubble),
               (vector+6, image.words[vector+6], pop+1, resume, resume, 0))
    return events, services


def verify(cross=False, report=None, jobs=1):
    def evaluate(case, image, run):
        limit = 310 if len(case.pulses) == 12 else 150
        raw = run(case.pulses, limit)
        if isinstance(case, priority.Trial):
            priority.check(case, image, raw)
        frames = run(case.pulses, limit, queue=True)
        events, services = check_queue(case, image, raw, frames)
        return dict(
            case=case.name, priority=f"{case.priority:04X}", pulses=" ".join(map(str, case.pulses)),
            frames=len(raw)+len(frames), original=priority.effects(case, raw),
            risk=" ".join(i.code for i in diagnose(raw)),
            original_counts=" ".join(str(getattr(raw[-1], f"r{i}")) for i in range(6)),
            queued_counts=" ".join(str(getattr(frames[-1], f"r{i}")) for i in range(6)),
            delivery=" ".join(f"{e['pin']}@{e['drive']}" for e in events),
            latency=" ".join(str(e["latency"]) for e in events),
            nested=sum(r["depth"] == 2 for r in services),
            stack=" ".join(f"{r['push']}:{r['address']:04X}={r['resume']:04X}/{r['pop']}" for r in services),
            queued="OK", backend="Icarus+Verilator" if cross else "Icarus")

    return priority.run_trials(trials(), evaluate, cross, report, jobs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cross", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs 必须为正数")
    rows = verify(args.cross, args.report, args.jobs)
    print(rows[0]["backend"], len(rows), "cases", sum(r["frames"] for r in rows), "frames")
    print("original", dict(Counter(r["original"] for r in rows)))
    print("queued", dict(Counter(r["queued"] for r in rows)))
