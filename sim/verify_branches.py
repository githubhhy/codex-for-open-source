"""Control-flow and resource checks on the original ASIP with real delay slots."""
import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from pathlib import Path
from random import Random
import tempfile

from .assembler import assemble, _encode_image
from .engine import NAMES, Simulation, TOOLS
from .golden import Reference
from .verify_pipeline import PAIRS
from .verify_top import compare_trace, compile_top, reference_trace
from .verify_verilator import compare_known, compile_verilator


@dataclass(frozen=True)
class Case:
    name: str
    source: str
    pair: str = ""
    gap: int = -1  # intervening clocks from producer to consumer
    checkpoint: int = 0  # for a bad return, stop before executing the wrong path


def source(lines, indirect=False, pop=False):
    # Compute the absolute target independently of the assembler's label table.
    if indirect or pop:
        pos = next(i for i, line in enumerate(lines) if line.startswith("target:"))
        target = sum(not text.startswith(".") for text in lines[:pos])
        lines = [f".reg r31,{target}" if indirect else f".dm1 37,{target}", *lines]
    return "\n".join(lines)


def controls(seed):
    rng = Random(seed)
    for d in range(4):
        for reg in (False, True):
            dst = "r31" if reg else "target"
            form = "reg" if reg else "imm"
            for taken in (False, True):
                # Change the tested flag in slot one and the target register
                # in slot two. Neither should redirect the pending jump.
                lines = [f"set fl0,{int(taken)}", "nop", "nop", "nop",
                         f"jmp.eq.d{d} {dst}", f"add r1,r0,{int(taken)}", "set r31,1",
                         "st dm0(5),r1", "addn r2,r2,13", "nop", "target: addn r3,r3,7"]
                yield Case(f"jump_{form}_{int(taken)}_d{d}", source(lines, reg))
            for ret in ("ret", "reti"):
                for r in range(4):
                    sp = rng.randrange(40, 1500)
                    lines = [f"set sp,{sp}", "nop", "nop", "nop", f"call.d{d} {dst}",
                             "addn r1,r1,1", "addn r2,r2,1", "addn r3,r3,1", "addn r4,r4,1",
                             "jmp finish", "nop", "nop", "nop", "target: addn r5,r5,1",
                             f"{ret}.d{r}", "addn r6,r6,1", "addn r7,r7,1", "addn r8,r8,1",
                             "addn r9,r9,1", "finish: addn r10,r10,1"]
                    yield Case(f"call_{form}_d{d}_{ret}_d{r}", source(lines, reg))
        yield Case(f"back_d{d}", source([".reg r1,4", "again: add r1,r1,-1", f"jmp.d{d}.ne again",
                                       "addn r2,r2,1", "addn r3,r3,1", "addn r4,r4,1",
                                       "addn r5,r5,1"]))
        yield Case(f"nested_d{d}", source(["set sp,255", "nop", "nop", f"call.d{d} outer",
            "addn r1,r1,1", "addn r2,r2,1", "addn r3,r3,1", "jmp finish", "nop", "nop", "nop",
            f"outer: call.d{3-d} inner", "addn r4,r4,1", "addn r5,r5,1", "addn r6,r6,1",
            f"ret.d{d}", "addn r7,r7,1", "addn r8,r8,1", "addn r9,r9,1", "nop",
            f"inner: ret.d{3-d}", "addn r10,r10,1", "addn r11,r11,1", "addn r12,r12,1",
            "nop", "finish: addn r13,r13,1"]))


