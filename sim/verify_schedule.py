"""Recheck the earlier branch and AGU hazards with safe instruction spacing."""
import argparse
from collections import Counter
import csv
from pathlib import Path
import tempfile

from .assembler import assemble, assemble_scheduled, AssemblyError
from .engine import Simulation, TOOLS
from .golden import Reference
from .verify_branches import agu_cases, Case, check_control, check_data, dependencies
from .verify_top import compare_trace, compile_top, reference_trace
from .verify_verilator import compare_known, compile_verilator


def padded_source(source, padding):
    # Reconstruct the source seen by the independent interpreter, keeping
    # target labels on the first NOP. Directives do not consume PM space.
    result = []
    for number, line in enumerate(source.splitlines(), 1):
        if number in padding:
            label, sep, inst = line.rpartition(":")
            result.extend([label+sep+" nop", *(["nop"]*(padding[number]-1)), inst.strip()])
        else:
            result.append(line)
    return "\n".join(result)


def repairs():
    for case in (*dependencies(), *agu_cases()):
        if case.pair in ("ADD-ST", "LD-ADD"):
            continue
        needed = (5 if case.pair.startswith("BUTTERFLY-") else 1) - case.gap
        if needed <= 0:
            continue
        stack_pointer = case.pair in ("BUTTERFLY-RET", "BUTTERFLY-RETI")
        source = case.source
        if stack_pointer:
            # A literal address cannot be silently changed by the compiler.
            # Re-express that address as its equivalent label, without adding
            # any spacing in the test generator.
            try:
                assemble_scheduled(source)
            except AssemblyError as exc:
                if "栈目标" not in str(exc):
                    raise
            else:
                raise RuntimeError(f"{case.name} 原固定返回地址已失效")
            slot, body = source.split("\n", 1)
            source = slot.split(",")[0]+",target\n"+body
            if assemble(source).dm != assemble(case.source).dm:
                raise RuntimeError("标签与原始栈地址不等价")
        image = assemble_scheduled(source)
        if sum(image.padding.values()) != needed:
            raise RuntimeError(f"{case.name} 预期间隔增加 {needed} 拍，实测 {image.padding}")
        source = padded_source(source, image.padding)
        if stack_pointer:
            addr = sum(not s.startswith(".") for s in source.split("target:")[0].splitlines())
            source = source.replace(",target\n", f",{addr}\n", 1)
        rebuilt = assemble(source)
        if image.warnings or (image.words, image.dm, image.initial) != (rebuilt.words, rebuilt.dm, rebuilt.initial):
            raise RuntimeError(f"{case.name} 仍有风险或重定位不一致")
        yield Case(case.name, source, case.pair, case.gap+needed), image, needed, stack_pointer


def loops():
    """Independent loop lengths and insertion points, including the wrap edge."""
    move, store = "move.s7 r3,acr0", "st dm0(ar2++),r3"
    for count in (2, 3, 7):
        prefix = (f".reg r10,{count}\n.reg r1,9\n.reg r2,7\n.reg r3,16\n.dm0 0,33\n.dm1 0,44\n"
                  "mul acr0,r1,r2\nnop\nnop\nnop\nnop\n")
        for name, body, pos in (("within", [move, store], 1), ("wrap", [store, move], 0),
                                ("accumulate", [store, "mac acr0,r1,r2", move], 0),
                                ("dual", [move, "dblld r4,dm0(ar0),r5,dm1(ar1)"], 1)):
            source = prefix + f"rep {len(body)},r10\n" + "\n".join(body)
            image = assemble_scheduled(source)
            body.insert(pos, "nop")
            expected = prefix + f"rep {len(body)},r10\n" + "\n".join(body)
            if image.words != assemble(expected).words:
                raise RuntimeError(f"REP {name} 循环长度或插入位置错误")
            if Reference().run(source).dm != Reference().run(expected).dm:
                raise RuntimeError("REP 顺序结果发生变化")
            yield Case(f"REP_{name}_{count}", expected), image, 1, False


def verify(cross, report):
    TOOLS.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-spacing-") as tmp, Simulation(assemble("nop"), "compare") as sim:
        work = Path(tmp)
        iv = compile_top(work, "icarus")
        vl = compile_verilator(work) if cross else None
        for case, image, nops, stack_pointer in (*repairs(), *loops()):
            sim.reset(image)
            frames = [sim.frame, *sim.run(150)]
            if not sim.reason:
                raise RuntimeError(f"{case.name} 未正常结束")
            ref = Reference().run(case.source)
            check_control(case, image, ref, frames)
            check_data(case, ref, sim)
            raw = reference_trace(work, iv, image, sim.frame.cycle)
            compare_trace(frames, raw)
            if vl:
                compare_known(raw, reference_trace(work, vl, image, sim.frame.cycle))
            rows.append(dict(case=case.name, source="stack_label" if stack_pointer else "unchanged", added_nops=nops,
                             frames=len(frames), status="PASS", backend="Icarus+Verilator" if cross else "Icarus"))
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
    args = parser.parse_args()
    rows = verify(args.cross, args.report)
    print(Counter(r["source"] for r in rows), sum(r["frames"] for r in rows), "frames")
