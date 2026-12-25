"""Directed, observable semantic probes for every assembled decoder entry."""
import argparse
import csv
from pathlib import Path
import re

from .assembler import CORE, PREFIX, assemble
from .engine import NAMES, Simulation
from .golden import ARITH, LOGIC, SHIFTS, alu, multiply


def vectors():
    # Each row names the target RTL case, setup, instruction, suffix and
    # independently expected outputs. DM keys use decimal addresses.
    for op in ARITH + LOGIC + SHIFTS:
        for variant in (1, 2):
            x, y = -29, 3
            a, b = "r1", "r2" if variant == 1 else "3"
            if op.startswith("sub"):
                a, b, x, y = b, a, y, x
            dest = "" if op == "cmp" else "r3,"
            inst = f"{op} {dest}{a},{b}"
            val, flags = alu(op, x, y, 4)
            exp = {"FL0": flags}
            if dest:
                exp["R3"] = val
            yield f"{op}_{variant}", ".reg r1,-29\n.reg r2,3\nset fl0,4\nnop\nnop", inst, "", exp
    single = [
        ("move_1", "set ar0,27", "move r3,ar0", {"R3":27}),
        ("move_2", ".reg r1,42", "move ar2,r1", {"AR2":42}),
        ("move_3", ".reg r1,-7\nmovel acr0,r1.l", "move.s7 r3,acr0", {"R3":-7}),
        ("move_4", ".reg r1,5", "move acr1.h,r1", {"ACR1":5<<24}),
        ("set_1", "", "set r31,-1", {"R31":-1}),
        ("set_2", "", "set ar1,65535", {"AR1":65535}),
        ("ld", ".dm0 10,-5", "ld r3,dm0(10)", {"R3":-5}),
        ("st", ".reg r1,123", "st dm1(9),r1", {"DM1[9]":123}),
        ("dblld", ".dm0 0,-3\n.dm1 0,17", "dblld r1,dm0(ar2++),r2,dm1(ar3++)",
         {"R1":-3,"R2":17,"AR2":1,"AR3":1}),
        ("dblst", ".reg r1,-3\n.reg r2,17", "dblst dm0(ar2++),r1,dm1(ar3++),r2",
         {"DM0[0]":-3,"DM1[0]":17,"AR2":1,"AR3":1}),
        ("abs", ".reg r1,-55", "abs r3,r1", {"R3":55}),
        ("led_1", ".reg r1,8", "led0 r3,r1", {"R3":20}),
        ("led_2", ".reg r1,-9", "led1 r3,r1", {"R3":20}),
        ("led_3", ".reg r1,8", "ledx r3,r1", {"R3":20}),
        ("andf", "set fl0,15", "andf 5", {"FL0":5}),
        ("orf", "set fl0,4", "orf 3", {"FL0":7}),
        ("xorf", "set fl0,7", "xorf 5", {"FL0":2}),
        ("setb", "set ar0,2", "setb ar0,3", {"AR0":10}),
        ("clrb", "set ar0,10", "clrb ar0,3", {"AR0":2}),
        ("nop", ".reg r1,-12", "nop", {"R1":-12, "FL0":0}),
    ]
    for key, setup, inst, values in single:
        yield key, setup, inst, "", values
    high = 1 << 24
    base = ".reg r1,7\n.reg r2,3\n.reg r3,-2\nmovel acr0,r1.h\nmovel acr1,r3.l"
    for i, (arg, value) in enumerate([("acr1",-2), ("r2.h",3*high), ("r2.l",3), ("r2:r1",3*high+7)], 1):
        for op, sign in (("addl",1), ("subl",-1)):
            yield f"{op}_{i}", base, f"{op} acr2,acr0,{arg}", "", {"ACR2":7*high+sign*value}
        yield f"cmpl_{i}", base, f"cmpl acr1,{arg}", "", {"FL0":16 if i == 1 else 32, "ACR1":-2}
    for key, inst, val in [
        ("absl_1","absl acr2,acr1",2), ("absl_2","absl acr2,r3.h",2*high),
        ("negl_1","negl acr2,acr0",-7*high), ("negl_2","negl acr2,r2.l",-3),
        ("movel_1","movel acr2,r3:r1",-2*high+7), ("movel_2","movel acr2,r3.l",-2),
        ("postop","postop.s1 acr2,acr0",14*high)]:
        yield key, base, inst, "", {"ACR2":val}
    yield "clr", base, "clr acr0", "", {"ACR0":0,"FL0":16}
    for key, inst, val in [
        ("addl_5","addl r4,acr0,r2.h",10), ("addl_6","addl r4,acr0,r3.l",6),
        ("subl_5","subl r4,r2.h,acr0",-4), ("addlst_1","addlst r4,r2.h,acr0,dm0(ar2++),r1",10),
        ("sublst_1","sublst r4,r2.h,acr0,dm0(ar2++),r1",-4),
        ("sublst_2","sublst r4,r2.l,acr0,dm0(ar2++),r1",-7)]:
        exp = {"R4":val}
        if "st_" in key:
            exp.update({"DM0[0]":7,"AR2":1})
        yield key, base, inst, "", exp
    for op in ("mul", "mac", "mdm"):
        value = multiply(7, -2, acc=0 if op=="mul" else -2, subtract=op=="mdm")
        yield op, base, f"{op} acr1,r1,r3", "", {"ACR1":value}
    for op in ("mulld", "macld"):
        yield op, base+"\n.dm0 0,15", f"{op} acr1,r1,r2,r4,dm0(ar2++)", "", {
            "ACR1":21 if op=="mulld" else 19,"R4":15,"AR2":1}
    dual = base+"\n.dm0 0,6\n.dm1 0,8\nset stp0,1\nset stp1,1"
    yield "muldblld", dual, "muldblld acr2,r1,r2,r4,r5", "", {
        "ACR2":21,"R4":6,"R5":8,"AR0":1,"AR1":1}
    yield "conv", dual, "conv acr1,dm0(ar0++),dm1(ar1++)", "", {"ACR1":46,"AR0":1,"AR1":1}
    yield "rep", ".reg r1,4", "rep 2,r1", "add r2,r2,1\nadd r3,r3,2", {"R2":4,"R3":8,"LOOPN":0}
    for n, target in enumerate(("r1", "dest"),1):
        yield f"jump_{n}", ".reg r1,6", "jmp "+target, "set r2,7\ndest: set r3,9", {"R2":0,"R3":9}
        yield f"call_{n}", ".reg r1,7\nset sp,32", "call "+target, "set r2,7\ndest: set r3,9", {
            "R2":0,"R3":9,"SP":33,"DM1[32]":6}
    for op in ("ret","reti"):
        yield op, "set sp,33\n.dm1 32,7", op, "set r2,7\nset r3,9", {"R2":0,"R3":9,"SP":32}
    yield "sleep_1", "", "sleep", "set r3,8", {"R3":0,"MEM_EN":0}
    yield "sleep_2", "", "sleep 17", "set r3,8", {"R3":8,"MEM_EN":1}
    yield "butterfly", ".dm0 0,10,2\n.dm1 0,20,4\nset ar1,1\nset stp1,1\nset r27,1", (
        "butterfly.s7 4,4"), "nop\n"*6, {"DM0[0]":12,"DM0[1]":8,"DM1[0]":24,"DM1[1]":16}
    for i, src in enumerate(("r0:r1","acr0")):
        for j, (dest, value) in enumerate((("r3",0x44000),("acr2",0x8000))):
            yield f"acc1_{1+2*i+j}", ".reg r1,4\nmovel acr0,r1.l", f"sqrt {dest},{src}", "", {
                dest.upper():value}


