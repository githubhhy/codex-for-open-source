"""Write port contention, forwarding and explicit scheduling."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import asip
from sim.assembler import assemble, assemble_scheduled, AssemblyError, ROOT
from sim.engine import Simulation, TOOLS
from sim.golden import Reference
from sim.verify_schedule import repairs, loops
from sim.verify_writeback import cases, check


class Scheduling(unittest.TestCase):
    def test_default_keeps_original_addresses_counts_and_delay_slots(self):
        source = (".reg r19,dest\n.dm0 10,dest\njmp.d2 dest\nmove r3,acr0\nst dm0(4),r3\n"
                  "dest: rep 2,r1\nmove r3,acr0\nst dm0(5),r3\n.word 0x81000000")
        image = assemble(source)
        self.assertFalse(image.padding)
        self.assertTrue(image.warnings)
        self.assertEqual(image.lines, dict(enumerate(range(3, 10))))
        self.assertEqual((image.symbols["dest"], image.initial[19], image.dm[0][10]), (3, 3, 3))
        self.assertEqual(image.words[0] >> 27 & 3, 2)
        self.assertEqual(image.words[3] & 127, 2)
        self.assertEqual(image.words[6], 0x81000000)
        self.assertEqual(len(image.hex().splitlines()), 7)
        self.assertEqual(len(assemble("nop\n"*1406+"move r7,acr0\nadd r4,r7,1").words), 1408)
        dynamic = assemble("ld r3,dm0(1)\nmove r1,acr0\nadd r2,r1,1\njmp r3")
        self.assertEqual(len(dynamic.words), 4)

    def test_register_fields(self):
        setup = "ledl r17,acr1\n"
        for consumer in ("add r5,r9,17", "ld r2,dm0(2176)", "set r17,17", "jmp 17",
                         "asl r2,r1,17", "movel acr1,r4.l", "mulld acr1,r5,r4,r17,dm1(ar2)"):
            with self.subTest(consumer=consumer):
                self.assertFalse(assemble(setup+consumer).warnings)
        for consumer in ("move acr1.h,r17", "st dm0(ar3+r17),r1", "rep 4,r17", "jmp r17",
                         "macld acr2,r17,r4,r9,dm1(ar2)", "sub r1,r17,r4", "sqrt r6,r17:r2",
                         "addlst r7,r1.h,acr2,dm0(ar2++),r17", "subl r8,r17.h,acr3"):
            with self.subTest(consumer=consumer):
                self.assertTrue(assemble(setup+consumer).warnings)
                self.assertFalse(assemble(setup+"nop\n"+consumer).warnings)
        self.assertTrue(assemble("move r27,acr3\nbutterfly 4,4").warnings)
        both = assemble(setup+"muldblld acr1,r17,r3,r5,r28")
        self.assertIn("R28", both.warnings[0])
        self.assertIn("R17", both.warnings[0])

    def test_relocation(self):
        text = ("jmp.d3 done\nnop\nnop\nmove r9,acr1\nnop\ndone: add r1,r9,5\n"
                "later: move r10,acr1\nst dm0(38),r10\njmp later")
        fixed = assemble_scheduled(text)
        self.assertEqual(fixed.padding, {6: 1, 8: 1})
        self.assertEqual(fixed.words[fixed.symbols["done"]], 0x81000000)
        self.assertEqual(fixed.symbols["later"], 7)
        self.assertEqual(fixed.words[max(fixed.words)] >> 6 & 0xffff, 7)
        self.assertFalse(fixed.warnings)
        self.assertEqual(len(assemble(text).words), 9)

    def test_refuse_unsafe_relocation(self):
        for source in ("jmp 3\nmove r1,acr0\nadd r2,r1,1\nnop",
                       "jmp.d3 a\nmove r11,acr0\nst dm0(3),r11\nnop\na: nop",
                       "move r1,acr0\nadd r2,r1,1\n.org 2\nnop",
                       "nop\n"*1406+"move r7,acr0\nadd r4,r7,1"):
            with self.subTest(source=source[-45:]), self.assertRaises(AssemblyError):
                assemble_scheduled(source)

    def test_previous_risks(self):
        rows = list(repairs())
        self.assertEqual(len({c.name for c, *_ in rows}), 48)
        self.assertEqual(sum(stack_label for _, _, _, stack_label in rows), 10)

    def test_fixed_layout_and_delay_slots(self):
        image = assemble_scheduled("jmp.d2 dest\nmove r3,acr0\nst dm0(1),r3\n.org 12\ndest: reti")
        self.assertEqual(image.words[0] >> 27 & 3, 3)
        self.assertEqual(image.symbols["dest"], 12)
        self.assertEqual(image.padding, {3: 1})
        self.assertNotIn(2, image.lines)
        self.assertEqual(image.lines[3], 3)
        self.assertEqual(assemble_scheduled("jmp 2\nnop\n.word 0x81000000").padding, {})
        self.assertFalse(assemble_scheduled("jmp r4").padding)
        self.assertFalse(assemble_scheduled("ret").padding)

    def test_repeat_limit(self):
        src = "rep 127,r1\nmove r3,acr0\nst dm0(4),r3\n"+"nop\n"*125
        with self.assertRaisesRegex(AssemblyError, "127"):
            assemble_scheduled(src)

    def test_indirect_label_relocation(self):
        src = ".reg r19,done\nmove r3,acr0\nadd r4,r3,1\njmp r19\ndone: nop"
        image = assemble_scheduled(src)
        self.assertEqual(image.initial[19], 4)
        self.assertEqual(image.symbols["done"], 4)

    def test_computed_entries(self):
        src = (".reg r10,base\n.reg r11,2\nmove r2,acr1\nadd r3,r2,1\n"
               "addn r12,r10,r11\nadd r13,r12,-1\njmp.d3 r13\nnop\nnop\n"
               "move r5,acr0\nbase: nop\ndone: add r6,r5,1")
        image = assemble_scheduled(src)
        self.assertEqual(image.padding, {4: 1, 12: 1})
        self.assertEqual(image.initial[10]+1, image.symbols["done"])
        self.assertNotIn(image.symbols["done"], image.lines)
        # An absolute base or a new gap inside the offset cannot follow a label.
        for bad in (src.replace(",base", ",8"), src.replace(",base", ",start")
                    .replace("move r2", "start: move r2").replace("r11,2", "r11,10")):
            with self.subTest(bad=bad), self.assertRaisesRegex(AssemblyError, "固定跳转"):
                assemble_scheduled(bad)

    def test_unknown_register_and_consumed_hole(self):
        for writer in ("ld r3,dm0(3)", "add r3,r3,1", "addc r3,r0,1", "adds r3,r0,1",
                       "dblld r7,dm0(ar0),r3,dm1(ar1)"):
            with self.subTest(writer=writer), self.assertRaisesRegex(AssemblyError, "动态目标"):
                assemble_scheduled(f"{writer}\nmove r1,acr0\nadd r2,r1,1\njmp r3")
        with self.assertRaisesRegex(AssemblyError, "固定跳转"):
            assemble_scheduled("jmp 3\nmove r1,acr0\nadd r2,r1,1\n.org 4\nnop")

    def test_readonly_dispatch_table(self):
        source = (".reg r8,255\n.dm0 255,left,right\nset r8,256\nld r5,dm0(r8)\n"
                  "move r2,acr0\naddn r4,r2,1\njmp.d3 r5\nnop\nnop\nmove r3,acr0\n"
                  "nop\nleft: addn r6,r3,1\njmp end\nright: addn r6,r3,2\nend: nop")
        image = assemble_scheduled(source)
        self.assertEqual(image.padding, {6: 1, 12: 1, 14: 1})
        self.assertEqual(image.dm[0], {255: 10, 256: 13})
        self.assertEqual([image.symbols[k] for k in ("left", "right")], [10, 13])
        with self.assertRaisesRegex(AssemblyError, "固定跳转"):
            assemble_scheduled(source.replace("left,right", "9,right"))
        # Do not alias an external DM address to the low 11 bits used by PM.
        with self.assertRaisesRegex(AssemblyError, "目标未知"):
            assemble_scheduled(source.replace("r8,255", "r8,2303"))

    def test_table_may_be_modified(self):
        src = (".dm0 7,dest\n{}\nld r5,dm0(7)\nmove r2,acr0\n"
               "add r4,r2,1\njmp r5\ndest: nop")
        for store in ("st dm0(8),r1", "st dm1(7),r1"):
            self.assertTrue(assemble_scheduled(src.format(store)).padding)
        for store in ("st dm0(7),r1", "st dm0(ar2),r1", "dblst dm0(ar0),r1,dm1(ar1),r2",
                      "addlst r3,r1.h,acr2,dm0(ar2++),r7", "butterfly 4,4"):
            with self.subTest(store=store), self.assertRaises(AssemblyError):
                assemble_scheduled(src.format(store))
        for op in ("set int_en,0x9000", "call dest"):
            with self.assertRaisesRegex(AssemblyError, "动态目标"):
                assemble_scheduled(src.replace("dm0", "dm1").format(op))

    def test_irq_call_requires_balanced_helpers(self):
        src = ("jmp main\n.org 3\ncall helper\nreti\n.org 32\nhelper: call inner\nret\n"
               "inner: ld r5,dm0(7)\nret\n.org 128\nmain: move r2,acr1\nadd r3,r2,1\nnop")
        self.assertTrue(assemble_scheduled(src).padding)
        self.assertTrue(assemble_scheduled(src + "\ncall work\njmp stop\nwork: ret\nstop: jmp stop").padding)
        for op in ("call helper", "call inner", "set sp,5", "ld r5,dm0(sp++)",
                   "reti", "jmp main", "st dm1(9),r2"):
            with self.subTest(op=op), self.assertRaisesRegex(AssemblyError, "动态目标"):
                assemble_scheduled(src.replace("ld r5,dm0(7)", op))

    def test_handler_must_be_isolated(self):
        src = "jmp main\n.org 3\nnop\nreti\n.org 96\nmain: move r1,acr0\nadd r2,r1,1\nnop"
        self.assertEqual(assemble_scheduled(src).padding, {7: 1})
        for bad in (src.replace("jmp main", "jmp 3"), src.replace(".org 3", ".org 4"),
                    src.replace("reti", "reti.d1"), src.replace("nop\nreti", "set sp,15\nreti"),
                    src.replace("nop\nreti", "st dm1(9),r1\nreti")):
            with self.subTest(bad=bad), self.assertRaisesRegex(AssemblyError, "动态目标"):
                assemble_scheduled(bad)

    def test_parallel_read_before_write(self):
        model = Reference().run(".reg r7,6\n.reg r8,5\n.dm0 0,77\n.dm1 0,88\n"
                                "muldblld acr1,r7,r8,r7,r8\naddlst r7,r8.h,acr0,dm1(ar2++),r7")
        self.assertEqual(model.acr[1], 30)
        self.assertEqual(model.dm[1][0], 77)
        self.assertEqual(model.r[7], 88)


class Writeback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = Simulation(assemble("nop"), "compare")
        cls.addClassCleanup(cls.sim.close)
        cls.inputs = {case.name: case for case in cases(8675309)}

    def trace(self, image):
        self.sim.reset(image)
        frames = [self.sim.frame, *self.sim.run(100)]
        self.assertTrue(self.sim.reason)
        return frames

    def test_other_operands_and_priorities(self):
        for name in ("move_dblld_none", "false_muldblld_second", "substh_dblld_first",
                     "addl_muldblld_none", "acr_dblld_second", "pair_add", "move_skip",
                     "addh_ld", "sub_mulld", "substl_macld", "read_ld", "read_addlst"):
            case = self.inputs[name]
            for build in (assemble, assemble_scheduled):
                with self.subTest(name=name, build=build.__name__):
                    image = build(case.source)
                    frames = self.trace(image)
                    diff = check(case, image, self.sim, frames)
                    self.assertEqual(bool(diff), bool(case.risk and build == assemble))

    def test_forwarding_and_corrupt_write(self):
        case = self.inputs["addh_dblld_none"]
        image = assemble(case.source)
        frames = self.trace(image)
        self.assertNotEqual(self.sim.frame.values[5], self.sim.frame.values[6])
        t = len(assemble(case.setup).words)+5
        vals = list(frames[t].values)
        vals[case.dest] = "FFFFFF"
        frames[t] = replace(frames[t], values=tuple(vals))
        with self.assertRaisesRegex(RuntimeError, f"CLK {t}"):
            check(case, image, self.sim, frames)

    def test_call_and_return_after_padding(self):
        src = ("set sp,19\n.reg r1,5\nmovel acr0,r1.h\nnop\nnop\nnop\nnop\n"
               "move r3,acr0\nadd r4,r3,2\ncall entry\njmp finish\n"
               "entry: move r8,acr0\nadd r9,r8,3\nret\nfinish: add r10,r4,r9")
        image = assemble_scheduled(src)
        self.trace(image)
        self.assertEqual(int(self.sim.frame.values[10], 16), 15)
        self.assertEqual(int(self.sim.dm[1][19], 16), image.symbols["entry"]-1)
        self.assertFalse(self.sim.pipeline_risks)

    def test_dispatch_via_both_memory_banks(self):
        for bank in range(2):
            for index, delta in ((255, 1), (256, 2)):
                with self.subTest(bank=bank, index=index):
                    src = (f".dm{bank} 255,left,right\n.reg r8,{index}\n.reg r1,7\n"
                           "movel acr0,r1.h\nnop\nnop\nnop\nnop\n"
                           f"ld r5,dm{bank}(r8)\nmove r2,acr0\naddn r4,r2,1\n"
                           "jmp.d3 r5\nnop\nnop\nmove r3,acr0\nnop\n"
                           "left: addn r6,r3,1\njmp end\nright: addn r6,r3,2\nend: nop")
                    image = assemble_scheduled(src)
                    self.trace(image)
                    self.assertEqual(int(self.sim.frame.values[6], 16), 7+delta)
                    self.assertEqual(int(self.sim.frame.values[5], 16), image.dm[bank][index])
                    self.assertFalse(self.sim.pipeline_risks)

    def test_cli_padding(self):
        src = self.inputs["move_muldblld_second"].source
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            asm, out, pm = [Path(tmp)/name for name in ("test.asm", "state.json", "image.hex")]
            asm.write_text(src, encoding="utf8")
            with patch("sys.argv", ["asip.py", str(asm), "--schedule", "--json", str(out), "--hex", str(pm)]), \
                    redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(asip.run(), 0)
            state = json.loads(out.read_text(encoding="utf8"))
            self.assertEqual(state["schedule"]["added_nops"], 1)
            self.assertFalse(state["pipeline_risks"])
            self.assertEqual(state["registers"]["R5"], state["registers"]["R6"])
            self.assertEqual(pm.read_text(), assemble_scheduled(src).hex())
            self.assertEqual(asm.read_text(encoding="utf8"), src)

    def test_cli_default_runs_and_exports_the_same_unmodified_words(self):
        asm = ROOT / "examples/writeback_hazard.asm"
        expected = assemble(asm.read_text("utf8")).hex()
        self.assertEqual(len(expected.splitlines()), 12)
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            out, pm = Path(tmp) / "state.json", Path(tmp) / "image.hex"
            for options in (["--assemble-only"], ["--memory", "compare", "--trace", "--json", str(out)]):
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch("sys.argv", ["asip.py", str(asm), "--hex", str(pm), *options]), \
                        redirect_stderr(stderr), redirect_stdout(stdout):
                    self.assertEqual(asip.run(), 0)
                self.assertEqual(pm.read_text(), expected)
                self.assertIn("R5", stderr.getvalue())
                if options == ["--assemble-only"]:
                    self.assertEqual(stdout.getvalue(), expected)
                else:
                    self.assertIn("行=15", stdout.getvalue())
            data = json.loads(out.read_text(encoding="utf8"))
            self.assertEqual(data["schedule"], {"added_nops": 0, "before_line": {}})
            self.assertEqual(data["cycles"], 19)
            self.assertEqual(data["pipeline_risks"][0]["code"], "P6-DUAL")
            self.assertEqual([int(data["registers"][k], 16) for k in ("R5", "R6", "R7")], [23, 45, 24])

    def test_hazard_example(self):
        source = (ROOT/"examples"/"writeback_hazard.asm").read_text(encoding="utf-8-sig")
        for build, expected, cycles in ((assemble, (23, 45, 24), 19), (assemble_scheduled, (44, 45, 45), 20)):
            self.trace(build(source))
            self.assertEqual(self.sim.frame.cycle, cycles)
            self.assertEqual(tuple(int(v, 16) for v in self.sim.frame.values[5:8]), expected)
            self.assertEqual(bool(self.sim.pipeline_risks), build is assemble)

    def test_compiled_repeat(self):
        for case, image, _, _ in loops():
            with self.subTest(case=case.name):
                self.trace(image)
                ref = Reference().run(case.source)
                self.assertEqual([int(v, 16) for v in self.sim.frame.values[:32]], ref.r)
                for actual, expected in zip(self.sim.dm, ref.dm):
                    self.assertEqual({k:int(v,16) for k,v in actual.items()}, expected)
                self.assertFalse(self.sim.pipeline_risks)
