"""Batch dsp_top captures must align at CLK 0 and match every field."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest

from sim.assembler import assemble
from sim.engine import Simulation, TOOLS
from sim.verify_top import CASES, compare_trace, verify


class TopComparison(unittest.TestCase):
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
