import re
import unittest

from sim.assembler import CORE, ROOT, PREFIX, ALU, SHIFTS, AssemblyError, assemble
from sim.engine import Simulation, NAMES


def example(name):
    return assemble(next((ROOT / "examples").glob(name + "*.asm")).read_text("utf8"))


class Assembly(unittest.TestCase):
    def test_sr_symbolic_names_and_register_namespaces(self):
        for i, name in enumerate(NAMES[36:]):
            with self.subTest(name=name):
                ops = "set {0}, 1\nmove r7, {0}\nmove {0}, r1\nsetb {0}, 0"
                self.assertEqual(assemble(ops.format(name)).words, assemble(ops.format(f"sr{i}")).words)
        self.assertNotEqual(assemble("set r2,1").words, assemble("set ar2,1").words)
        for src in ("set pc,1", "move r1,pc", "ld r0,dm0(sr2++)"):
            with self.subTest(src=src), self.assertRaises(AssemblyError):
                assemble(src)

    def test_manual_example(self):
        p = assemble("set r1,7\nset r2,#5\nadd r3,r1,r2\nst dm0(0x20),r3\nld r4,dm0(0x20)")
        self.assertEqual(p.hex().split(), "02020007 02040005 41861100 34460020 34080020".split())

    def test_fields(self):
        p = assemble(".equ x, 0x7f\njmp.ne end\n.org 4\nend: cmp r31,#-1\n"
                     "sub r1,#x,r2\nsetb sr31,15\nld r3,dm1(ar2-2)\n.word 0x12345678")
        self.assertEqual(p.hex().split(), ["80400103"] + ["81000000"]*3 +
                         ["445FFFFF", "43C2207F", "C2001F0F", "24075FFE", "12345678"])

    def test_invalid(self):
        for s in ["set r32,0", "add r1,r2,#4096", "set r0,-32769", "set.eq r0,0",
                  "add.eq r0,r1,5", "foo", "setb ar0,16", "jmp nowhere", "ld r0,dm0(ar1+4096)",
                  "rep 0,r1", "dblld r1,dm0(ar1),r1,dm1(ar2)", "ror r1,r2,24",
                  "in dm0(0)", "out dm1(0)", "mul.ss.us acr1,r1,r2", "set r1,",
                  ".org 1408\nnop", ".dm0 0x600,1", ".org 0\nnop", "top: nop"]:
            with self.subTest(s=s), self.assertRaises(AssemblyError) as error:
                assemble("top: nop\n" + s)
            self.assertGreaterEqual(error.exception.line, 2)

    def test_decoder_coverage(self):
        # Check every distinct RTL case against a mnemonic sample. This tests
        # encodings, not all semantic combinations of operands and hazards.
        cases = """move r1,ar0
move sp,r1
move.s9.rnd.sat r1,acr1
move acr3.h,r1
set r0,1
set ar2,7
ld r0,dm0(r1)
st dm1(ar2+r1),r1
dblld r1,dm0(ar0++),r2,dm1(--ar1)
dblst dm0(ar0),r1,dm1(ar1),r2
abs.sat r3,r1
andf 1
orf 2
xorf 3
led0 r2,r1
led1 r2,r1
ledx r2,r1
absl acr0,acr1
absl acr0,r1.h
negl acr0,acr2
negl acr1,r2.l
movel acr1,r1:r2
movel acr1,r2.l
clr acr1
postop.s15 acr1,acr2
addl r0,acr1,r2.h
addl r0,acr1,r2.l
subl r0,r2.h,acr1
addlst r1,r2.h,acr3,dm1(ar1++),r4
sublst r1,r2.h,acr3,dm0(ar2++),r4
sublst r1,r2.l,acr3,dm1(ar3++),r4
mul.uu acr2,r2,r3
mac.us.s10 acr3,r2,r3
mdm acr3,r2,r3
mulld acr1,r2,r3,r4,dm1(ar2++)
macld acr1,r2,r3,r4,dm0(--ar3)
muldblld.br0.br1 acr1,r2,r3,r4,r31
conv.sub acr1,dm0(ar0++),dm1(ar1++)
rep 2,r1
jmp r2
jmp.eq 4
call r3
call.d1 8
nop
ret
reti.d3
sleep
sleep 1
butterfly.s4.rnd 4,4
sqrt r1,r2:r3
exp acr0,r2:r3
log2 r2,acr1
recip acr2,acr1
setb fl0,1
clrb gpio_p0,0""".splitlines()
        for op in ALU + SHIFTS:
            for operand in ("r3", "1"):
                params = f"{operand},r2" if op.startswith("sub") else f"r2,{operand}"
                cases.append(op + " " + ("" if op == "cmp" else "r1,") + params)
        for op in ("addl", "subl", "cmpl"):
            for src in ("acr2", "r2.h", "r2.l", "r2:r3"):
                cases.append(op + " " + ("" if op == "cmpl" else "acr0,") + "acr1," + src)
        decoder = (CORE / "id_decode_logic.v").read_text("gbk", errors="replace")
        expected = set(re.findall(r"^\s*\x60(\w+):\s*begin", decoder, re.M))
        expected = {k.lower() for k in expected if k.lower() in PREFIX} - {"in", "out"}
        reached = set()
        for word in assemble("\n".join(cases)).words.values():
            matches = [k for k in expected if re.fullmatch(PREFIX[k].replace("?", "."), f"{word:032b}"[:10])]
            self.assertEqual(len(matches), 1)
            reached.update(matches)
        self.assertEqual(reached, expected)
        self.assertEqual(len(reached), 117)


