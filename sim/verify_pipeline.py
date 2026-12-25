"""Sweep producer/consumer distances, reporting actual architectural outputs."""
import argparse
import csv
from pathlib import Path

from .assembler import assemble, _encode_image
from .engine import Simulation, NAMES

# A vertical bar denotes the gap under test.
PAIRS = {
    "LD-ADD": (".dm0 0,17\nld r1,dm0(0)|add r2,r1,3", {"R2":20}),
    "ADD-ST": (".reg r1,9\nadd r2,r1,4|st dm0(1),r2", {"DM0[1]":13}),
    "MAC-MOVE": (".reg r1,9\n.reg r2,7\nmac acr0,r1,r2|move.s7 r3,acr0", {"R3":63}),
    "MOVE-ST": (".reg r1,9\n.reg r2,7\nmul acr0,r1,r2\nnop\nnop\nmove.s7 r3,acr0|st dm0(1),r3",
                {"DM0[1]":63}),
    "ADD-JMP": (".reg r1,-1\nadd r1,r1,1|jmp.eq done\nset r2,9\ndone: set r3,7", {"R2":0,"R3":7}),
    "REP-JMP": (".reg r1,3\nrep 2,r1\nadd r2,r2,2\nadd r3,r3,1|jmp done\nset r2,9\ndone: nop",
                {"R2":6,"R3":3}),
    "DBLLD-DBLST": (".dm0 0,13\n.dm1 0,5\nset ar2,1\nset ar3,1\nnop\nnop\n"
                     "dblld r1,dm0(ar0),r2,dm1(ar1)|dblst dm0(ar2),r1,dm1(ar3),r2",
                     {"DM0[1]":13,"DM1[1]":5}),
    "BUTTERFLY-LD": (".dm0 0,10,2\n.dm1 0,20,4\nset ar1,1\nset stp1,1\nset r27,1\nnop\n"
                      "butterfly.s7 4,4|ld r3,dm0(0)\n"+"nop\n"*6, {"R3":12,"DM0[0]":12,"DM1[1]":16}),
    "STP-CONV": ("set stp0,1\nset stp1,1|conv acr0,dm0(ar0++),dm1(ar1++)", {"AR0":1,"AR1":1}),
    "STP-DBLLD": ("set stp0,1\nset stp1,1|dblld r1,dm0(ar0++),r2,dm1(ar1++)", {"AR0":1,"AR1":1}),
}


KNOWN = {("MOVE-ST", 0): {"DM0[1]": 0},
         **{("BUTTERFLY-LD", n): {"R3":v, "DM0[0]":12, "DM1[1]":16}
            for n,v in [(0,10), (1,10), (3,8)]},
         **{(name, 0): {"AR0":0, "AR1":0} for name in ("STP-CONV", "STP-DBLLD")}}


def sweep(report=None):
    rows = []
    with Simulation(assemble("nop"), "compare") as sim:
        for pair, (source, expected) in PAIRS.items():
            for gap in range(7):
                program = _encode_image(source.replace("|","\n"+"nop\n"*gap))
                sim.reset(program)
                list(sim.run(100))
                if not sim.reason:
                    raise RuntimeError(f"{pair} +{gap} 未结束")
                regs = dict(zip(NAMES, sim.frame.values))
                actual = {}
                for k in expected:
                    val = sim.dm[int(k[2])].get(int(k[4:-1])) if k.startswith("DM") else regs[k]
                    actual[k] = int(val, 16) if val else None
                ok = actual == expected
                if actual != KNOWN.get((pair, gap), expected) or (not ok and not program.warnings):
                    raise RuntimeError(f"{pair} gap={gap} 结果或警告异常 {actual} {program.warnings}")
                rows.append((pair, gap, str(expected), str(actual), "PASS" if ok else "HAZARD"))
                if not ok:
                    print(pair, gap, actual)
    if report:
        with report.open("w", encoding="utf8", newline="") as f:
            out = csv.writer(f, lineterminator="\n")
            out.writerow(["pair","gap","expected","observed","status"])
            out.writerows(rows)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path)
    sweep(parser.parse_args().report)
