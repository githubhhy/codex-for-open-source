"""End-to-end interrupt checks and negative tests for the trace validator."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import asip
from sim.verify_interrupts import (TOOLS, capture, cases, check, compare,
                                   compile_top, program)
from sim.assembler import ROOT, assemble
from sim.interrupts import Pulse, activity, capture_pins, diagnose, pin_masks, simulate
from sim import verify_irq_bursts as bursts
from sim.verify_irq_guard import check_guard
from sim.verify_irq_protocol import variants
from sim.verify_irq_diagnostics import verify


class InterruptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        TOOLS.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=TOOLS, prefix="asip-check-irq-")
        cls.addClassCleanup(tmp.cleanup)
        cls.work = Path(tmp.name)
        cls.cmd = compile_top(cls.work, "icarus")

    def test_all_pin_scenarios(self):
        counts = Counter()
        for case in cases():
            with self.subTest(name=case.name):
                image = program(case)
                frames = capture(self.work, self.cmd, case, image)
                row = check(case, image, frames)
                counts[row["status"]] += 1
                if row["status"] == "HAZARD":
                    self.assertEqual((row["ideal_r6"], row["actual_r6"]), (528, 529))
        self.assertEqual(counts, dict(PASS=39, RET_CONTROL=1, WAKE_ONLY=4, HAZARD=4))

    def test_detect_bad_wake_stack_clear_resume_and_writeback(self):
        case = next(c for c in cases() if c.name == "edge_sleep_0")
        image = program(case)
        frames = capture(self.work, self.cmd, case, image)
        check(case, image, frames)
        for t, change in [(20, dict(edge=1)), (28, dict(vector=19)), (30, dict(data=0x89)),
                          (35, dict(addr=0x101)), (36, dict(clear=0)), (37, dict(busy=1)),
                          (38, dict(pc=0x89)), (42, dict(r6=7))]:
            with self.subTest(t=t):
                bad = frames.copy()
                bad[t] = frames[t]._replace(**change)
                with self.assertRaisesRegex(RuntimeError, f"CLK {t} "):
                    compare(case, frames, bad)
                with self.assertRaisesRegex(RuntimeError, "R6" if t == 42 else f"CLK {t} "):
                    check(case, image, bad)

    def test_firmware_edge_select_preserves_priority(self):
        # Keep an unrelated priority bit set. Use the same PM layout and pulse
        # timing for the level control and the one-bit firmware change.
        for case in cases():
            if case.status != "HAZARD":
                continue
            pin = case.pulses[0][0]
            for edge in (False, True):
                with self.subTest(name=case.name, edge=edge):
                    image = program(case)
                    setup = assemble("jmp 96\n.org 96\nset int_priority,0x100\njmp 128")
                    image.words.update(setup.words)
                    self.assertEqual(image.words[129], assemble("set int_priority,0").words[0])
                    op = f"setb int_priority,{2*pin}" if edge else "nop"
                    image.words[129] = assemble(op).words[0]
                    frames = capture(self.work, self.cmd, case, image)
                    end = frames[-1]
                    self.assertEqual(end.priority, 0x100 | (1 << (2*pin) if edge else 0))
                    self.assertEqual((end.r0, end.r1), (int(edge and pin == 0), int(edge and pin == 1)))
                    self.assertEqual((end.r6, end.r7, end.sp), (528 if edge else 529, 77, case.sp))
                    if edge:
                        deltas = [b.r6-a.r6 for a, b in zip(frames, frames[1:]) if a.r6 != b.r6]
                        self.assertEqual(deltas, list(range(1, 33)))

    def test_repeated_levels_and_edges(self):
        names = {"level_sleep_0_w12", "level_sleep_0_w13", "level_sleep_0_w14",
                 "level_run_1_w21", "level_run_1_w22", "edge_run_0_n2_g12",
                 "edge_sleep_1_n2_g1", "edge_sleep_1_n2_g6", "edge_sleep_1_n2_g7",
                 "edge_run_2_n3_g11", "edge_sleep_3_n3_g12", "edge_run_4_n2_g9",
                 "edge_sleep_5_n3_g13"}
        for case in bursts.trials():
            if case.name not in names:
                continue
            names.remove(case.name)
            with self.subTest(case=case.name):
                frames = capture(self.work, self.cmd, case, program(case))
                bursts.check(case, frames)
        self.assertFalse(names)

    def test_vector_miss_and_window_boundaries(self):
        image = assemble((ROOT/"examples/irq_burst.asm").read_text("utf8"))
        frames = capture_pins(self.work, self.cmd, image, [Pulse(0, 22, 24)], 100)
        self.assertEqual([(i.code, i.clk, i.vector) for i in diagnose(frames)],
                         [("VECTOR_MISS", 50, 3)])
        self.assertEqual((frames[50].fetch, frames[-1].sp, frames[-1].r6), (0x8c, 0x101, 525))
        summary = activity(frames)
        self.assertEqual(summary["pins"]["INT0"],
                         dict(starts=[22], acks=3, pushes=3, vector_fetches=2, returns=2))
        self.assertEqual([r["clear"] for r in summary["responses"]], [36, 46, None])
        self.assertTrue(summary["window_open"])
        # A normal stack access without the preceding handshake is not an interrupt.
        frames[48] = frames[48]._replace(ack=0, req=0)
        frames[49] = frames[49]._replace(ack=0)
        self.assertEqual(diagnose(frames), [])
        single = capture_pins(self.work, self.cmd, image, [Pulse(1, 22, 1)], 60)
        for t in (22, 23, 24, 25, 28, 30, 35, 36, 37):
            self.assertTrue(activity(single[:t+1])["window_open"], t)
        self.assertFalse(activity(single[:39])["window_open"])
        self.assertEqual(activity(single)["notes"], [])

    def test_guard_burst_regression(self):
        counts = Counter()
        for case in bursts.trials():
            risk = bursts.expected(case)[1]
            if not risk and case.name not in ("level_run_0_w12", "edge_sleep_1_n2_g6",
                                               "edge_run_5_n3_g16", "edge_sleep_3_n3_g13"):
                continue
            with self.subTest(name=case.name):
                pulses = tuple(Pulse(*p) for p in case.pulses)
                image = program(case)
                raw, guarded = [capture_pins(self.work, self.cmd, image, pulses, 150, guard=mode)
                                for mode in (False, True)]
                row = check_guard(case, raw, guarded)
                counts[row["risk"]] += 1
                if not row["deferred"]:
                    self.assertEqual(raw, guarded)
        self.assertEqual(counts, {"VECTOR_MISS": 40, "SHORT_ACK": 8, "": 4})

    def test_guard_independent_firmware(self):
        def run(case, image, pulses, guard):
            return capture_pins(self.work, self.cmd, image, pulses, 260, guard=guard)

        rows = list(variants(run, seed=8675309))
        self.assertEqual(Counter(row["case"].rsplit("_", 1)[-1] for row in rows),
                         dict(train=36, drop=12, during=12, held=12))

    def test_guard_preserves_accepted_request_but_not_wake_only(self):
        image = assemble((ROOT/"examples/irq_sleep.asm").read_text("utf8"))
        for width in (1, 2, 3, 4):
            raw, frames = [capture_pins(self.work, self.cmd, image, [Pulse(0, 22, width)], 100, guard=g)
                           for g in (False, True)]
            if width != 3:
                self.assertEqual(raw, frames)
                continue
            self.assertEqual([i.code for i in diagnose(raw)], ["SHORT_ACK"])
            self.assertEqual(diagnose(frames), [])
            self.assertEqual(activity(frames)["retained"], [28])
            self.assertEqual(activity(frames)["buffered_pushes"], [30])
            self.assertEqual((frames[-1].r0, frames[-1].r6, frames[-1].sp), (1, 528, 0xff))
            self.assertTrue(activity(frames[:34])["window_open"])
            self.assertFalse(activity(frames)["window_open"])

    def test_nested_pairs_and_masked_input(self):
        for case in cases():
            if case.name not in ("preemption", "source_mask", "global_mask"):
                continue
            summary = activity(capture(self.work, self.cmd, case, program(case)))
            self.assertFalse(summary["window_open"])
            self.assertEqual([r["clear"] for r in summary["responses"]],
                             [54, 44] if case.nested else [])


class SimulatorDiagnostics(unittest.TestCase):
    def test_guard_cli_same_pins_and_original_kept(self):
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            output = Path(tmp) / "guard.json"
            argv = ["asip.py", str(ROOT/"examples/irq_burst.asm"), "--irq", "INT0@22x24",
                    "--limit", "120", "--irq-guard", "--trace", "--json", str(output)]
            with patch("sys.argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(asip.run(), 0)
            result = json.loads(output.read_text("utf8"))
            raw, guarded = result["original"], result["guarded"]
            self.assertEqual(result["selected"], "guarded")
            self.assertIsNone(result["replay"])
            self.assertEqual(raw["issues"][0]["code"], "VECTOR_MISS")
            self.assertEqual(raw["last_frame"]["r6"], 525)
            self.assertEqual([f["pins"] for f in raw["trace"]], [f["pins"] for f in guarded["trace"]])
            self.assertEqual(guarded["issues"], [])
            self.assertEqual(guarded["activity"]["deferred"], [37, 48])
            self.assertEqual(guarded["activity"]["buffered_pushes"], [52])
            self.assertEqual([r["clear"] for r in guarded["activity"]["responses"]], [36, 47, 58])
            self.assertEqual([guarded["last_frame"][k] for k in ("r0", "r6", "r7", "sp")],
                             [3, 528, 77, 256])
            argv[5] = "53"  # The final buffered service has busy=0 but has not returned.
            with patch("sys.argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(asip.run(), 2)

    def test_guard_rejects_ambiguous_inputs(self):
        with self.assertRaises(ValueError):
            simulate(None, [Pulse(0, 1, 2), Pulse(1, 2, 1)], 10, guard=True)
        with self.assertRaises(ValueError):
            simulate(None, [Pulse(0, 1, 2)], 10, guard=True, replay=True)
        for opts in (["--irq-guard"], ["--irq-guard", "--irq-replay", "--irq", "0@1x1"]):
            with patch("sys.argv", ["asip.py", *opts]), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    asip.run()
                self.assertEqual(error.exception.code, 2)

    def test_irq_sweep(self):
        rows = verify()
        self.assertEqual(sum(r["frames"] for r in rows), 8691)
        self.assertEqual(Counter(r["risk"] for r in rows),
                         {"": 61, "SHORT_ACK": 20, "SOURCE_CHANGE": 1, "RETI_OVERLAP": 3})
        self.assertEqual(sum(bool(r["replay_pulses"]) for r in rows), 24)

    def test_pulse_validation_and_overlap(self):
        for value in ("INT6@1x1", "0@0x1", "0@1x0", "0@1", "-1@2x3"):
            with self.assertRaises(ValueError):
                Pulse.parse(value)
        with self.assertRaises(ValueError):
            pin_masks([Pulse.parse("INT0@3x2")], 3)
        pulses = [Pulse.parse(x) for x in ("INT0@1x2", "0@2x2", "int5@2x1")]
        self.assertEqual(list(pin_masks(pulses, 3)), [0, 1, 33, 1])

    def test_cli_does_not_replace_bad_result_with_replay(self):
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            output = Path(tmp) / "irq.json"
            argv = ["asip.py", str(ROOT/"examples/irq_sleep.asm"), "--irq", "INT0@22x3",
                    "--limit", "100", "--irq-replay", "--trace", "--json", str(output)]
            err = io.StringIO()
            with patch("sys.argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(asip.run(), 1)
            self.assertIn("SHORT_ACK", err.getvalue())
            data = json.loads(output.read_text("utf8"))
            raw, other = data["original"], data["replay"]
            self.assertEqual((raw["last_frame"]["r6"], other["last_frame"]["r6"]), (529, 528))
            self.assertEqual((raw["pulses"], other["pulses"]), (["INT0@22x3"], ["INT0@22x4"]))
            self.assertEqual((raw["trace"][25]["pins"], other["trace"][25]["pins"]), (0, 1))
            self.assertEqual(raw["issues"][0]["clk"], 28)
            self.assertEqual(other["issues"], [])

    def test_default_uses_exact_pins_for_non_example_program(self):
        image = assemble("set int_en,0x9000\nnop\nnop\npark: jmp park")
        run, other = simulate(image, [Pulse(0, 22, 1)], 50)
        self.assertIsNone(other)
        self.assertEqual([f.clk for f in run.frames if f.pins], [22])
        self.assertEqual([i.code for i in run.issues], ["SHORT_ACK"])
