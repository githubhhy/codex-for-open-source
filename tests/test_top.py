"""Batch dsp_top captures must align at CLK 0 and match every field."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest

from sim.assembler import ROOT, assemble
from sim.engine import Simulation, TOOLS
from sim.verify_top import CASES, compare_trace, compile_top, reference_trace, verify


class TopComparison(unittest.TestCase):
    def test_reset_through_first_decode_against_dsp_top(self):
        program = assemble(".reg r3,0x23\nset r0,1\nadd r2,r0,r3")
        TOOLS.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-reset-") as tmp:
            work = Path(tmp)
            command = compile_top(work, "icarus")
            running = reference_trace(work, [*command, "+startup"], program, 6)
            boot = (work / "startup.trace").read_text("ascii").upper().splitlines()
            self.assertEqual(len(boot), 6)
            with Simulation(program, "compare", startup=True) as sim:
                for line in boot:
                    f = sim.frame
                    p = f.pipeline
                    self.assertEqual(line.split(), [
                        str(int(f.startup.reset_n)), str(f.startup.state),
                        f"{f.fetch:04X}", f"{p.pc_reg:04X}", f"{p.pm_latch:04X}",
                        f"{f.pc:04X}", f.word, f.ports[0], f.values[3]], f.cycle)
                    sim.step()
                compare_trace([sim.frame, *sim.run(6)], running)

    def test_source_order_and_unhidden_hazards(self):
        # Keep the five legacy export/replay captures stable. Compare these
        # programs against a fresh dsp_top instance, including the failing runs.
        cases = (("fir_q12", 26), ("fir_q12_ordered", 27),
                 ("writeback_hazard", 19), ("writeback_ordered", 19),
                 ("02_dot_product", 20))
        TOOLS.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-source-") as tmp:
            work = Path(tmp)
            command = compile_top(work, "icarus")
            with Simulation(assemble("nop"), "compare") as sim:
                for name, cycles in cases:
                    with self.subTest(name=name):
                        source = (ROOT / "examples" / (name + ".asm")).read_text("utf-8-sig")
                        if name == "02_dot_product":
                            # Delete the one hand-written NOP in memory only.
                            source = "\n".join(line for line in source.splitlines()
                                               if not line.strip().startswith("nop"))
                        program = assemble(source)
                        self.assertFalse(program.padding)
                        sim.reset(program)
                        frames = [sim.frame, *sim.run(cycles)]
                        self.assertTrue(sim.reason)
                        self.assertEqual(sim.frame.cycle, cycles)
                        compare_trace(frames, reference_trace(work, command, program, cycles))
                        sim.verify_dm()
                        if name == "02_dot_product":
                            self.assertIn((1, 8, True, "000000"), frames[14].accesses)
                            self.assertEqual(frames[16].values[3], "00007A")

    def test_export_replay_and_first_difference(self):
        TOOLS.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-check-") as tmp:
            out = Path(tmp) / "capture"
            with redirect_stdout(io.StringIO()):
                verify(export=out)
                verify(replay=out)
            for case, cycles in CASES.items():
                rows = (out / (case + ".trace")).read_text("ascii").splitlines()
                self.assertEqual(len(rows), cycles+1)
                self.assertEqual(rows[0].split()[:3], ["0", "0002", "0000"])

            # Corrupt IR in two consecutive rows. Report only the first mismatch.
            path = out / "01_sum.trace"
            rows = path.read_text("ascii").splitlines()
            for i in (4, 5):
                fields = rows[i].split()
                fields[5] = "DEADBEEF"
                rows[i] = " ".join(fields)
            path.write_text("\n".join(rows), "ascii")
            with self.assertRaisesRegex(RuntimeError, "01_sum.*CLK 4.*IR.*DEADBEEF") as err:
                verify(replay=out)
            self.assertIn("CLK 2 · bridge", str(err.exception))
            self.assertIn("CLK 6 · bridge", str(err.exception))

    def test_invalid_capture(self):
        with Simulation(assemble("nop")) as sim:
            with self.assertRaisesRegex(RuntimeError, "长度不一致"):
                compare_trace([sim.frame], [])
            with self.assertRaisesRegex(RuntimeError, "CLK 0.*FETCH"):
                compare_trace([sim.frame], ["0"])
