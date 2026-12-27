"""Exercise the acceptance command and deliberately fail individual checks."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim.acceptance import Audit, Mismatch, expectation, parse_case
from sim.assembler import assemble
from sim.debugger import DebugSession
from sim.engine import ASLEEP, Simulation, TOOLS
from sim.verify_acceptance import EXAMPLES, main, save_report


def config(**kwargs):
    return parse_case(json.dumps(dict(program="local.asm", reference="手算", **kwargs)))


class CaseFormat(unittest.TestCase):
    def test_no_ambiguous_or_silent_checks(self):
        for fields in ({}, {"final": {}}, {"final": {"R32": 0}}, {"final": {"R0": True}},
                       {"final": {"R1": 1 << 24}}, {"final": {"SP": -32769}},
                       {"final": {"DM0[65536]": 0}}, {"writes": {"FL0": []}},
                       {"writes": {"DM1": [[-1, 1]]}}, {"writes": {"DM1": [1]}},
                       {"checkpoints": {"0": {}}}, {"checkpoints": {"-1": {"R0": 0}}},
                       {"cycles": 5, "checkpoints": {"6": {"R0": 0}}},
                       {"writes": {"R0": [{"value": 1, "tolerance_lsb": -1}]}},
                       {"x_dm": 0, "final": {"R0": 0}}, {"final": {"R0": 0}, "typo": 1}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                config(**fields)
        with self.assertRaisesRegex(ValueError, "重复"):
            parse_case('{"final":{"R0":1,"R0":2}}')

    def test_raw_words_are_normalized_at_their_actual_width(self):
        self.assertEqual(expectation("0xFFff", 16), (-1, 0))
        self.assertEqual(expectation(0x800000, 24), (-8388608, 0))
        self.assertEqual(expectation({"value": -3, "tolerance_lsb": 1}, 56), (-3, 1))

    def test_report_never_replaces_assembly_or_case(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            for source in ("set r0,1", '{"program":"input.asm"}'):
                path.write_text(source, "utf8")
                with self.assertRaises(ValueError):
                    save_report(path, {})
                self.assertEqual(path.read_text("utf8"), source)

    def test_built_in_suite(self):
        with redirect_stdout(StringIO()) as output:
            code = main([])
        self.assertEqual(code, 0, output.getvalue())
        self.assertGreaterEqual(output.getvalue().count("PASS  "), 8)

    def test_hazards_fail_against_the_algorithm_instead_of_being_repaired(self):
        cases = EXAMPLES.parent / "diagnostics"
        with TemporaryDirectory(dir=TOOLS, prefix="asip-case-") as tmp:
            report = Path(tmp) / "diagnostics.json"
            with redirect_stdout(StringIO()):
                code = main([str(cases/"fir_q12.json"), str(cases/"writeback_hazard.json"),
                             "--report", str(report)])
            self.assertEqual(code, 1)
            rows = json.loads(report.read_text("utf8"))["cases"]
            self.assertEqual([r["outcome"] for r in rows], ["FAIL", "FAIL"])
            self.assertEqual([r["padding"] for r in rows], [{}, {}])
            self.assertEqual([r["pipeline_risks"][0]["code"] for r in rows], ["MOVE-ST", "P6-DUAL"])
            self.assertEqual([(r["failure"]["cycle"], r["failure"]["line"], r["checks"][-1]["actual"])
                              for r in rows], [(17, 18, 0), (10, 15, 23)])

    def test_dsp_streams_and_final_values(self):
        with TemporaryDirectory(dir=TOOLS, prefix="asip-case-") as tmp:
            path = Path(tmp) / "dsp.json"
            with redirect_stdout(StringIO()) as output:
                code = main([str(EXAMPLES / "step.json"), "--dsp", "--report", str(path)])
            self.assertEqual(code, 0, output.getvalue())
            result = json.loads(path.read_text("utf8"))
            self.assertEqual(result["passed"], 8)
            self.assertEqual([row["startup_cycles"] for row in result["cases"]], [6]*8)
            self.assertIn("generator_sha256", result["environment"])
            rows = [r for r in result["cases"] if "generator" in r]
            self.assertEqual(len(rows), 7)
            self.assertEqual(sum(r["write_counts"]["DM1"] for r in rows), 376)
            self.assertEqual(sum(len(r["checks"]) for r in rows), 752)

    def test_cli_fails_one_case_and_still_runs_the_next(self):
        with TemporaryDirectory(dir=TOOLS, prefix="asip-case-") as tmp:
            root = Path(tmp)
            (root / "test.asm").write_text("set r0,1", "utf8")
            case, report = root / "test.json", root / "result.json"
            case.write_text(json.dumps(dict(program="test.asm", reference="1", final={"R0": 0})), "utf8")
            with redirect_stdout(StringIO()):
                code = main([str(case), str(EXAMPLES / "step.json"), "--report", str(report)])
            self.assertEqual(code, 1)
            result = json.loads(report.read_text("utf8"))
            self.assertEqual(result["passed"], 1)
            self.assertEqual([r["outcome"] for r in result["cases"]], ["FAIL", "PASS"])
            self.assertEqual(result["cases"][0]["failure"]["line"], 1)
            self.assertIn("simulator_sha256", result["environment"])
            case.write_text("{}", "utf8")
            with redirect_stdout(StringIO()):
                self.assertEqual(main([str(case), "--report", str(report)]), 2)
            self.assertEqual(json.loads(report.read_text("utf8"))["cases"][0]["outcome"], "ERROR")


class RealAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        program = assemble("nop")
        cls.sim = Simulation(program, "compare", True)
        cls.addClassCleanup(cls.sim.close)
        cls.debug = DebugSession(program, "macro", True)
        cls.addClassCleanup(cls.debug.close)

    def audit(self, source, **fields):
        program = assemble(source)
        self.sim.reset(program)
        self.debug.reset(program)
        self.report = {}
        Audit(config(x_dm=True, **fields), program, self.report).run(self.sim, self.debug)

    def test_first_bad_write_even_if_final_is_correct(self):
        source = ".reg r1,3\nrep 1,r1\naddn r2,r2,1"
        with self.assertRaisesRegex(Mismatch, "CLK 6 · PC 0001 · 第 3 行"):
            self.audit(source, writes={"R2": [1, 99, 3]}, final={"R2": 3})
        self.assertEqual(self.report["failure"]["decode_cycle"], 2)
        self.assertEqual(self.report["checks"][-1]["actual"], 2)
        self.assertEqual(self.report["write_counts"]["R2"], 2)

    def test_stage_mismatch_fails_even_when_registers_are_correct(self):
        read = self.debug.stages

        def wrong_stage():
            slots = list(read())
            if self.debug.frame.cycle == 2:
                slots[2] = replace(slots[2], decoded_at=0)
            return tuple(slots)

        with patch.object(self.debug, "stages", wrong_stage), self.assertRaisesRegex(Mismatch, "P3.*CLK 1"):
            self.audit("set r2,1\nnop", final={"R2": 1})

    def test_store_address_and_register_origin_are_distinct(self):
        source = (EXAMPLES.parent / "step.asm").read_text("utf8")
        with self.assertRaisesRegex(Mismatch, "CLK 5 · PC 0003 · 第 7 行.*写地址"):
            self.audit(source, writes={"DM1": [[9, 15]]})
        with self.assertRaisesRegex(Mismatch, "CLK 6 · PC 0002 · 第 4 行.*R2"):
            self.audit(source, checkpoints={"6": {"R2": 16}})
        self.assertEqual([item["pc"] for item in self.report["failure"]["context"]], [1, 2, 3])

    def test_extra_same_value_and_missing_predicated_writes(self):
        with self.assertRaisesRegex(Mismatch, "多出"):
            self.audit("set r0,0", writes={"R0": []})
        with self.assertRaisesRegex(Mismatch, "实际 0 次"):
            self.audit("add.eq r1,r0,r0", writes={"R1": [0]})

    def test_tolerance_unknown_and_signed_boundary(self):
        self.audit("set r0,-3", final={"R0": {"value": -2, "tolerance_lsb": 1}})
        self.assertEqual(self.report["checks"][0]["error_lsb"], -1)
        with self.assertRaisesRegex(Mismatch, "XXXXXX"):
            self.audit("ld r0,dm1(8)", final={"R0": {"value": 0, "tolerance_lsb": 10}})
        with self.assertRaisesRegex(Mismatch, "8388607"):
            self.audit(".reg r0,8388607\nnop", final={"R0": {"value": -8388608, "tolerance_lsb": 1}})

    def test_end_conditions_and_unreached_checkpoint(self):
        self.audit("sleep", stop="sleep", final={"R0": 0})
        self.assertEqual(self.report["status"], ASLEEP)
        for source, opts, expected in (("sleep", {}, "实际 SLEEP"), ("nop", {"limit": 1}, "周期上限"),
                                       ("nop", {"checkpoints": {"60": {"R0": 0}}}, "未到达"),
                                       ("nop", {"cycles": 1}, "仍在运行"), ("nop", {"cycles": 20}, "提前")):
            with self.subTest(opts=opts), self.assertRaisesRegex(Mismatch, expected):
                self.audit(source, final={"R0": 0}, **opts)

    def test_bad_preview_is_reported_when_the_write_becomes_visible(self):
        preview = self.debug.preview

        def wrong_value():
            view = preview()
            if view and view.results:
                return replace(view, results=(replace(view.results[0], value="00000A"),))
            return view

        with patch.object(self.debug, "preview", side_effect=wrong_value):
            with self.assertRaisesRegex(Mismatch, "CLK 4 · PC 0000 · 第 1 行.*预览 00000A"):
                self.audit("set r0,1", final={"R0": 1})

    def test_missing_port_preview_must_show_the_actual_register_value(self):
        source = (EXAMPLES.parent / "writeback_hazard.asm").read_text("utf8")
        preview = self.debug.preview

        def wrong_retained_value():
            view = preview()
            if view and view.missing:
                return replace(view, missing=(replace(view.missing[0], value="00002C"),))
            return view

        with patch.object(self.debug, "preview", side_effect=wrong_retained_value):
            with self.assertRaisesRegex(Mismatch, "CLK 10 · PC 0006 · 第 15 行.*R5 未写回时预览 00002C，实际 000017"):
                self.audit(source, final={"R5": 23})

    def test_wrong_mode_values_and_pc_are_detected(self):
        panels = self.debug.panels

        def wrong_panel(instruction=False):
            panel = panels(instruction)
            if instruction:
                return replace(panel, values=self.debug.frame.values)
            return panel

        with patch.object(self.debug, "panels", side_effect=wrong_panel):
            with self.assertRaisesRegex(Mismatch, "CLK 4 · PC 0000 · 第 1 行.*R0 指令级面板 000000"):
                self.audit("set r0,1", final={"R0": 1})
        with patch.object(self.debug, "next_source", return_value=None):
            with self.assertRaisesRegex(Mismatch, "CLK 0 · PC 0000 .*PC 箭头"):
                self.audit("set r0,1", final={"R0": 1})

    def test_preview_cannot_publish_memory_early(self):
        preview = self.debug.preview

        def leak():
            view = preview()
            self.debug.dm[1][8] = "000001"
            return view

        with patch.object(self.debug, "preview", side_effect=leak):
            with self.assertRaisesRegex(Mismatch, "CLK 0 .*预览改变了可见帧"):
                self.audit("set r0,1\nst dm1(8),r0", final={"R0": 1})
