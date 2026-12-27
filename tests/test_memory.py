"""55 nm integration checks and repeatable memory differential tests."""
from dataclasses import replace
import os
import random
import re
import subprocess
import unittest

from sim.assembler import assemble, ROOT, VCS
from sim.engine import CELL_LIB, HIDDEN, Simulation, compare_frames, environment, executable


class MemoryIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = Simulation(assemble("nop"), "compare")
        cls.addClassCleanup(cls.sim.close)

    def execute(self, src):
        program = assemble(src)
        first = self.sim.reset(program)
        frames = [first, *self.sim.run(2000)]
        self.assertTrue(self.sim.reason)
        for prev, curr in zip(frames, frames[1:]):
            self.assertEqual(curr.pipeline.pc_reg, prev.fetch, curr.cycle)
            self.assertEqual(curr.pipeline.pm_latch, prev.fetch, curr.cycle)
            self.assertEqual(curr.pc, prev.pipeline.pm_latch, curr.cycle)
        for frame in frames:
            addr = frame.pm_address
            # Independently check both sides against the original PM image.
            expected = program.words.get(addr, 0x81000000 if addr < 1408 else 0)
            self.assertEqual(frame.ports[0], f"{expected:08X}", frame.cycle)
            self.assertEqual(frame.word, "81000000" if frame.bubble else frame.ports[0])
        return frames

    def test_library_instances(self):
        # Verify what was actually elaborated, rather than counting RTL comments.
        vvp = (self.sim.work / "core.vvp").read_text("utf8", errors="replace")
        types = re.findall(r'\.scope module,\s*"[^"]+"\s+"([^"]+)"', vvp)
        self.assertEqual(types.count("HVT_CLKLANQHDV2"), 8)
        self.assertEqual(types.count("S55NLLG1PH_X64Y2D32"), 11)
        self.assertEqual(types.count("S55NLLG1PH_X64Y4D24"), 12)
        self.assertIn("scc55nll_hd_hvt.v", vvp)
        self.assertIn("udp_tlat", vvp)

    def test_clock_gate_waveform(self):
        binary = os.path.relpath(self.sim.work / "gate.vvp", VCS).replace("\\", "/")
        def run(*cmd):
            result = subprocess.run(cmd, cwd=VCS, env=environment(), creationflags=HIDDEN,
                                    capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout
        run(executable("iverilog"), "-g2005", "-gno-specify", "-s", "check_gate",
            "-o", binary, CELL_LIB, "../rtl/digital/asip/core/clk_gated.v", "../../tests/clock_gate.v")
        self.assertIn(b"gate pass", run(executable("vvp"), "-n", binary))

    def test_examples(self):
        counts = []
        for path in sorted((ROOT / "examples").glob("0*.asm")):
            frames = self.execute(path.read_text("utf-8-sig"))
            counts.append(frames[-1].cycle)
        self.assertEqual(counts, [44, 21, 27, 14, 19])

    def test_bank_edges_and_hole(self):
        frames = self.execute("""
.dm0 0xff,0x123456,0xabcdef
.dm1 0x5ff,0x359009
ld r1,dm0(0xff)
ld r2,dm0(0x100)
ld r3,dm1(0x5ff)
ld r4,dm1(0x600)
st dm0(0x100),r1
st dm1(0x600),r3
ld r5,dm0(0x100)
ld r6,dm1(0x600)
ld r7,dm0(0x5ff)
st dm0(0x800),r3
ld r8,dm0(0x800)
ld r9,dm0(0xff)
""")
        self.assertEqual(frames[-1].values[1:10], (
            "123456", "ABCDEF", "359009", "000000", "123456",
            "000000", "000000", "359009", "123456"))
        self.assertEqual(frames[6].ports[1], "123456")  # new data at Q on write
        self.assertEqual(frames[7].ports[3], "123456")  # registered Q one edge later
        self.assertEqual(self.sim.read_dm(1, 0x600), "000000")

    def test_pm_last_word_and_address_wrap(self):
        frames = self.execute("jmp 0x0804\n.org 4\njmp 0x57f\n.org 0x57f\nset r20,42")
        self.assertTrue(any(f.pc == 0x804 and not f.bubble for f in frames))
        self.assertEqual(frames[-1].values[20], "00002A")
        self.assertEqual(frames[-1].ports[0], "00000000")
        self.assertIn("未实装", self.sim.reason)

    def test_zero_instruction_overwrites_r0(self):
        frames = self.execute("set ar0,42\njmp 0x57f\n.org 0x57f\nnop")
        first = next(f for f in frames if f.pc == 0x580)
        self.assertEqual(first.word, "00000000")
        self.assertEqual(first.values[0], "000000")
        self.assertEqual(frames[-1].values[0], "00002A")

    def test_seeded_memory_stream(self):
        # One program spanning all PM banks. The oracle uses source operands,
        # independent of the assembler and both Verilog RAM implementations.
        rng = random.Random(5501)
        src, expected, contents = [], [], {}
        for r in range(1, 16):
            src.append(f".reg r{r}, {r*0x10203}")
        for i in range(64):
            for b in (0, 1):
                for bank in range(6):
                    address = bank*256 + rng.choice([0, 255, rng.randrange(256)])
                    r = rng.randint(1, 15)
                    value = f"{r*0x10203:06X}"
                    src.append(f"st dm{b}({address}),r{r}")
                    expected.append((b, address, True, value))
                    contents[b, address] = value
                    if i % 5:
                        a = rng.choice((address, bank*256, bank*256+255))
                        src.append(f"ld r16,dm{b}({a})")
                        expected.append((b, a, False, contents.get((b, a), "000000")))
        frames = self.execute("\n".join(src))
        self.assertEqual(len(expected), 1380)
        self.assertEqual([e for f in frames for e in f.accesses], expected)
        self.assertEqual({f.pc >> 7 for f in frames}, set(range(11)))
        for (b, address), value in contents.items():
            self.assertEqual(self.sim.read_dm(b, address), value)

    def test_unknown_data(self):
        with Simulation(assemble("ld r3,dm1(0)\nld r4,dm1(0x600)"), "compare", x_dm=True) as sim:
            frames = list(sim.run(30))
            self.assertTrue(sim.reason)
            self.assertEqual(frames[-1].values[3:5], ("XXXXXX", "000000"))
            self.assertEqual(sim.read_dm(0, 1), "XXXXXX")

    def test_sleep_allows_pending_writeback(self):
        frames = self.execute("set r1,7\nsleep\nset r2,2")
        self.assertTrue(frames[2].sleep)
        self.assertEqual([f.ports[5] for f in frames], list("11110"))
        self.assertEqual(frames[-1].values[1:3], ("000007", "000000"))
        self.assertIn("SLEEP", self.sim.reason)

    def test_mismatch_diagnostics(self):
        f = self.sim.reset(assemble("nop"))
        bad = replace(f, ports=(f.ports[0], "123456", *f.ports[2:]))
        with self.assertRaisesRegex(RuntimeError, "CLK 0.*DM0_Q"):
            compare_frames(f, bad)
        self.sim.dm[1][0x200] = "000001"
        with self.assertRaisesRegex(RuntimeError, r"DM1\[0200\]"):
            self.sim.verify_dm()

