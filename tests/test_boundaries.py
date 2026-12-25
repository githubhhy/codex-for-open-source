"""Independent integer expectations for ALU, MAC, forwarding and memory."""
from dataclasses import replace
import unittest

from sim.assembler import assemble
from sim.engine import Simulation, compare_frames


class Boundaries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = Simulation(assemble("nop"), "compare")
        cls.addClassCleanup(cls.sim.close)

    def execute(self, source):
        self.sim.reset(assemble(source))
        frames = list(self.sim.run(1500))
        self.assertTrue(self.sim.reason)
        return frames

    def test_signed_saturation(self):
        low, high = -(1 << 23), (1 << 23)-1
        values = (low, low+1, -1, 0, 1, high-1, high)
        src = [f".reg r{i},{v}" for i, v in enumerate(values)]
        expected = []
        for i, a in enumerate(values):
            for j, b in enumerate(values):
                for op, result in (("adds", a+b), ("subs", a-b)):
                    src += [f"{op} r20,r{i},r{j}", f"st dm0({len(expected)}),r20"]
                    expected.append(min(high, max(low, result)) & 0xffffff)
        self.execute("\n".join(src))
        self.assertEqual(self.sim.dm[0], {i: f"{x:06X}" for i, x in enumerate(expected)})

    def test_rounding_half_and_saturation(self):
        # Signed 48-bit fixed point. At a tie, add half and floor towards -inf.
        low, high = -(1 << 23), (1 << 23)-1
        integers = (low, -2, -1, 0, 1, high)
        fractions = (0, 0x7fffff, 0x800000, 0x800001, 0xffffff)
        src = [f".reg r{i},{v}" for i, v in enumerate(integers + fractions)]
        expected = [{}, {}]
        for i, whole in enumerate(integers):
            for j, frac in enumerate(fractions):
                addr = i*len(fractions)+j
                value = (whole << 24) + frac
                rounded = (value + (1 << 23)) >> 24
                src += [f"movel acr0,r{i}:r{j+len(integers)}",
                        "move.rnd r20,acr0", "move.rnd.sat r21,acr0", "nop",
                        f"st dm0({addr}),r20", f"st dm1({addr}),r21"]
                expected[0][addr] = f"{rounded & 0xffffff:06X}"
                expected[1][addr] = f"{min(high, max(low, rounded)) & 0xffffff:06X}"
        self.execute("\n".join(src))
        self.assertEqual(self.sim.dm, tuple(expected))

    def test_dual_bank_crossing_and_forwarding(self):
        frames = self.execute("""
.dm0 255,0x123456,-1
.dm1 511,1,0x654321
set stp0,1
set stp1,1
set ar0,255
set ar1,511
set ar2,767
set ar3,1023
dblld r1,dm0(ar0++),r2,dm1(ar1++)
dblst dm0(ar2++),r1,dm1(ar3++),r2
dblld r1,dm0(ar0++),r2,dm1(ar1++)
dblst dm0(ar2++),r1,dm1(ar3++),r2
""")
        events = [f.accesses for f in frames if f.accesses]
        expected = []
        for offset, (left, right) in enumerate([("123456", "000001"), ("FFFFFF", "654321")]):
            expected += [((0, 255+offset, False, left), (1, 511+offset, False, right)),
                         ((0, 767+offset, True, left), (1, 1023+offset, True, right))]
        self.assertEqual(events, expected)
        self.assertEqual(frames[-1].values[36:40], ("0101", "0201", "0301", "0401"))

    def test_repeat_then_branch(self):
        frames = self.execute("""
set r1,3
set r2,2
outer: rep 2,r1
add r3,r3,1
add r4,r4,2
add r2,r2,-1
jmp.ne outer
st dm0(1),r3
st dm1(1),r4
""")
        self.assertEqual(self.sim.dm, ({1: "000006"}, {1: "00000C"}))
        self.assertEqual(sum(f.pc == 3 and not f.bubble for f in frames), 6)
        # Both the taken and fall-through d0 branches inject three NOPs.
        self.assertEqual([f.cycle for f in frames if f.bubble], [11, 12, 13, 23, 24, 25])
        self.assertEqual([frames[i-1].pc for i in (14, 26)], [2, 7])

    def test_external_init_and_write(self):
        self.execute("""
.dm0 0xffff,0x123456
ld r1,dm0(0xffff)
ld r2,dm1(0xffff)
st dm1(0xffff),r1
ld r3,dm1(0xffff)
""")
        self.assertEqual(self.sim.frame.values[1:4], ("123456", "000000", "123456"))

    def test_partial_unknown(self):
        src = """ld r1,dm0(0)
and r2,r1,1
st dm1(1),r2
or r2,r2,2
st dm1(2),r2
ld r3,dm1(2)
ld r4,dm0(0x800)"""
        with Simulation(assemble(src), "compare", x_dm=True) as sim:
            frames = list(sim.run(40))
            self.assertTrue(sim.reason)
            before, after = [f for f in frames if "R2" in f.changes]
            self.assertEqual(before.values[2], "00000X")
            self.assertEqual(before.values[2], after.values[2])
            self.assertEqual(before.unknown["R2"], "0"*23+"X")
            self.assertEqual(after.unknown["R2"], "0"*22+"1X")
            self.assertEqual(sim.frame.unknown["R3"], after.unknown["R2"])
            self.assertEqual(sim.frame.unknown["R4"], "X"*24)
            bad = replace(after, unknown={**after.unknown, "R2": before.unknown["R2"]})
            with self.assertRaisesRegex(RuntimeError, "R2 bits"):
                compare_frames(after, bad)
            sim.dm_unknown[1][2] = before.unknown["R2"]
            with self.assertRaisesRegex(RuntimeError, r"DM1\[0002\]"):
                sim.verify_dm()