class Core(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = Simulation(assemble("nop"))
        cls.addClassCleanup(cls.sim.close)

    def execute(self, src):
        self.sim.reset(assemble(src) if isinstance(src, str) else src)
        self.frames = list(self.sim.run(250))
        self.assertTrue(self.sim.reason)
        self.values = dict(zip(NAMES, self.sim.frame.values))
        self.assertNotRegex(" ".join(self.values.values()), "[XZ]")

    def expect(self, **regs):
        for k, v in regs.items():
            self.assertEqual(int(self.values[k], 16), v % (1 << (4 * len(self.values[k]))), k)

    def test_branch_and_memory(self):
        self.execute(example("01"))
        self.expect(R0=16, R4=16, R1=0, AR2=4, AR3=4)
        self.assertEqual(list(self.sim.dm[1].values()), ["000003", "000008", "000006", "000010"])
        self.assertEqual(sum(f.bubble for f in self.frames), 12)

    def test_repeat_dot_product(self):
        self.execute(example("02"))
        self.expect(ACR0=122, R3=122, AR0=3, AR1=3, LOOPN=0)
        self.assertEqual(self.sim.dm[1][8], "00007A")

    def test_stack(self):
        self.execute(example("03"))
        self.expect(SP=256, R2=81, ACR0=81)
        self.assertEqual(self.sim.dm[1][256], "000003")
        self.assertEqual(self.sim.dm[0][0], "000051")

    def test_move_store_hazard(self):
        self.execute("set r1,13\nset r2,9\nmul acr0,r1,r2\nnop\nnop\n"
                     "move.s7 r3,acr0\nst dm0(5),r3\nst dm1(3),r3")
        self.assertFalse(self.sim.program.padding)
        self.assertEqual([r["code"] for r in self.sim.pipeline_risks.values()], ["MOVE-ST"])
        self.expect(R3=117)
        self.assertEqual(self.sim.dm, ({5: "000000"}, {3: "000075"}))

    def test_flags(self):
        self.execute(example("04"))
        self.expect(R3=0x800000, R4=10, R5=0x7fffff, R6=4)

    def test_butterfly(self):
        self.execute(example("05"))
        self.expect(AR1=3)
        self.assertEqual(self.sim.dm, ({0: "00000C", 1: "000008"}, {0: "000018", 1: "000010"}))

    def test_alu_edges_and_extensions(self):
        self.execute(".reg r0,0x800000\nabs r1,r0\nabs.sat r2,r0\nled0 r3,r0\n"
                     "led1 r4,r0\nledx r5,r0\nasr r6,r0,3\nrol r7,r0,1\nrcr r8,r0,1\n"
                     "set fl0,0xff\nandf 5\nmove r9,fl0\norf 3\nmove r10,fl0\nxorf 4\n"
                     "move r11,fl0\nset guards01,0x8000\nmove r12,guards01\n"
                     "set ar2,0x8000\nmove r13,ar2")
        self.expect(R1=0x800000, R2=0xffffff, R3=0, R4=1, R5=0, R6=0xf00000,
                    R7=1, R8=0xc00000, R9=0xf5, R10=0xf7, R11=0xf3, R12=0xff8000, R13=0x8000)

    def test_conditional(self):
        self.execute("set r1,-3\nset r2,5\nsub r3,r2,r1\ncmp r1,r2\n"
                     "addn.sgt r6,r2,r2\naddn.slt r7,r2,r2\nsub r8,#-2,r1")
        self.expect(R1=-3, R3=8, R6=10, R7=0, R8=1)

    def test_mac_and_lut(self):
        self.execute(".reg r1,0x400000\n.reg r2,-2\n.reg r5,4\nmovel acr0,r1.h\n"
                     "movel acr1,r2.l\naddl acr2,acr0,acr1\nsubl acr3,acr0,acr2\n"
                     "move.s7 r3,acr3\nmove r4,acr0\nsqrt r6,r0:r5\nsqrt acr2,r0:r5")
        self.expect(ACR1=-2, ACR3=2, R3=2, R4=0x400000, R6=0x44000, ACR2=0x8000)

    def test_modulo_and_sr(self):
        self.execute("set ar0,10\nset stp0,2\nset btm0,10\nset top0,13\nset r1,21\n"
                     "st dm0(ar0++%),r1\nst dm0(ar0++%),r1\nld r10,dm0(ar0+2)\n"
                     "setb ar3,7\nsetb ar3,3\nclrb ar3,7\nmove r12,ar3")
        self.expect(AR0=10, R10=21, R12=8)

    def test_dual_store_and_reset(self):
        self.execute(".reg r0,-1\n.reg r31,42\ndblst dm0(ar2++),r0,dm1(ar3++),r31")
        self.assertEqual(self.sim.dm, ({0: "FFFFFF"}, {0: "00002A"}))
        self.execute("nop")
        self.expect(R0=0, R31=0, AR2=0, AR3=0)
        self.assertEqual(self.sim.dm, ({}, {}))

    def test_loop_limit(self):
        self.sim.reset(assemble("spin: jmp spin"))
        self.assertEqual(len(list(self.sim.run(50))), 50)
        self.assertFalse(self.sim.reason)


if __name__ == "__main__":
    unittest.main()

