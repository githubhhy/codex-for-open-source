"""The GUI must expose the same RTL state as unbuffered stepping at every stop."""
from dataclasses import replace
import unittest

from sim.assembler import ROOT, assemble
from sim.debugger import DebugSession, Result
from sim.engine import Simulation, NAMES, read_dm_word
from sim.verify_isa import vectors


class Stepping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.debug = DebugSession(assemble("nop"), "compare")
        cls.addClassCleanup(cls.debug.close)

    def test_lookahead_is_invisible_at_every_stop(self):
        with Simulation(assemble("nop")) as baseline:
            for name in ("step", "01_sum", "02_dot_product", "03_call", "04_flags",
                         "05_butterfly", "writeback_hazard"):
                with self.subTest(program=name):
                    program = assemble((ROOT / "examples" / (name+".asm")).read_text("utf-8-sig"))
                    baseline.reset(program)
                    d = self.debug
                    d.reset(program)
                    for _ in range(100):
                        current = d.frame
                        projected = d.panels(True)
                        upcoming = d.next_source()
                        self.assertEqual(projected, d.panels(True))
                        if d.current_line:
                            self.assertIs(upcoming, current)
                        visible = d.panels(False)
                        self.assertEqual(visible.values, baseline.frame.values)
                        self.assertEqual(visible.dm, baseline.dm)
                        first = d.preview()
                        self.assertEqual(d.preview(), first)
                        self.assertIs(d.frame, current)
                        self.assertEqual(replace(current, writes=()), baseline.frame)
                        self.assertEqual(d.dm, baseline.dm)
                        self.assertEqual(d.reason, baseline.reason)
                        if d.reason:
                            break
                        d.step()
                        baseline.step()
                    self.assertTrue(d.reason)
                    self.assertIsNone(d.next_source())
                    self.assertEqual(d.panels(True), d.panels(False))

    def test_real_reset_clocks_do_not_issue_or_leak_initial_data(self):
        d = self.debug
        program = assemble(".reg r3,22\n.dm0 0,7\nld r2,dm0(0)\nadd r0,r2,r3\nnop")
        d.reset(program, startup=True)
        for clk in range(-6, 0):
            f = d.frame
            self.assertEqual(f.cycle, clk)
            self.assertEqual(f.startup.reset_n, clk >= -2)
            self.assertEqual(f.startup.state, 15 if clk < -2 else 16 if clk == -2 else 0)
            self.assertEqual((f.fetch, f.pc, f.pipeline.pm_latch, f.word), (int(clk == -1), 0, 0, "81000000"))
            self.assertFalse(f.writes or f.accesses or d.edge_risks)
            self.assertIsNone(d.current_line)
            self.assertIsNone(d.next_source())
            self.assertIsNone(d.preview())
            self.assertEqual(d.panels(True), d.panels(False))
            self.assertEqual(f.values[3], "000016" if clk >= -2 else "000000")
            self.assertEqual(d.read_dm(0, 0), "000007" if clk >= -2 else "XXXXXX")
            self.assertEqual(d.stages()[1:], (None,)*5)
            self.assertEqual(d.stages()[0] is not None, clk == -1)
            self.assertIs(d._core.frame, f)
            d.step()
        self.assertEqual((d.frame.cycle, d.current_line, d.frame.fetch), (0, 3, 2))
        self.assertEqual(d.stages()[2:], (None,)*4)
        self.assertEqual(d.panels(True), d.panels(False))
        self.assertEqual(d.preview().target, 4)
        with Simulation(program, track_writes=True) as direct:
            while True:
                self.assertEqual(d.frame, direct.frame)
                self.assertEqual(d.dm, direct.dm)
                if direct.reason:
                    break
                d.step()
                direct.step()
        self.assertEqual(d.frame.values[0], "00001D")
        d.reset(program)
        self.assertEqual(d.frame.cycle, 0)
        self.assertIsNone(d.frame.startup)

    def test_instruction_panels_filter_later_writes_and_track_aliases(self):
        d = self.debug
        d.reset(assemble("set r2,1\nset r2,2\nset r2,3\nadd.eq r2,r2,r2\n"
                         "set ar2,4\nset fl0,0x58fa\nadd r1,r0,0\nadd r1,r1,1\n"
                         "set guards01,0x7a1b\nset guards23,0x1234\nnop"))
        for value in (1, 2, 3, 3):
            d.step()
            panel = d.panels(True)
            self.assertEqual(int(panel.values[2], 16), value)
            self.assertEqual(panel.values[38], "0000")
        d.step()
        self.assertEqual(d.panels(True).values[38], "0004")
        self.assertEqual(d.panels(True).values[48], "0000")
        for flags in ("58FA", "58F1", "58F0"):
            d.step()
            self.assertEqual(d.panels(True).values[48], flags)
            self.assertEqual(d.panels(True).values[54], "0000")
        d.step()
        panel = d.panels(True)
        self.assertEqual(panel.values[54:56], ("7A1B", "0000"))
        self.assertEqual([v[:2] for v in panel.values[32:36]], ["7A", "1B", "00", "00"])
        d.step()
        self.assertEqual(d.panels(True).values[54:56], ("7A1B", "1234"))

    def test_stage_history_operands_flush_and_writeback(self):
        d = self.debug
        d.reset(assemble((ROOT / "examples/01_sum.asm").read_text("utf-8-sig")))
        self.assertEqual(d.stages()[2:], (None,)*4)
        for clk in range(13):
            f = d.frame
            slots = d.stages()
            d.panels(True)
            d.next_source()
            self.assertEqual(slots, d.stages())
            self.assertIs(f, d.frame)
            self.assertEqual(slots[0].pc, f.pipeline.pc_reg)
            self.assertEqual(slots[1].word, f.word)
            if 4 <= clk <= 7:
                ld = slots[clk - 3]
                self.assertEqual((ld.pc, ld.line, ld.decoded_at), (4, 9, 4))
            if clk == 6:
                self.assertEqual((f.pipeline.operand_a, f.pipeline.operand_b), ("000000", "000003"))
                self.assertEqual(f.values[2], "000000")
            if clk == 7:
                self.assertEqual(f.pipeline.alu, "000003")
            if clk == 8:
                self.assertIsNone(slots[5])
                self.assertEqual(d.write_sources(), {"R2": 9})
            if 9 <= clk <= 11:
                self.assertTrue(slots[1].bubble)
                self.assertIsNone(slots[1].line)
                self.assertEqual(d.next_source().pc, 4)
            if clk == 12:
                self.assertTrue(slots[2].bubble)
                self.assertEqual((slots[1].pc, slots[1].decoded_at), (4, 12))
            d.step()

    def test_repeat_late_port_and_explicit_nop(self):
        d = self.debug
        d.reset(assemble((ROOT / "examples/02_dot_product.asm").read_text("utf-8-sig")))
        for _ in range(9):
            d.step()
        self.assertEqual([(s.pc, s.decoded_at) for s in d.stages()[1:5]],
                         [(5, 9), (6, 8), (5, 7), (6, 6)])
        for _ in range(6):
            d.step()
        nop, late = d.stages()[4:]
        self.assertEqual((late.pc, late.decoded_at), (7, 11))
        self.assertEqual((nop.pc, nop.bubble, nop.word), (8, False, "81000000"))
        self.assertIsNotNone(nop.line)
        self.assertNotIn((5, 3), d.frame.writes)
        d.step()
        self.assertIn((5, 3), d.frame.writes)
        self.assertEqual(d.frame.values[3], "00007A")
        self.assertIsNone(d.stages()[5])

    def test_next_source_skips_only_holes_and_flushed_fetches(self):
        d = self.debug
        d.reset(assemble(".org 9\njmp.d1 target\nnop\nset r2,4\ntarget: set r2,8"))
        for _ in range(9):
            self.assertEqual(d.next_source().pc, 9)
            self.assertEqual(d.frame.values[2], "000000")
            d.step()
        self.assertEqual(d.next_source().pc, 9)
        d.step()
        self.assertEqual(d.next_source().pc, 10)
        d.step()
        for _ in range(2):
            self.assertTrue(d.frame.bubble)
            self.assertEqual(d.next_source().pc, 12)
            self.assertEqual(d.panels(True).values[2], "000000")
            d.step()
        self.assertEqual(d.current_line, 5)
        d.step()
        self.assertEqual(d.panels(True).values[2], "000008")
        self.assertIsNone(d.next_source())
        self.assertFalse(d.reason)

    def test_mixed_long_and_short_writes(self):
        d = self.debug
        for dest, condition, expected in ((4, "", {"R3": 2, "R4": 3}),
                                          (3, "", {"R3": 3}), (3, ".eq", {"R3": 2})):
            # Both instructions target CLK 5. E1 wins unless its predicate fails.
            d.reset(assemble(f".reg r1,9\nmove.s7 r3,acr0\nadd{condition} r{dest},r1,r0"))
            for line in (2, 3):
                preview = d.preview()
                self.assertEqual(preview.line, line)
                self.assertEqual({r.name for r in preview.results}, {r for r, n in expected.items() if n == line})
                d.step()
            while d.frame.cycle < 5:
                d.step()
            self.assertEqual(d.write_sources(), expected)
            self.assertEqual(d.frame.values[dest], "000000" if condition else "000009")

    def test_dual_load_reports_only_the_writes_that_reached_the_registers(self):
        d = self.debug
        setup = ".reg r28,23\n.dm0 0,33\n.dm1 0,44\nmove.s7 r3,acr0\n"
        for op in ("dblld r5,dm0(ar0),r28,dm1(ar1)", "muldblld acr2,r1,r2,r5,r28"):
            for gap in (0, 1):
                with self.subTest(op=op, gap=gap):
                    d.reset(assemble(setup + "nop\n" * gap + op))
                    for _ in range(1 + gap):
                        d.step()
                    view = d.preview()
                    self.assertEqual(view.target, 5 + gap)
                    self.assertIn(Result(view.target, "R5", "000021"), view.results)
                    if gap:
                        self.assertFalse(view.missing)
                        self.assertIn(Result(6, "R28", "00002C"), view.results)
                    else:
                        self.assertEqual(view.missing, (Result(5, "R28", "000017"),))
                        self.assertNotIn("R28", {r.name for r in view.results})
                    self.assertFalse(d.first_risk)
                    d.step()
                    self.assertEqual(bool(d.edge_risks), not gap)
                    self.assertEqual(d.panels(True).values[28], "00002C" if gap else "000017")
                    while d.frame.cycle < view.target:
                        d.step()
                    self.assertEqual(d.frame.values[28], "00002C" if gap else "000017")
                    self.assertEqual("R28" in d.write_sources(), bool(gap))

    def test_same_value_is_a_write_and_failed_condition_is_not(self):
        d = self.debug
        d.reset(assemble("set r0,0\nadd.eq r1,r0, r0\nnop"))
        self.assertEqual(d.preview().results, (Result(4, "R0", "000000"),))
        d.step()
        self.assertEqual(d.preview().results, ())
        for _ in range(3):
            d.step()
        self.assertNotIn("R0", d.frame.changes)
        self.assertEqual(d.write_sources(), {"R0": 1})
        d.step()
        self.assertEqual(d.write_sources(), {})

    def test_stores_preserve_x_unimplemented_and_external_addresses(self):
        d = DebugSession(assemble("ld r1,dm0(1)\nst dm1(2),r1\nst dm1(0x600),r1\nst dm1(0xffff),r1"),
                         "compare", True)
        self.addCleanup(d.close)
        self.assertEqual(d.preview().results, (Result(4, "R1", "XXXXXX"),))
        self.assertEqual(d.dm, ({}, {}))
        d.step()
        for addr in (2, 0x600, 0xffff):
            self.assertEqual(d.panels(True).values[1], "XXXXXX")
            event, = d.preview().results
            self.assertIn(f"DM1[{addr:04X}]", event.name)
            self.assertNotIn(addr, d.dm[1])
            d.step()
            self.assertEqual(read_dm_word(d.panels(True).dm, True, 1, addr),
                             "000000" if addr == 0x600 else "XXXXXX")
            self.assertNotIn(addr, d.dm[1])
        while not d.reason:
            d.step()
        self.assertEqual(d.dm[1], {2: "XXXXXX", 0xffff: "XXXXXX"})
        self.assertEqual(d.read_dm(1, 0x600), "000000")
        self.assertEqual(d.read_dm(1, 0x601), "000000")

    def test_loop_repeated_pc_uses_dynamic_instruction(self):
        d = self.debug
        d.reset(assemble(".reg r1,3\nrep 1,r1\naddn r2,r2,1"))
        result = []
        while not d.reason:
            preview = d.preview()
            if preview and preview.pc == 1:
                result.extend(preview.results)
            d.step()
        self.assertEqual([r.value for r in result], ["000001", "000002", "000003"])

    def test_isa_preview_samples(self):
        # Independent expected values from the ISA probes. Some entries also
        # check state belonging to later instructions or unchanged operands.
        seen = set()
        for key, setup, inst, tail, expected in vectors():
            with self.subTest(entry=key):
                prefix = setup+"\n"+"nop\n"*4
                target = len(assemble(prefix).words)
                d = self.debug
                d.reset(assemble(prefix+inst+"\n"+tail))
                for _ in range(target):
                    d.step()
                view = d.preview()
                self.assertEqual(view.pc, target)
                samples = {r.name: r.value for r in view.results}
                d.step()
                panel = d.panels(True)
                for name, value in samples.items():
                    if name in NAMES:
                        self.assertEqual(panel.values[NAMES.index(name)], value, (key, name))
                    elif name.startswith("DM") and "未实装" not in name:
                        bank, addr = int(name[2]), int(name[4:-1], 16)
                        self.assertEqual(read_dm_word(panel.dm, d.x_dm, bank, addr), value, (key, name))
                seen.add(key)
                if key == "nop":
                    self.assertEqual(samples, {})
                    continue
                self.assertTrue(samples, (key, view.note))
                if key.startswith(("call_", "jump_")) or key in ("ret", "reti"):
                    self.assertEqual(samples["DECODE"], "0006" if key.startswith("jump_") else "0007")
                if key == "rep":
                    # The preview samples loop setup. The ISA probe expects
                    # LOOPN=0 only after all four iterations have finished.
                    self.assertEqual(samples, {"LOOPB": "0005", "LOOPE": "0006", "LOOPN": "0002"})
                    continue
                for name, value in expected.items():
                    if name.startswith("DM"):
                        keyname = f"{name[:3]}[{int(name[4:-1]):04X}]"
                    elif name in NAMES[:36] and not key.startswith(("cmpl_", "call_", "jump_", "sleep_")) and key not in ("rep", "ret", "reti"):
                        keyname = name
                    elif name in samples:
                        keyname = name
                    else:
                        continue
                    actual = samples[keyname]
                    self.assertEqual(int(actual, 16), value % (1 << (4*len(actual))))
                while not d.reason and d.frame.cycle < view.target:
                    f = d.step()
                    for event in view.results:
                        if event.cycle == f.cycle and event.name in NAMES:
                            self.assertEqual(f.values[NAMES.index(event.name)], event.value)
        self.assertEqual(len(seen), 117)
