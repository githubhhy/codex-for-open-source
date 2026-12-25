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
from sim.assembler import assemble, AssemblyError, ROOT, _encode_image
from sim.engine import Simulation, TOOLS
from sim.golden import Reference
from sim.verify_schedule import repairs, loops
from sim.verify_writeback import cases, check


class Scheduling(unittest.TestCase):
    def test_register_fields(self):
        setup = "ledl r17,acr1\n"
        for consumer in ("add r5,r9,17", "ld r2,dm0(2176)", "set r17,17", "jmp 17",
                         "asl r2,r1,17", "movel acr1,r4.l", "mulld acr1,r5,r4,r17,dm1(ar2)"):
            with self.subTest(consumer=consumer):
                self.assertFalse(_encode_image(setup+consumer).warnings)
        for consumer in ("move acr1.h,r17", "st dm0(ar3+r17),r1", "rep 4,r17", "jmp r17",
                         "macld acr2,r17,r4,r9,dm1(ar2)", "sub r1,r17,r4", "sqrt r6,r17:r2",
                         "addlst r7,r1.h,acr2,dm0(ar2++),r17", "subl r8,r17.h,acr3"):
            with self.subTest(consumer=consumer):
                self.assertTrue(_encode_image(setup+consumer).warnings)
                self.assertFalse(_encode_image(setup+"nop\n"+consumer).warnings)
        self.assertTrue(_encode_image("move r27,acr3\nbutterfly 4,4").warnings)
        both = _encode_image(setup+"muldblld acr1,r17,r3,r5,r28")
        self.assertIn("R28", both.warnings[0])
        self.assertIn("R17", both.warnings[0])

    def test_relocation(self):
        text = ("jmp.d3 done\nnop\nnop\nmove r9,acr1\nnop\ndone: add r1,r9,5\n"
                "later: move r10,acr1\nst dm0(38),r10\njmp later")
        fixed = assemble(text)
        self.assertEqual(fixed.padding, {6: 1, 8: 1})
        self.assertEqual(fixed.words[fixed.symbols["done"]], 0x81000000)
        self.assertEqual(fixed.symbols["later"], 7)
        self.assertEqual(fixed.words[max(fixed.words)] >> 6 & 0xffff, 7)
        self.assertFalse(fixed.warnings)
        self.assertEqual(len(_encode_image(text).words), 9)

    def test_refuse_unsafe_relocation(self):
        for source in ("jmp 3\nmove r1,acr0\nadd r2,r1,1\nnop",
                       "jmp.d3 a\nmove r11,acr0\nst dm0(3),r11\nnop\na: nop",
                       "move r1,acr0\nadd r2,r1,1\n.org 2\nnop",
                       "nop\n"*1406+"move r7,acr0\nadd r4,r7,1"):
            with self.subTest(source=source[-45:]), self.assertRaises(AssemblyError):
                assemble(source)

    def test_previous_risks(self):
        rows = list(repairs())
        self.assertEqual(len({c.name for c, *_ in rows}), 48)
        self.assertEqual(sum(stack_label for _, _, _, stack_label in rows), 10)

    def test_fixed_layout_and_delay_slots(self):
        image = assemble("jmp.d2 dest\nmove r3,acr0\nst dm0(1),r3\n.org 12\ndest: reti")
        self.assertEqual(image.words[0] >> 27 & 3, 3)
        self.assertEqual(image.symbols["dest"], 12)
        self.assertEqual(image.padding, {3: 1})
        self.assertNotIn(2, image.lines)
        self.assertEqual(image.lines[3], 3)
        self.assertEqual(assemble("jmp 2\nnop\n.word 0x81000000").padding, {})
        self.assertFalse(assemble("jmp r4").padding)
        self.assertFalse(assemble("ret").padding)

    def test_repeat_limit(self):
        src = "rep 127,r1\nmove r3,acr0\nst dm0(4),r3\n"+"nop\n"*125
        with self.assertRaisesRegex(AssemblyError, "127"):
            assemble(src)

    def test_indirect_label_relocation(self):
        src = ".reg r19,done\nmove r3,acr0\nadd r4,r3,1\njmp r19\ndone: nop"
        image = assemble(src)
        self.assertEqual(image.initial[19], 4)
        self.assertEqual(image.symbols["done"], 4)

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
            for build in (_encode_image, assemble):
                with self.subTest(name=name, build=build.__name__):
                    image = build(case.source)
                    frames = self.trace(image)
                    diff = check(case, image, self.sim, frames)
                    self.assertEqual(bool(diff), bool(case.risk and build == _encode_image))

    def test_forwarding_and_corrupt_write(self):
        case = self.inputs["addh_dblld_none"]
        image = _encode_image(case.source)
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
        image = assemble(src)
        self.trace(image)
        self.assertEqual(int(self.sim.frame.values[10], 16), 15)
        self.assertEqual(int(self.sim.dm[1][19], 16), image.symbols["entry"]-1)
        self.assertFalse(self.sim.pipeline_risks)

    def test_cli_padding(self):
        src = self.inputs["move_muldblld_second"].source
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            asm, out, pm = [Path(tmp)/name for name in ("test.asm", "state.json", "image.hex")]
            asm.write_text(src, encoding="utf8")
            with patch("sys.argv", ["asip.py", str(asm), "--json", str(out), "--hex", str(pm)]), \
                    redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(asip.run(), 0)
            state = json.loads(out.read_text(encoding="utf8"))
            self.assertEqual(state["schedule"]["added_nops"], 1)
            self.assertFalse(state["pipeline_risks"])
            self.assertEqual(state["registers"]["R5"], state["registers"]["R6"])
            self.assertEqual(pm.read_text(), assemble(src).hex())
            self.assertEqual(asm.read_text(encoding="utf8"), src)

    def test_hazard_example(self):
        source = (ROOT/"examples"/"writeback_hazard.asm").read_text(encoding="utf-8-sig")
        for build, expected, cycles in ((_encode_image, (23, 45, 24), 19), (assemble, (44, 45, 45), 20)):
            self.trace(build(source))
            self.assertEqual(self.sim.frame.cycle, cycles)
            self.assertEqual(tuple(int(v, 16) for v in self.sim.frame.values[5:8]), expected)
            self.assertEqual(bool(self.sim.pipeline_risks), build is _encode_image)

    def test_compiled_repeat(self):
        for case, image, _, _ in loops():
            with self.subTest(case=case.name):
                self.trace(image)
                ref = Reference().run(case.source)
                self.assertEqual([int(v, 16) for v in self.sim.frame.values[:32]], ref.r)
                for actual, expected in zip(self.sim.dm, ref.dm):
                    self.assertEqual({k:int(v,16) for k,v in actual.items()}, expected)
                self.assertFalse(self.sim.pipeline_risks)