def dependencies():
    for pair in ("MOVE-ST", "STP-CONV", "STP-DBLLD", "BUTTERFLY-LD", "ADD-ST", "LD-ADD"):
        left, right = PAIRS[pair][0].split("|")
        setup = left.splitlines()
        producer = setup.pop()
        if pair == "BUTTERFLY-LD":
            # Use unrelated data to expose incorrect accesses even when a
            # butterfly output happens to equal the requested memory word.
            setup.insert(0, ".dm0 9,99")
            right = right.replace("dm0(0)", "dm0(9)")
        for kind in ("jmp", "indirect", "call", "ret"):
            for d in range(4):
                if not d and kind in ("call", "ret") and pair == "BUTTERFLY-LD":
                    continue  # stack memory would itself collide with the butterfly
                branch = {"jmp": f"jmp.d{d} target", "indirect": f"jmp.d{d} r31",
                          "call": f"call.d{d} target", "ret": f"ret.d{d}"}[kind]
                block = [branch, *(["nop"]*(d-1)), producer] if d else [producer, branch]
                gap = (3-d if d else 4) + int(kind == "ret")
                for pad in (0, 5 if pair == "BUTTERFLY-LD" else 1):
                    target = "nop\n"*pad + right
                    lines = ["set sp,38", "nop", "nop", "nop", *setup, *block,
                             *(["nop"]*7), "target: "+target]
                    yield Case(f"{pair}_{kind}_d{d}_pad{pad}",
                               source(lines, kind == "indirect", kind == "ret"), pair, gap+pad)


def agu_cases():
    setup = PAIRS["BUTTERFLY-LD"][0].split("|")[0].splitlines()
    for op in ("call target", "ret", "reti", "st dm0(12),r14", "dblst dm0(ar2),r14,dm1(ar3),r14"):
        pair = "BUTTERFLY-" + op.split()[0].upper()
        for gap in range(6):
            body = ["set sp,73", "set ar2,11", "set ar3,15", ".reg r14,666", *setup, *(["nop"]*gap)]
            pc = sum(not line.startswith(".") for line in body)
            lines = [f".dm1 72,{pc+4}", *body, op, "nop", "nop", "nop", "target: nop", "nop"]
            yield Case(f"{pair}_gap{gap}", source(lines), pair, gap, pc+5)


def check_control(case, image, ref, frames):
    # Insert flushed cycles after the retained slots, including the extra
    # stack-read clock on return. A failed predicate has the same latency.
    flush = {}
    stack = []
    elapsed = 0
    for item in ref.transfers:
        t = item.index + elapsed
        if item.stack:
            addr, write, data = item.stack
            stack.append((t+2, addr, write, data))
        count = 3 + (item.op in ("ret", "reti")) - item.slots
        flush[item.index+item.slots] = count
        elapsed += count
    path = []
    for i, pc in enumerate(ref.pcs):
        path.append((pc, False, image.words[pc]))
        path.extend([(pc+1, True, 0x81000000)]*flush.get(i, 0))
    for t, (pc, bubble, word) in enumerate(path):
        f = frames[t]
        if (f.pc, f.bubble, f.word) != (pc, bubble, f"{word:08X}"):
            raise RuntimeError(f"{case.name} CLK {t} PC/BUBBLE/IR {f.pc}/{f.bubble}/{f.word} "
                               f"预期 {pc}/{bubble}/{word:08X}")
    if any(not f.bubble and f.pc in image.words for f in frames[len(path):]):
        raise RuntimeError(f"{case.name} 多执行了指令")
    if stack:
        slots = {addr for _, addr, _, _ in stack}
        actual = [(f.cycle, addr, write, int(data, 16)) for f in frames
                  for bank, addr, write, data in f.accesses if bank == 1 and (not case.pair or addr in slots)]
        if stack != actual:
            raise RuntimeError(f"{case.name} DM1 栈 {actual} 预期 {stack}")
    return elapsed


