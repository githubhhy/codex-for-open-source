"""Special-function checks independent of example programs and table source files."""
from dataclasses import replace
import math
import unittest

from sim.assembler import assemble
from sim.engine import Simulation
from sim.golden import Reference, special
from sim.verify_special import OPS, check_frames, error, groups, program


class SpecialFunctions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = Simulation(assemble("nop"), "compare")
        cls.addClassCleanup(cls.sim.close)

    def trace(self, image):
        self.sim.reset(image)
        frames = [self.sim.frame, *self.sim.run(1408)]
        self.assertTrue(self.sim.reason)
        return frames

    def test_fractional_values(self):
        # Choose 24 fractional bits for the operand. Undo this scale when
        # comparing the corrected ACR word to ordinary real arithmetic.
        nums = [1, 2, 3, 5, 6, 9, 11, 15, 21, 37, 65]
        for op in OPS[:-1]:
            shift = 12 if op == "exp" else 24
            values = [n << (shift-2) for n in nums]
            frames = self.trace(program(op, values, 0xa509))
            check_frames(op, values, 0xa509, frames)
            for i, n in enumerate(nums):
                x = n / 4
                word = int(frames[12+i*6].values[34], 16)
                if op == "sqrt":
                    actual, ideal = word / (1 << 26), math.sqrt(x)
                elif op == "log2":
                    actual, ideal = word / (1 << 14) - 24, math.log2(x)
                elif op == "recip":
                    actual, ideal = word / (1 << 38), 1/x
                else:
                    actual, ideal = word / (1 << 14), 2**x
                with self.subTest(op=op, x=x):
                    # All these binary fractions land exactly on lookup bins.
                    self.assertAlmostEqual(actual, ideal, delta=max(1, abs(ideal))*2/16384)

    def test_guard_and_predicate(self):
        # Bit 47 alone in an unsigned product is legitimate. A nonzero guard
        # byte, including that of a negative register pair, selects all ones.
        for op in OPS:
            with self.subTest(op=op):
                inst = ["mul.uu acr0,r4,r4", "mul.uu.s1 acr1,r4,r4",
                        "set fl0,0xa5f9", f"{op}.ne r5,r4:r0", f"{op}.ne acr2,acr1",
                        f"{op}.eq r6,acr0", f"{op}.eq r7,acr1", f"{op}.eq r8,r4:r0",
                        f"{op}.eq acr3,acr1"]
                source = ".reg r4,-1\n.reg r5,123\n" + "\nnop\nnop\nnop\nnop\n".join(inst)
                ref = Reference().run(source)
                frames = self.trace(assemble(source))
                self.assertEqual(frames[25].values[48], "A5F9")
                self.assertEqual(frames[25].values[5], "00007B")
                self.assertEqual(int(frames[25].values[34], 16), 0)
                end = frames[-1].values
                self.assertEqual([int(v, 16) for v in end[:32]], ref.r)
                self.assertEqual([int(v, 16) for v in end[32:36]], ref.acr)
                self.assertEqual(int(end[48], 16), ref.sr["fl0"])
                self.assertEqual(end[7], end[8])
                if op == "exp":
                    self.assertNotEqual(end[6], end[7])

    def test_zero_and_shift_limit(self):
        self.assertEqual(special("sqrt", 0), (0x4000, 0x4000))
        self.assertEqual(special("log2", 0), (0, 0))
        self.assertEqual(special("recip", 0), ((48 << 18) | 16383, 16383 << 32))
        self.assertEqual(special("exp", 1 << 18), special("exp", 0))
        for op, args in (("exp", [n << 12 for n in (31, 32, 33)]),
                         ("recip", [1 << n for n in (17, 16, 15)])):
            frames = self.trace(program(op, args, 0x1234))
            words = check_frames(op, args, 0x1234, frames)
            self.assertEqual([v >> 18 for v in words], [31, 32, 33])
            self.assertEqual(frames[18].values[34], frames[24].values[34])
        self.assertIsNone(error("recip", 0, 0))
        self.assertIsNone(error("sqrt", 1 << 47, 0))

    def test_second_seed_and_corrupt_trace(self):
        for op, kind, points in groups(8675309):
            if kind != "boundary":
                continue
            with self.subTest(op=op):
                frames = self.trace(program(op, points, 0x3cc4))
                check_frames(op, points, 0x3cc4, frames)
                for clk, reg in ((10, 2), (10, 33), (12, 3), (12, 34), (12, 48)):
                    bad = frames.copy()
                    values = list(frames[clk].values)
                    values[reg] = f"{int(values[reg], 16) ^ 1:X}"
                    bad[clk] = replace(frames[clk], values=tuple(values))
                    with self.assertRaisesRegex(RuntimeError, f"CLK {clk} "):
                        check_frames(op, points, 0x3cc4, bad)
