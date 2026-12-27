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
from sim.assembler import ROOT, assemble, assemble_scheduled
from sim.interrupts import Pulse, activity, capture_pins, diagnose, pin_masks, simulate
from sim import verify_irq_bursts as bursts
from sim import verify_layout as layout
from sim import verify_irq_flow as flow
from sim import verify_irq_latency as latency
from sim import verify_irq_priority as priority
from sim import verify_irq_queue as irq_queue
from sim import verify_irq_resources as resources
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

    def test_computed_irq_layouts(self):
        for case in layout.cases(8675309):
            if case.pin not in (1, 4):
                continue
            with self.subTest(name=case.name):
                image = assemble_scheduled(case.source())
                frames = capture_pins(self.work, self.cmd, image, [Pulse(case.pin, 38, 1)], 100)
                row = layout.check(case, image, frames)
                push = next(f.clk for f in frames if f.dm == 2)
                target = next(f.clk for f in frames if f.pc == row["target"] and not f.bubble)
                for t, change in [(push, dict(data=row["resume"]-1)), (target, dict(pc=row["target"]+1)),
                                  (99, dict(r6=0)), (100, dict(r7=0))]:
                    bad = frames.copy()
                    bad[t] = frames[t]._replace(**change)
                    with self.assertRaises(RuntimeError):
                        layout.check(case, image, bad)

    def test_irq_during_branch_or_repeat(self):
        for kind, size, start in (("jmp", 0, 18), ("jmp", 3, 19), ("rep", 1, 17),
                                  ("rep", 2, 18), ("rep", 3, 20), ("rep", 5, 27)):
            case = flow.Flow(kind, size, True, sp=511, main=383)
            image = case.program()
            pulse = Pulse(0, start, 1)
            with self.subTest(name=case.name):
                base = capture_pins(self.work, self.cmd, image, [], 115)
                raw, guarded = [capture_pins(self.work, self.cmd, image, [pulse], 115, guard=g)
                                for g in (False, True)]
                row = flow.check(case, pulse, base, raw, guarded)
                self.assertEqual(row["original"], "DIFF")
                self.assertTrue(activity(guarded[:start+4])["window_open"])
                for t, change in [(next(f.clk for f in guarded if f.dm and f.addr == 513), dict(data=0)),
                                  (100, dict(r6=0))]:
                    bad = guarded.copy()
                    bad[t] = guarded[t]._replace(**change)
                    with self.assertRaises(RuntimeError):
                        flow.check(case, pulse, base, raw, bad)

    def test_dispatch_example_cli(self):
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            output = Path(tmp) / "dispatch.json"
            argv = ["asip.py", str(ROOT/"examples/irq_dispatch.asm"), "--schedule", "--irq", "INT0@32x1",
                    "--limit", "100", "--json", str(output)]
            with patch("sys.argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(asip.run(), 0)
            data = json.loads(output.read_text("utf8"))
            self.assertEqual(data["schedule"]["added_nops"], 3)
            self.assertEqual([f["data"] for f in data["original"]["dm1"]], [142, 142, 147, 147])
            last = data["original"]["last_frame"]
            self.assertEqual([last[k] for k in ("r0", "r5", "r6", "r7", "sp")], [64, 150, 83, 70, 256])
            argv.remove("--schedule")
            with patch("sys.argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(asip.run(), 0)
            data = json.loads(output.read_text("utf8"))
            self.assertEqual(data["schedule"]["added_nops"], 0)
            last = data["original"]["last_frame"]
            self.assertEqual([last[k] for k in ("r0", "r5", "r6", "r7", "sp")], [1, 149, 20, 14, 256])

    def test_interrupts_during_shared_resource_use(self):
        for kind, phase, start in (("stack", "CALL", 17), ("stack", "RET", 25),
                                   ("butterfly", "BUTTERFLY", 18), ("loop", "REP", 18)):
            p = resources.Program(kind, call=2, ret=1, pin=1, main=311, sp=511, count=25)
            image = assemble_scheduled(p.source())
            with self.subTest(phase=phase):
                base = capture_pins(self.work, self.cmd, image, [], 240)
                trial = next(t for t in p.trials() if t[0] == phase and t[1][0] == start
                             and (kind != "loop" or t[2] == 3))
                pulses = [Pulse(p.pin, t, 1) for t in trial[1]]
                raw, guarded = [capture_pins(self.work, self.cmd, image, pulses, 240, guard=g)
                                for g in (False, True)]
                row = resources.check(p, trial, base, raw, guarded)
                self.assertNotEqual(row["original"], "OK")
                if kind == "loop":
                    stats = activity(guarded[:60])
                    self.assertTrue(stats["window_open"])
                    self.assertEqual(stats["holds"], [dict(start=21, offer=None, clocks=39, reasons=["REP"])])
                broken = guarded.copy()
                t = next(f.clk for f in guarded if f.dm == 2)
                broken[t] = guarded[t]._replace(data=guarded[t].data ^ 1)
                with self.assertRaises(RuntimeError):
                    resources.check(p, trial, base, raw, broken)

    def test_edge_on_last_flag_clear_survives(self):
        for pin in (1, 4):
            p = resources.Program("loop", pin=pin, main=311, sp=511, count=24)
            image = assemble(p.source(3))
            base = capture_pins(self.work, self.cmd, image, [], 240)
            for trial in latency.trials(p, 3):
                if not trial[0].startswith("clear") and trial[0] != "mixed":
                    continue
                with self.subTest(pin=pin, trial=trial):
                    pulses = [Pulse(pin, t, 1) for t in trial[1]]
                    frames = capture_pins(self.work, self.cmd, image, pulses, 240, guard=True)
                    row = latency.check(p, 3, trial, base, frames)
                    self.assertEqual(row["services"], 1 if trial[0] == "clear-1" else 2)
                    timing = activity(frames)["edge_timing"]
                    t = timing[0]["flag_clear"]
                    if trial[0] == "clear+0":
                        self.assertTrue(frames[t].flags & (32 >> pin))
                        self.assertEqual(timing[1]["start"], t-2)
                    self.assertIsNone(activity(frames[:t+1])["edge_timing"])
                    frames[t] = frames[t]._replace(flag_clear=0)
                    self.assertIsNone(activity(frames)["edge_timing"])

    def test_edge_timing_sleep_level_and_mask(self):
        for case in cases():
            if case.name not in ("source_mask", "global_mask", "level_run_1_w4", "edge_sleep_3"):
                continue
            frames = capture(self.work, self.cmd, case, program(case))
            timing = activity(frames)["edge_timing"]
            if case.name == "edge_sleep_3":
                self.assertEqual(timing[0]["latency"], 8)
            else:
                self.assertIsNone(timing)

    def test_main_and_handler_use_separate_call_frames(self):
        text = (ROOT/"examples/irq_dispatch.asm").read_text("utf8")
        image = assemble_scheduled(text.replace("reti", "call helper\nreti\n.org 32\nhelper: addn r0,r0,3\nret"))
        frames = capture_pins(self.work, self.cmd, image, [Pulse(0, 32, 1)], 100)
        self.assertFalse(diagnose(frames))
        self.assertEqual([(f.addr, f.data) for f in frames if f.dm],
                         [(256, 142), (257, 7), (257, 7), (256, 142), (256, 147), (256, 147)])
        self.assertEqual((frames[-1].r0, frames[-1].r6, frames[-1].r7, frames[-1].sp), (67, 83, 70, 256))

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

    def priority_frames(self, case):
        image = priority.program(case.sleep, case.priority)
        frames = capture_pins(self.work, self.cmd, image, case.pulses, 150)
        priority.check(case, image, frames)
        return image, frames

    def test_queue_six_pins_preserves_all_edges(self):
        case = next(c for c in irq_queue.trials() if c.name == "six_sleep")
        image = priority.program(True, case.priority)
        raw = capture_pins(self.work, self.cmd, image, case.pulses, 310)
        frames = capture_pins(self.work, self.cmd, image, case.pulses, 310, queue=True)
        events, _ = irq_queue.check_queue(case, image, raw, frames)
        self.assertEqual([e["pin"] for e in events],
                         [f"INT{pin}" for pin in (1, 3, 5, 0, 2, 4) for _ in range(2)])
        self.assertEqual([e["start"] for e in events], [22, 24]*6)
        self.assertEqual([r["latency"] for r in events[:2]], [8, 26])
        self.assertTrue(activity(frames[:45])["window_open"])
        self.assertIsNone(activity(frames[:45])["edge_timing"])
        self.assertEqual(sum(e["drive"] is None for e in activity(frames[:45])["queue"]), 10)
        bad = frames.copy()
        bad[25] = bad[25]._replace(driven=2)
        with self.assertRaises(RuntimeError):
            activity(bad)

    def test_queue_nested_and_return_interlock(self):
        image = priority.program(True, 0xa85)
        for tick, depth in ((26, 2), (36, 1)):
            pulses = (Pulse(0, 22, 1), Pulse(1, tick, 1), Pulse(2, tick, 1))
            case = irq_queue.Case("boundary", True, 0xa85, pulses)
            raw = capture_pins(self.work, self.cmd, image, pulses, 150)
            frames = capture_pins(self.work, self.cmd, image, pulses, 150, queue=True)
            events, services = irq_queue.check_queue(case, image, raw, frames)
            self.assertEqual([r["depth"] for r in services], [1, depth, 1])
            self.assertEqual(events[1]["drive"], max(31, tick))
            if depth == 1:
                self.assertEqual(activity(frames)["holds"][0]["reasons"], ["RETI"])
            else:
                self.assertLess(services[1]["pop"], services[0]["pop"])

    def test_queue_edge_mode_and_configuration_checks(self):
        image = priority.program(True, 0xa85)
        pulses = (Pulse(0, 22, 3), Pulse(0, 24, 1), Pulse(0, 25, 1), Pulse(0, 27, 1))
        frames = capture_pins(self.work, self.cmd, image, pulses, 120, queue=True)
        events = activity(frames)["queue"]
        self.assertEqual([e["start"] for e in events], [22, 27])
        self.assertEqual(frames[-1].r0, 2)
        for change in (dict(priority=0xa84), dict(enable=0x8f80), dict(priority=0x1a85)):
            altered = frames.copy()
            altered[25] = altered[25]._replace(**change)
            with self.assertRaisesRegex(ValueError, "CLK 25"):
                activity(altered)
        with self.assertRaises(ValueError):
            simulate(None, pulses, 100, queue=True, replay=True)
        with self.assertRaises(ValueError):
            simulate(None, pulses, 100, queue=True, guard=True)

    def test_priority_and_preemption_boundaries(self):
        for levels, first, second, phases in (
                ("LL", 5, 3, (-3, 1, 2)), ("HH", 3, 1, (-3, 1, 2, 3)),
                ("HL", 3, 0, (7,)), ("LH", 2, 0, (0, 2, 3, 10, 11, 12, 13, 14))):
            for phase in phases:
                case = priority.Trial(True, first, second, levels, phase)
                with self.subTest(name=case.name):
                    self.priority_frames(case)

    def test_foreign_clear_requires_an_actual_flag_loss(self):
        for phase in (1, 2):
            case = priority.Trial(False, 1, 0, "LL", phase)
            _, frames = self.priority_frames(case)
            tick = case.ack + phase + 1
            self.assertEqual(diagnose(frames[:tick]), [])
            self.assertEqual(diagnose(frames[:tick+1])[0].code, "FOREIGN_CLEAR")
            altered = frames.copy()
            altered[tick] = frames[tick]._replace(flag_clear=0)
            self.assertEqual(diagnose(altered), [])
            # Keeping the flag set through the first clear delays the loss
            # until the second strobe. No diagnosis before the actual drop.
            altered[tick] = frames[tick]._replace(flags=frames[tick].flags | 0x20)
            self.assertEqual(diagnose(altered[:tick+1]), [])
            self.assertEqual([i.clk for i in diagnose(altered)], [tick+1] if phase == 1 else [])

    def test_ack_source_switch_has_no_inferred_stack_owner(self):
        _, frames = self.priority_frames(priority.Trial(True, 0, 1, "LH", 1))
        event = activity(frames)["responses"][0]
        self.assertEqual((event["ack"], event["ack_last"]), (28, 30))
        self.assertEqual(event["sources"], [dict(clk=28, vector=3), dict(clk=29, vector=19)])
        self.assertIsNone(event["push"])
        self.assertIsNone(event["depth"])
        self.assertEqual(len([f for f in frames if f.dm == 2]), 2)

    def test_nested_stack_data_and_return_order(self):
        case = priority.Trial(True, 2, 3, "LH", 7)
        image, frames = self.priority_frames(case)
        events = activity(frames)["responses"]
        self.assertEqual([(e["address"], e["resume"], e["pop"], e["depth"]) for e in events],
                         [(255, 0x88, 56, 1), (256, 0x2e, 48, 2)])
        self.assertIsNone(activity(frames[:49])["responses"][1]["pop"])
        for tick, field in ((25, "src"), (28, "vector"), (30, "fetch"), (38, "addr"),
                            (40, "busy"), (48, "data"), (49, "fetch"), (51, "pc"), (57, "clear")):
            with self.subTest(tick=tick, field=field):
                altered = frames.copy()
                altered[tick] = frames[tick]._replace(**{field: getattr(frames[tick], field) ^ 1})
                with self.assertRaises(RuntimeError):
                    priority.check(case, image, altered)


class SimulatorDiagnostics(unittest.TestCase):
    def test_queue_cli_preserves_ingress_and_charges_wait_time(self):
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            output = Path(tmp) / "queue.json"
            for limit, deadline, code in ((150, 23, 0), (150, 22, 1), (45, 23, 2)):
                argv = ["asip.py", str(ROOT/"examples/irq_priority.asm"), "--irq", "INT2@22x1",
                        "--irq", "INT0@27x1", "--limit", str(limit), "--irq-queue",
                        "--trace", "--irq-deadline", str(deadline), "--json", str(output)]
                with patch("sys.argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(asip.run(), code)
                result = json.loads(output.read_text("utf8"))
                self.assertEqual(result["selected"], "queued")
                raw, queued = result["original"], result["queued"]
                self.assertEqual(raw["issues"][0]["code"], "FOREIGN_CLEAR")
                self.assertEqual([f["pins"] for f in raw["trace"]], [f["pins"] for f in queued["trace"]])
                self.assertEqual([f["clk"] for f in queued["trace"] if f["driven"]], [22, 44])
                self.assertEqual(queued["deadline"]["passed"], {0: True, 1: False, 2: None}[code])
                if limit == 150:
                    self.assertEqual(queued["activity"]["queue"][1]["latency"], 23)
                    self.assertEqual(queued["last_frame"]["r0"], 1)

    def test_foreign_clear_replay_cli(self):
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            output = Path(tmp) / "priority.json"
            argv = ["asip.py", str(ROOT/"examples/irq_priority.asm"), "--irq", "INT2@22x1",
                    "--irq", "INT0@27x1", "--limit", "110", "--irq-replay", "--json", str(output)]
            out, err = io.StringIO(), io.StringIO()
            with patch("sys.argv", argv), redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(asip.run(), 1)
            self.assertIn("FOREIGN_CLEAR", err.getvalue())
            self.assertIn("DM1[00FF]=0088", out.getvalue())
            result = json.loads(output.read_text("utf8"))
            raw, replay = result["original"], result["replay"]
            self.assertEqual((raw["issues"][0]["clk"], raw["issues"][0]["vector"]), (31, 3))
            self.assertEqual(replay["pulses"], ["INT2@22x1", "INT0@32x1"])
            self.assertEqual(replay["issues"], [])
            self.assertEqual([r["last_frame"]["r0"] for r in (raw, replay)], [0, 1])
            self.assertEqual([r["last_frame"]["r6"] for r in (raw, replay)], [528, 528])

    def test_irq_deadline_cli(self):
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            output = Path(tmp) / "timing.json"
            for example, limit, deadline, code, passed in (
                    ("resources", 260, 150, 1, False),  # in time but merged
                    ("segmented", 260, 33, 0, True),
                    ("segmented", 260, 32, 1, False),
                    ("segmented", 155, 33, 2, None)):
                argv = ["asip.py", str(ROOT/f"examples/irq_{example}.asm"), "--schedule", "--irq-guard",
                        "--irq-deadline", str(deadline), "--limit", str(limit), "--json", str(output)]
                for t in (30, 70, 110, 150):
                    argv.extend(["--irq", f"INT0@{t}x1"])
                with patch("sys.argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(asip.run(), code)
                data = json.loads(output.read_text("utf8"))["guarded"]
                self.assertEqual(data["deadline"], dict(clocks=deadline, passed=passed))
                if limit == 260:
                    self.assertEqual(data["last_frame"]["r6"], 2075)
                    groups = data["activity"]["edge_timing"]
                    if example == "resources":
                        self.assertEqual(groups[0]["merged"], [70, 110, 150])
                    else:
                        self.assertEqual([r["latency"] for r in groups], [33, 6, 8, 12])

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
        for opts in (["--irq-guard"], ["--irq-guard", "--irq-replay", "--irq", "0@1x1"],
                     ["--irq-deadline", "10"], ["--irq-deadline", "0", "--irq", "0@1x1"],
                     ["--irq-deadline", "10", "--irq", "0@1x1", "--irq", "1@2x1"]):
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