def check_data(case, ref, sim):
    # Always compare to sequential semantics first. Classify known divergences
    # separately and reject differences outside the affected registers/words.
    actual = dict(zip(NAMES, (int(v, 16) for v in sim.frame.values)))
    expected = {f"R{i}": v for i, v in enumerate(ref.r)}
    expected.update({name.upper(): val for name, val in ref.sr.items()})
    expected.update({f"ACR{i}": v % (1 << 56) for i, v in enumerate(ref.acr)})
    if case.checkpoint:
        expected["PC"] = ref.transfers[0].target if case.pair.endswith(("RET", "RETI")) else case.checkpoint
        actual["PC"] = sim.frame.pc
    for bank in range(2):
        for addr in set(ref.dm[bank]) | set(sim.dm[bank]):
            key = f"DM{bank}[{addr}]"
            expected[key] = ref.dm[bank].get(addr)
            val = sim.dm[bank].get(addr)
            actual[key] = int(val, 16) if val is not None else None
    diff = {k: (expected[k], actual[k]) for k in expected if expected[k] != actual[k]}
    allowed = {}
    if case.checkpoint and case.gap < 5:
        op = case.pair.split("-")[1]
        if op in ("CALL", "RET", "RETI"):
            allowed["SP"] = (ref.sr["sp"], 73)
        if op in ("RET", "RETI"):
            allowed["PC"] = (expected["PC"], (20, 20, 24, 16, 24)[case.gap])
        else:
            for key in {"CALL": ["DM1[73]"], "ST": ["DM0[12]"], "DBLST": ["DM0[11]", "DM1[15]"]}[op]:
                allowed[key] = (expected[key], None)
    elif case.gap == 0 and case.pair == "MOVE-ST":
        allowed = {"DM0[1]": (63, 0)}
    elif case.gap == 0 and case.pair in ("STP-CONV", "STP-DBLLD"):
        allowed = {"AR0": (1, 0), "AR1": (1, 0)}
    elif case.pair == "BUTTERFLY-LD" and case.gap < 5:
        allowed = {"R3": (99, (10, 10, 12, 8, 12)[case.gap])}
    # On writeback a concurrent immediate can offset the other bank's
    # destination. Require both the missed and displaced write.
    if case.pair in ("BUTTERFLY-LD", "BUTTERFLY-ST", "BUTTERFLY-CALL"):
        if case.gap in (2, 3):
            addr = case.gap - 2
            offset = {"BUTTERFLY-LD": 9, "BUTTERFLY-ST": 12,
                      "BUTTERFLY-CALL": case.checkpoint-1}[case.pair]
            result = ref.dm[1][addr]
            allowed[f"DM1[{addr}]"] = (result, (20, 4)[addr])
            allowed[f"DM1[{addr+offset}]"] = (None, result)
    risks = list(sim.pipeline_risks.values())
    if diff != allowed or len(risks) != int(bool(diff)) or (risks and risks[0]["distance"] != case.gap+1):
        raise RuntimeError(f"{case.name} 差异 {diff} 已知 {allowed} 提示 {risks}")
    return diff


def verify(cross=False, report=None, seed=20261226):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-branch-") as tmp, Simulation(assemble("nop"), "compare") as sim:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for case in (*controls(seed), *dependencies(), *agu_cases()):
            image = _encode_image(case.source)  # exact spacing for the hardware probe
            ref = Reference().run(case.source)
            sim.reset(image)
            frames = [sim.frame, *sim.run(case.checkpoint or 150)]
            if case.checkpoint:
                if sim.frame.cycle != case.checkpoint or sim.frame.bubble:
                    raise RuntimeError(f"{case.name} 未到达有效采样点")
                sim.verify_dm()
                flushed = sum(f.bubble for f in frames)
                issued = case.checkpoint-flushed
            else:
                if not sim.reason:
                    raise RuntimeError(f"{case.name} 未正常结束")
                flushed = check_control(case, image, ref, frames)
                issued = len(ref.pcs)
            diff = check_data(case, ref, sim)
            direct = case.checkpoint or "_jmp_" in case.name or "_call_" in case.name
            if len(image.warnings) != int(bool(diff and direct)):
                raise RuntimeError(f"{case.name} 静态提示异常 {image.warnings}")
            raw = reference_trace(work, iv, image, sim.frame.cycle)
            compare_trace(frames, raw)
            if vl:
                compare_known(raw, reference_trace(work, vl, image, sim.frame.cycle))
            group = "agu" if case.checkpoint else "branch" if case.pair else "control"
            rows.append(dict(case=case.name, group=group, frames=len(frames), issued=issued, flushed=flushed,
                             gap=case.gap if case.pair else "", status="HAZARD" if diff else "PASS",
                             expected_actual=str(diff) if diff else "", static=len(image.warnings),
                             dynamic=len(sim.pipeline_risks), seed=seed,
                             backend="Icarus+Verilator" if cross else "Icarus"))
    if report:
        with report.open("w", encoding="utf8", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=rows[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--cross", action="store_true")
    parser.add_argument("--seed", type=int, default=20261226)
    args = parser.parse_args()
    rows = verify(args.cross, args.report, args.seed)
    print(rows[0]["backend"], Counter(r["status"] for r in rows), sum(r["frames"] for r in rows), "frames")
