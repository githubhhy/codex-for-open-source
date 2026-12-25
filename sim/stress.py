"""Reproducible RTL event checks. Run with --full for the release-size sample."""
import argparse
import json
from pathlib import Path
import random
import tempfile

from .assembler import assemble
from .engine import TOOLS
from .golden import MASK, alu, signed
from .verify_top import run_command, write_image
from .verify_verilator import compile_verilator

TARGETS = {"single":100000, "chain":100000, "memory":50000, "control":10000, "pipeline":50000}
BATCH = {"single":680, "chain":430, "memory":450, "control":170, "pipeline":130}
OPS = "add sub adds subs addn subn min max and or xor andn orn xorn".split()


def generate(kind, count, rng):
    values = [rng.randrange(1 << 24) for _ in range(24)]
    lines = [f".reg r{i},{v}" for i,v in enumerate(values)]
    events = []
    cycles = 10
    for j in range(count):
        i,k,m = (rng.randrange(24) for _ in range(3))
        x,y,z = values[i],values[k],values[m]
        b = rng.randrange(2)
        addr = rng.randrange(1536)
        if kind in ("single", "chain"):
            op = rng.choice(OPS)
            value = alu(op,x,y)[0]
            lines.append(f"{op} r28,r{i},r{k}")
            if kind == "chain":
                op = rng.choice(OPS)
                lines.append(f"{op} r28,r28,r{m}")
                value = alu(op,value,z)[0]
        elif kind == "memory":
            lines += [f"st dm{b}({addr}),r{i}", f"ld r28,dm{b}({addr})"]
            events.extend([(b,1,addr,x),(b,0,addr,x)])
            value = x
            b = 1-b
        elif kind == "control":
            if j % 2:
                n = rng.randint(2,5)
                lines += [f"set r29,{n}", f"set r28,{j}", "rep 2,r29",
                          f"add r28,r28,r{i}", f"sub r28,r28,r{k}"]
                value = j + n*(x-y)
                cycles += (n-1)*2
            else:
                lines += [f"set r28,{j}", f"cmp r{i},r{k}", f"jmp.sgt end{j}",
                          f"set r28,{-j-1}", f"end{j}: nop"]
                value = j if signed(y) > signed(x) else -j-1
                cycles += 3
        elif kind == "pipeline":
            gap = rng.randrange(7)
            lines += [f"mul acr0,r{i},r{k}", "nop", "nop", "move.s7 r28,acr0"] + ["nop"]*gap
            product = (signed(x)*signed(y)) & MASK
            value = product
            cycles += int(not gap)
        else:
            raise ValueError(kind)
        lines.append(f"st dm{b}({addr}),r28")
        events.append((b,1,addr,value & MASK))
    return "\n".join(lines), events, cycles+len(lines)-len(values)


def check_events(work, cmd, source, expected, cycles, long_run=False):
    write_image(work, assemble(source))
    trace = work / "reference.trace"
    trace.unlink(missing_ok=True)
    run_command([*cmd, "+events_only", f"+cycles={cycles}"], work)
    with trace.open(encoding="ascii") as f:
        for i,want in enumerate(expected):
            row = f.readline().split()
            if len(row) != 5:
                raise RuntimeError(f"事件 {i} 缺失，收到 {row}")
            clk,bank,we,addr,data = row
            got = (int(bank), int(we), int(addr,16), int(data,16))
            if got != want or (long_run and int(clk) != 3+i*6):
                raise RuntimeError(f"CLK {clk} 事件 {i} · 期望 {want} 实际 {got}")
        end = f.readline().strip()
        if end != f"END {cycles}" or f.read().strip():
            raise RuntimeError(f"多余事件或未结束 {end}")


def run(full=False, seed=5501, report=None):
    TOOLS.mkdir(exist_ok=True)
    result = {"seed":seed, "full":full, "backend":"Verilator dsp_top (adapted)", "groups":{}}
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-stress-") as tmp:
        work = Path(tmp)
        cmd = compile_verilator(work)
        for index, (kind, target) in enumerate(TARGETS.items()):
            size = target if full else min(100, target)
            total = 0
            for start in range(0, size, BATCH[kind]):
                local_seed = seed + index*1000000 + start
                n = min(BATCH[kind], size-start)
                source, events, cycles = generate(kind, n, random.Random(local_seed))
                try:
                    check_events(work, cmd, source, events, cycles)
                except Exception as exc:
                    dest = Path(tempfile.mkdtemp(dir=TOOLS, prefix="asip-failure-"))
                    (dest/"case.asm").write_text(source,"ascii")
                    (dest/"expected.json").write_text(json.dumps(events),"ascii")
                    if (work/"reference.trace").exists():
                        (dest/"actual.trace").write_bytes((work/"reference.trace").read_bytes())
                    (dest/"error.txt").write_text(f"{kind} seed={local_seed} cycles={cycles} {exc}","utf8")
                    raise RuntimeError(f"{kind} seed={local_seed} · {dest} · {exc}") from exc
                total += len(events)
            result["groups"][kind] = {"cases":size, "events":total}
            print(kind, size, total, flush=True)
        cycles = 1000002 if full else 600
        check_events(work, cmd, "loop: add r0,r0,1\nst dm0(1),r0\njmp loop",
                     ((0,1,1,i+1) for i in range(cycles//6)), cycles, True)
        result["continuous"] = {"cycles":cycles, "writes":cycles//6}
        print("continuous", cycles)
    if report:
        report.write_text(json.dumps(result, indent=2)+"\n", "ascii")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--seed", type=int, default=5501)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    run(args.full, args.seed, args.report)