def execute(sim, setup, inst, tail, expected):
    prefix = setup+"\n"+"nop\n"*4
    src = prefix+inst+"\n"+tail
    prog = assemble(src)
    target = len(assemble(prefix).words)
    sim.reset(prog)
    frames = [sim.frame, *sim.run(100)]
    if not sim.reason:
        raise RuntimeError("未按预期结束")
    if not any(f.pc == target and not f.bubble and f.word == f"{prog.words[target]:08X}" for f in frames):
        raise RuntimeError("未观察到目标译码")
    values = dict(zip(NAMES, sim.frame.values))
    values["MEM_EN"] = sim.frame.ports[-1]
    for key, val in expected.items():
        if key.startswith("DM"):
            actual = sim.dm[int(key[2])].get(int(key[4:-1]))
        else:
            actual = values[key]
        if actual is None or int(actual,16) != val % (1 << (4*len(actual))):
            raise RuntimeError(f"{key} 预期 {val} 实际 0x{actual}")
    return prog.words[target]


def verify(report=None):
    decoder = (CORE/"id_decode_logic.v").read_text("gbk", errors="replace")
    keys = {k.lower() for k in re.findall(r"^\s*\x60(\w+):\s*begin", decoder, re.M)}
    keys = (keys & PREFIX.keys()) - {"in","out"}
    rows, failures = {}, []
    with Simulation(assemble("nop")) as sim:
        for key, setup, inst, tail, expected in vectors():
            if key in rows:
                raise RuntimeError(f"重复 {key}")
            try:
                word = execute(sim, setup, inst, tail, expected)
                if not re.fullmatch(PREFIX[key].replace("?", "."), f"{word:032b}"[:10]):
                    raise RuntimeError("编码不符")
                result = "PASS"
            except (ValueError, RuntimeError) as exc:
                result = str(exc)
                failures.append(f"{key} {inst} · {result}")
            rows[key] = (key, inst, str(expected), result)
    if rows.keys() != keys or len(keys) != 117:
        raise RuntimeError(f"译码条目异常 {keys ^ rows.keys()}")
    if report:
        with report.open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(["entry","instruction","expected","status"])
            writer.writerows(rows.values())
    print(f"基础功能探针 {len(rows)-len(failures)}/{len(rows)}")
    if failures:
        raise RuntimeError("\n".join(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path)
    verify(parser.parse_args().report)
