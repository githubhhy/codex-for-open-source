from dataclasses import replace
import unittest

from sim.assembler import ROOT, assemble
from sim.engine import NAMES, Simulation
from sim.golden import Reference, alu, conditions, mac_result, multiply, post, reverse_address
from sim.verify_mac_flags import check_frames, programs, scheduled
from sim.verify_verilator import compare_known


class Independent(unittest.TestCase):
    def test_mac_overflow_and_saturation_are_distinct(self):
        # A left shift can overflow even if the wrapped sum fits.
        self.assertEqual(mac_result(1 << 54, code=2, acc=1).flags(0x120a), 0x128a)
        self.assertEqual(mac_result(1, acc=(1 << 55)-1).flags(0), 0xa0)
        self.assertEqual(mac_result(1, acc=-(1 << 55), subtract=True).flags(0), 0x80)
        self.assertEqual(mac_result((1 << 55)-1, rnd=True).flags(0), 0xa0)
        # A saturating operation suppresses a new MV but retains a prior MV.
        clipped = mac_result(1 << 54, code=1, sat=True)
        self.assertEqual(clipped.value, -(1 << 47))
        self.assertEqual(clipped.flags(0x1109), 0x1169)
        self.assertEqual(clipped.flags(0x1189), 0x11e9)
        self.assertEqual(mac_result(0).flags(0x11e9), 0x11d9)
        self.assertEqual(mac_result(1).flags(0x11d9), 0x11c9)
        for edge in (-(1 << 47), (1 << 47)-1):
            self.assertFalse(mac_result(edge, sat=True).saturated)
        self.assertTrue(mac_result((1 << 47)-1, rnd=True, sat=True).saturated)

    def test_fl0_high_byte_readback_and_reset(self):
        # The debugger and batch sampler used to hardwire FL0[15:8] to zero.
        src = "set fl0,0xa509\nnop\nnop\nnop\nmove r2,fl0"
        with Simulation(assemble(src), "compare") as sim:
            list(sim.run(32))
            self.assertEqual((sim.frame.values[48], sim.frame.values[2]), ("A509", "FFA509"))
            sim.reset(assemble("nop"))
            self.assertEqual(sim.frame.values[48], "0000")

    def test_mac_flag_programs(self):
        with Simulation(assemble("nop")) as sim:
            for label, setup, ops in programs(seed=8675309):
                with self.subTest(case=label):
                    image, checks = scheduled(setup, ops)
                    sim.reset(image)
                    frames = [sim.frame, *sim.run(1408)]
                    self.assertTrue(sim.reason)
                    check_frames(label, frames, checks)
                    # Even a single-cycle wrong value before writeback must fail.
                    wrong = list(frames[2].values)
                    wrong[48] = "0080"
                    frames[2] = replace(frames[2], values=tuple(wrong))
                    with self.assertRaisesRegex(RuntimeError, "CLK 2 .*FL0"):
                        check_frames(label, frames, checks)

    def test_all_predicates(self):
        # ADDN preserves FL0. Read all 23 counters after each set of predicates.
        with Simulation(assemble("nop")) as sim:
            for start in range(0, 256, 32):
                src = [".reg r31,1"]
                expected = {}
                totals = [0]*23
                for flags in range(start, start+32):
                    src += [f"set fl0,{flags}"] + ["nop"]*3
                    for i,(cond,active) in enumerate(conditions(flags).items()):
                        src.append(f"addn.{cond} r{i},r{i},r31")
                        totals[i] += active
                    src.extend(["nop"]*5)
                    expected[len(src)-1] = (flags, tuple(totals))
                sim.reset(assemble("\n".join(src)))
                for frame in sim.run(1100):
                    if frame.cycle in expected:
                        flags, counts = expected.pop(frame.cycle)
                        self.assertEqual(int(frame.values[48],16), flags)
                        self.assertEqual(tuple(int(v,16) for v in frame.values[:23]), counts, flags)
                self.assertFalse(expected)
                self.assertTrue(sim.reason)

    def test_integer_edges(self):
        self.assertEqual(alu("add", 0x7fffff, 1), (0x800000, 10))
        self.assertEqual(alu("subc", 0, 0), (0xffffff, 2))
        self.assertEqual(alu("addc", -1, 0, 4), (0, 5))
        self.assertEqual(alu("subs", -8388608, 1), (0x800000, 6))
        self.assertEqual(multiply(-1, -2, "us"), -33554430)
        self.assertEqual(multiply(1, 1, acc=(1<<55)-1), -(1<<55))
        self.assertEqual(post((1<<47)-1, rnd=True, sat=True), (1<<47)-1)
        self.assertEqual(post(-(1<<23), rnd=True), 0)
        self.assertEqual(reverse_address(3, 0), 17)
        self.assertEqual(reverse_address(3, 7), 2049)

    def test_special_functions(self):
        # Powers of two have exact normalization. RECIP's leading mantissa
        # is clipped to 14 one-bits by this revision of the table.
        with Simulation(assemble("nop")) as sim:
            for op, x, exponent, mantissa, corrected in [
                    ("sqrt", 4, 1, 1<<14, 2<<14),
                    ("exp", 2<<12, 2, 1<<14, 4<<14),
                    ("log2", 16, 4, 0, 4<<14),
                    ("recip", 1<<16, 32, 16383, 16383<<32)]:
                with self.subTest(op=op):
                    inst = [f"{op} r2,r0:r1", f"{op} acr1,r0:r1",
                            f"{op} r3,acr0", f"{op} acr2,acr0", "ledl r4,acr0"]
                    src = [f".reg r1,{x}", "movel acr0,r1.l", *inst]
                    sim.reset(assemble("\nnop\nnop\nnop\nnop\n".join(src)))
                    list(sim.run(100))
                    self.assertTrue(sim.reason)
                    regs = sim.frame.values
                    self.assertEqual(regs[2:4], (f"{exponent << 18 | mantissa:06X}",)*2)
                    self.assertEqual(regs[33:35], (f"{corrected:014X}",)*2)
                    self.assertEqual(int(regs[4],16), x.bit_length()-1)

    def test_multiply_modes(self):
        # Check all 56 bits, including the guard byte, after each write.
        src = [".reg r1,-17", ".reg r2,-9"]
        expected = []
        for mode in ("ss", "su", "us", "uu"):
            for code in range(16):
                src.extend([f"mul.{mode}.s{code} acr0,r1,r2"] + ["nop"]*6)
                expected.append(multiply(-17, -9, mode, code) % (1<<56))
        with Simulation(assemble("\n".join(src))) as sim:
            frames = [sim.frame, *sim.run(600)]
            self.assertTrue(sim.reason)
            for index, value in enumerate(expected):
                with self.subTest(instruction=src[2+index*7]):
                    self.assertEqual(int(frames[index*7+6].values[32],16), value)

    def test_port_exceptions(self):
        def row(cycle, en=0, unknown=-1):
            fields = [str(cycle)] + ["0"]*63 + [f"{en:02b}"]
            if en:
                fields += ["0", "0000", "0"*24]
            for j in range(7, 11):
                fields[j] = ("X" if j == unknown else "0")*24
            return " ".join(fields)
        self.assertEqual(compare_known([row(0, 0, 7)], [row(0)]), (64, 1))
        for bank in range(2):
            en = 1 << bank
            with self.assertRaisesRegex(RuntimeError, "有效访问"):
                compare_known([row(0, en, 7+bank)], [row(0, en)])
            with self.assertRaisesRegex(RuntimeError, "有效访问"):
                compare_known([row(0, en), row(1, 0, 9+bank)], [row(0, en), row(1)])
        with self.assertRaises(RuntimeError):
            compare_known([row(0, 0, 7).replace("XX", "01", 1)], [row(0)])

    def test_examples_and_agu(self):
        cases = {p.stem: p.read_text("utf-8-sig") for p in sorted((ROOT/"examples").glob("0*.asm"))}
        cases.update({
            "modulo": "set ar0,10\nset stp0,2\nset btm0,10\nset top0,13\nset r1,21\n"
                      "st dm0(ar0++%),r1\nst dm0(ar0++%),r1",
            "bitrev": "set ar0,3\nset stp0,2\nset r3,123\nst dm0(ar0++br),r3",
            "conv": ".dm0 0,-3\n.dm1 0,8\nset stp0,1\nset stp1,1\nnop\nconv acr0,dm0(ar0++),dm1(ar1++)",
        })
        with Simulation(assemble("nop")) as sim:
            for case, source in cases.items():
                with self.subTest(case=case):
                    ref = Reference().run(source)
                    sim.reset(assemble(source))
                    frames = [sim.frame, *sim.run(250)]
                    self.assertTrue(sim.reason)
                    self.assertEqual([f.pc for f in frames if not f.bubble and f.pc <= sim.end], ref.pcs)
                    regs = dict(zip(NAMES, sim.frame.values))
                    for i, value in enumerate(ref.r):
                        self.assertEqual(regs[f"R{i}"], f"{value:06X}", f"R{i}")
                    for i, value in enumerate(ref.acr):
                        self.assertEqual(regs[f"ACR{i}"], f"{value % (1<<56):014X}", f"ACR{i}")
                    for reg, value in ref.sr.items():
                        self.assertEqual(regs[reg.upper()], f"{value:04X}", reg)
                    for actual, expected in zip(sim.dm, ref.dm):
                        self.assertEqual(actual, {a:f"{v:06X}" for a,v in expected.items()})

    def test_step_register_latency(self):
        with Simulation(assemble("nop"), "compare") as sim:
            for op in ("conv acr0,dm0(ar0++),dm1(ar1++)", "dblld r1,dm0(ar0++),r2,dm1(ar1++)"):
                for gap in range(7):
                    src = "set stp0,1\nset stp1,1\n" + "nop\n"*gap + op
                    sim.reset(assemble(src))
                    list(sim.run(30))
                    self.assertTrue(sim.reason)
                    self.assertEqual(sim.frame.values[36:38], ("0001" if gap else "0000",)*2)
                    self.assertFalse(sim.program.padding)
                    self.assertEqual(bool(sim.pipeline_risks), gap == 0)
