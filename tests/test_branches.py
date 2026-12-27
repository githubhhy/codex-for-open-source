"""Control transfers and pipeline diagnostics on paths with non-adjacent PCs."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import asip
from sim.assembler import assemble, assemble_scheduled
from sim.engine import Simulation, TOOLS
from sim.golden import Reference
from sim.verify_branches import agu_cases, controls, dependencies, check_control, check_data


class BranchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = Simulation(assemble("nop"), "compare")
        cls.addClassCleanup(cls.sim.close)
        cls.cases = {c.name: c for c in (*controls(8675309), *dependencies())}

    def trace(self, source):
        image = assemble(source)  # exercise raw silicon diagnostics
        self.sim.reset(image)
        frames = [self.sim.frame, *self.sim.run(150)]
        self.assertTrue(self.sim.reason)
        return image, frames

    def test_control_paths(self):
        for name in ("jump_reg_0_d2", "jump_reg_1_d3", "jump_imm_0_d0", "back_d1",
                     "call_reg_d2_ret_d3", "call_imm_d3_reti_d0", "nested_d0", "nested_d3"):
            with self.subTest(name=name):
                case = self.cases[name]
                ref = Reference().run(case.source)
                image, frames = self.trace(case.source)
                check_control(case, image, ref, frames)
                self.assertFalse(check_data(case, ref, self.sim))

    def test_control_mutations(self):
        case = self.cases["call_reg_d1_ret_d0"]
        ref = Reference().run(case.source)
        image, frames = self.trace(case.source)
        for i, change in [(6, dict(bubble=False)), (6, dict(accesses=()))]:
            mutated = frames.copy()
            self.assertTrue(frames[i].bubble and frames[i].accesses)
            mutated[i] = replace(frames[i], **change)
            with self.assertRaises(RuntimeError):
                check_control(case, image, ref, mutated)

    def test_reference_guards(self):
        for code in ("jmp.d1 end\nret\nend: nop", "rep 3,4\nnop\njmp 0\nnop"):
            with self.assertRaises(ValueError):
                Reference().run(code)
        for pred in ("ult_cc", "cc", "ult"):
            ref = Reference().run(f"jump.d1.{pred} done\nnop\nnop\ndone: nop")
            self.assertEqual(ref.pcs, [0, 1, 3])

    def test_distances(self):
        for name in ("MOVE-ST_call_d3_pad0", "MOVE-ST_ret_d3_pad0", "STP-CONV_jmp_d2_pad0",
                     "STP-DBLLD_indirect_d3_pad0", "BUTTERFLY-LD_jmp_d0_pad0",
                     "BUTTERFLY-LD_ret_d1_pad0", "BUTTERFLY-LD_call_d1_pad0",
                     "BUTTERFLY-LD_jmp_d3_pad5", "ADD-ST_indirect_d3_pad0", "LD-ADD_jmp_d3_pad0"):
            with self.subTest(name=name):
                case = self.cases[name]
                ref = Reference().run(case.source)
                image, frames = self.trace(case.source)
                check_control(case, image, ref, frames)
                diff = check_data(case, ref, self.sim)
                if diff:
                    risk, = self.sim.pipeline_risks.values()
                    self.assertEqual(risk["distance"], case.gap+1)
                    self.assertEqual(frames[risk["first_cycle"]].pc, risk["consumer"])
                    self.assertEqual(bool(image.warnings), "_jmp_" in name or "_call_" in name)

    def test_butterfly_address_and_data(self):
        # Change both operands and the unrelated load address. Check both
        # missed and misdirected writes, even if the LD result looks plausible.
        src = self.cases["BUTTERFLY-LD_jmp_d1_pad0"].source
        src = src.replace("9,99", "32,177").replace("dm0(9)", "dm0(32)").replace("20,4", "31,6")
        self.trace(src)
        risk, = self.sim.pipeline_risks.values()
        self.assertEqual((risk["code"], risk["distance"]), ("BUTTERFLY-LD", 3))
        self.assertEqual(int(self.sim.dm[1][0], 16), 31)
        self.assertEqual(int(self.sim.dm[1][32], 16), 37)
        self.trace(src.replace("target: ld", "target: nop\nnop\nnop\nld"))
        self.assertFalse(self.sim.pipeline_risks)
        self.assertEqual(int(self.sim.frame.values[3], 16), 177)
        self.assertEqual(int(self.sim.dm[1][0], 16), 37)
        self.assertNotIn(32, self.sim.dm[1])

    def test_untaken_and_flushed(self):
        src = self.cases["MOVE-ST_jmp_d3_pad0"].source
        for jump in ("jmp.d3.eq", "jmp.d0"):
            image, _ = self.trace(src.replace("jmp.d3", jump))
            self.assertEqual(bool(image.warnings), jump == "jmp.d3.eq")
            self.assertFalse(self.sim.pipeline_risks)

    def test_implicit_stack_and_stores(self):
        for case in agu_cases():
            if case.gap not in (2, 4, 5):
                continue
            with self.subTest(name=case.name):
                image = assemble(case.source)
                self.sim.reset(image)
                list(self.sim.run(case.checkpoint))
                self.sim.verify_dm()
                diff = check_data(case, Reference().run(case.source), self.sim)
                self.assertEqual(bool(diff), case.gap < 5)
                self.assertEqual(bool(image.warnings), bool(diff))
                if diff:
                    risk, = self.sim.pipeline_risks.values()
                    self.assertEqual(risk["code"], case.pair)

    def test_other_address_generator_users(self):
        for op in ("call.d2 r21", "mulld acr1,r1,r2,r4,dm1(ar2++)", "muldblld acr2,r1,r2,r4,r5",
                   "conv acr0,dm0(ar0),dm1(ar1)", "addlst r4,r2.h,acr0,dm0(ar2++),r1",
                   "butterfly.s7 4,4", "sublst r4,r2.l,acr0,dm0(ar2++),r1", "ld r2,dm1(88)",
                   "mul acr1,r1,r2", "jmp r21", "set ar2,8"):
            with self.subTest(op=op):
                source = "butterfly.s7 4,4\n" + "nop\n"*4
                conflict = op.split()[0] not in ("mul", "jmp", "set")
                self.assertEqual(bool(assemble(source+op).warnings), conflict)
                self.assertFalse(assemble(source+"nop\n"+op).warnings)

    def test_repeat_count_and_reset(self):
        src = (".reg r8,4\n.reg r12,17\nloop: jmp.d3 sink\nnop\nnop\nmove.s7 r12,acr1\n"
               "nop\nnop\nsink: st dm1(29),r12\nadd r8,r8,-1\njmp.ne loop\nnop")
        self.trace(src)
        risk, = self.sim.pipeline_risks.values()
        self.assertEqual((risk["code"], risk["count"], risk["producer"], risk["consumer"]),
                         ("MOVE-ST", 4, 3, 6))
        image, _ = self.trace(src.replace("29),r12", "29),r13"))
        self.assertFalse(image.warnings)
        self.assertFalse(self.sim.pipeline_risks)

    def test_butterfly_immediate_bus(self):
        setup = (".dm0 0,10,2\n.dm1 0,20,4\nset ar1,1\nset stp1,1\nset r27,1\n"
                 "nop\nbutterfly.s7 4,4\n")
        for distance in range(1, 7):
            with self.subTest(distance=distance):
                src = setup + "nop\n"*(distance-1) + "addn r6,r6,11\n" + "nop\n"*6
                raw, frames = self.trace(src)
                hazard = distance in (3, 4)
                self.assertEqual(bool(raw.warnings), hazard)
                self.assertEqual([r["code"] for r in self.sim.pipeline_risks.values()],
                                 ["BUTTERFLY-IMM"] if hazard else [])
                self.assertEqual([(a, int(v, 16)) for f in frames for b, a, w, v in f.accesses if b and w],
                                 [(11 if distance == 3 else 0, 24), (12 if distance == 4 else 1, 16)])
                image = assemble_scheduled(src)
                self.assertEqual(sum(image.padding.values()), 5-distance if hazard else 0)
                self.sim.reset(image)
                list(self.sim.run(60))
                self.assertEqual(self.sim.dm[1], {0: "000018", 1: "000010"})
                self.assertEqual(int(self.sim.frame.values[6], 16), 11)
                self.assertFalse(self.sim.pipeline_risks)

    def test_butterfly_immediate_encodings(self):
        prefix = "butterfly.s7 4,4\nnop\nnop\n"
        for op in ("add r6,r1,r3", "add r6,r1,0", "set r4,0", "cmp r2,0", "asl r1,r2,0", "jmp r4"):
            with self.subTest(op=op):
                self.assertFalse(assemble_scheduled(prefix+op).padding)
        for op in ("set r4,22", "set ar1,5", "subn r1,-1,r3", "cmp r4,4096", "asl r1,r2,3",
                   "setb fl0,0", "clrb fl0,1", "andf 3", "jmp done", "sleep 6"):
            with self.subTest(op=op):
                self.assertEqual(assemble_scheduled(prefix+op+"\ndone: nop").padding, {4: 2})
        # Two flush clocks after the final slot charge against the reservation.
        image = assemble_scheduled("jmp.d1 target\nbutterfly.s7 4,4\nnop\nnop\ntarget: addn r5,r5,9")
        self.assertEqual(image.padding, {5: 2})

    def test_cli_indirect(self):
        with tempfile.TemporaryDirectory(dir=TOOLS) as tmp:
            asm, out = Path(tmp)/"path.asm", Path(tmp)/"result.json"
            asm.write_text(self.cases["MOVE-ST_indirect_d3_pad0"].source, encoding="utf8")
            err = io.StringIO()
            with patch("sys.argv", ["asip.py", str(asm), "--schedule", "--json", str(out)]), \
                    redirect_stderr(err), redirect_stdout(io.StringIO()):
                self.assertEqual(asip.run(), 0)
            result = json.loads(out.read_text(encoding="utf8"))
            self.assertFalse(result["pipeline_risks"])
            self.assertEqual(result["schedule"]["added_nops"], 1)
            self.assertEqual(result["dm"][0]["0001"], "00003F")
            self.assertEqual(result["registers"]["R3"], "00003F")
