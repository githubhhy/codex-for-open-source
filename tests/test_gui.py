"""Exercise real Tk callbacks against the RTL without showing a desktop window."""
import tkinter as tk
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from sim.gui import CYCLE, INSTRUCTION, Debugger, EXAMPLES, fmt


class TestUI(unittest.TestCase):
    def test_number_display(self):
        self.assertEqual(fmt("FFFFFF", "有符号"), "-1")
        self.assertEqual(fmt("80000000000000", "有符号"), str(-(1 << 55)))
        self.assertEqual(fmt("FFFF", "无符号"), "65535")
        self.assertEqual(fmt("XXX0", "有符号"), "XXX0")

    def debugger(self, path=None, memory="macro"):
        # A compiler failure must not leave a hidden modal dialog blocking CI.
        dialog = patch("sim.gui.messagebox.showerror", side_effect=lambda title, msg: self.fail(f"{title} · {msg}"))
        dialog.start()
        self.addCleanup(dialog.stop)
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        self.addCleanup(root.destroy)
        app = Debugger(root, path, memory)
        self.addCleanup(lambda: app.sim.close() if app.sim else None)
        root.update()
        return app

    def test_preview_then_stop_at_writeback(self):
        app = self.debugger(EXAMPLES / "step.asm", "compare")
        for clk, reg, value in ((1, 0, 5), (2, 1, 10), (3, 2, 15)):
            app.step_instruction()
            self.assertEqual(app.sim.frame.cycle, clk)
            self.assertIn(f"CLK {clk+3}  R{reg}={value:06X}", app.result_text["text"])
            self.assertEqual(app.regs[reg][2]["text"], f"{value:06X}")
            self.assertEqual(app.sim.frame.values[reg], "000000")
        self.assertEqual(app.sim.read_dm(1, 8), "000000")
        self.assertEqual(app.result_button["state"], "normal")
        app.mode.set("有符号")
        app.render()
        self.assertIn("R2=15", app.result_text["text"])
        app.bp.add(app.sim.program.lines[4])
        app.result_button.invoke()
        self.assertEqual(app.debug_mode, CYCLE)
        self.assertEqual(app.sim.frame.cycle, 4)
        self.assertIn("断点暂停", app.status["text"])
        self.assertEqual(app.cells[8][2]["text"], "0")
        app.to_result()
        self.assertEqual(app.sim.frame.cycle, 6)
        self.assertEqual(app.regs[2][2]["text"], "15")
        self.assertEqual(app.cells[8][2]["text"], "15")
        self.assertIn("R2=00000F (行4)", app.trace.get("1.0", "end"))
        self.assertEqual(app.result_button["state"], "disabled")
        app.step_instruction()
        self.assertTrue(app.sim.reason)
        self.assertEqual(app.regs[3][2]["text"], "15")

    def test_pipeline_detail_tracks_visible_clock_in_both_modes(self):
        app = self.debugger(EXAMPLES / "01_sum.asm", "compare")
        app.root.attributes("-alpha", 0)
        app.root.geometry("1070x640")
        app.root.deiconify()
        app.root.update()
        app.mode.set("有符号")
        tabs = app.stage_buttons
        for _ in range(5):
            app.single_step()
        frame = app.sim.frame
        self.assertIn("PC_REG 0006", app.counter["text"])
        for tab, text in zip(tabs, ("0006  ST", "0005  ADD", "0004  LD", "0003  SET", "0002  SET",
                                   "—", "—", "—")):
            self.assertIn(text, tab["text"])
        for i, text in enumerate(("FETCH=0007", "IR=41800100", "第 9 行", "ALU 总线", "MAC 总线",
                                  "长写回通路选择=0", "无访存", "没有 R 或 ACR 写回")):
            tabs[i].invoke()
            self.assertIn(text, app.stage_detail["text"])
        tabs[2].invoke()
        app.root.update()
        height = app.editor.winfo_height()
        app.pipeline_toggle.invoke()
        app.root.update()
        self.assertFalse(app.pipeline_visible)
        self.assertGreater(app.editor.winfo_height(), height)
        app.mode_buttons[CYCLE].invoke()
        self.assertIs(app.sim.frame, frame)
        app.single_step()
        app.pipeline_toggle.invoke()
        app.root.update()
        self.assertTrue(app.pipeline_bar.winfo_ismapped())
        self.assertIn("操作数 A=0    B=3", app.stage_detail["text"])
        self.assertIn("第 10 行", app.stage_detail["text"])
        tabs[6].invoke()
        self.assertIn("DM0[0000] 读取 3", app.stage_detail["text"])
        app.single_step()
        tabs[3].invoke()
        self.assertIn("ALU 总线=3", app.stage_detail["text"])
        app.single_step()
        tabs[7].invoke()
        self.assertIn("R2=3（第 9 行，CLK 4 译码）", app.stage_detail["text"])
        app.single_step()
        tabs[1].invoke()
        self.assertIn("冲刷", tabs[1]["text"])
        self.assertIn("PC 0004", app.counter["text"])
        self.assertIn("冲刷=1", app.stage_detail["text"])
        app.editor.insert("end", "\nnop")
        app.root.update()
        self.assertTrue(all("—" in tab["text"] for tab in tabs))
        self.assertEqual(app.stage_detail["text"], "")
        self.assertTrue(app.reload())
        self.assertEqual(app.sim.frame.cycle, -6)
        for _ in range(6):
            app.single_step()
        self.assertIn("0000  SET", tabs[1]["text"])
        self.assertIn("—", tabs[2]["text"])

    def test_cycle_reset_step_from_assertion_and_stop_at_first_breakpoint(self):
        app = self.debugger(EXAMPLES / "01_sum.asm", "compare")
        self.assertEqual((app.sim.frame.cycle, app.pc_line), (0, 3))
        app.mode_buttons[CYCLE].invoke()
        self.assertEqual(app.sim.frame.cycle, 0)  # mode alone preserves the stop
        app.bp.add(3)
        self.assertTrue(app.reload())
        app.stage_buttons[1].invoke()
        for clk in range(-6, 0):
            self.assertIn(f"CLK {clk} ", app.counter["text"])
            self.assertIn("PC ----", app.counter["text"])
            self.assertIn("DECODE ----", app.counter["text"])
            self.assertIsNone(app.pc_line)
            self.assertIn("启动 NOP", app.stage_buttons[1]["text"])
            self.assertIn("暂无程序指令译码", app.stage_detail["text"])
            self.assertIn("RST_N=" + str(int(clk >= -2)), app.result_text["text"])
            self.assertEqual(app.cells[0][1]["text"], "XXXXXX" if clk < -2 else "000003")
            self.assertEqual("0000  SET" in app.stage_buttons[0]["text"], clk == -1)
            self.assertEqual(app.result_button["state"], "disabled")
            app.step_button.invoke()
        self.assertEqual((app.sim.frame.cycle, app.pc_line), (0, 3))
        self.assertIn("FETCH 0002  DECODE 0000  IR 02440000", app.counter["text"])
        self.assertIn("0001  SET", app.stage_buttons[0]["text"])
        self.assertIn("0000  SET", app.stage_buttons[1]["text"])
        records = app.trace.get("1.0", "end-1c").splitlines()
        self.assertEqual([int(s.split()[0]) for s in records], list(range(-6, 1)))
        self.assertTrue(app.reload())
        app.speed.set("全速")
        app.advance("run")
        self.assertEqual((app.sim.frame.cycle, app.pc_line), (0, 3))
        self.assertIn("断点暂停", app.status["text"])
        self.assertIsNone(app.last_issued)
        app.mode_buttons[INSTRUCTION].invoke()
        app.single_step()
        self.assertEqual(app.sim.frame.cycle, 1)
        self.assertEqual(app.preview.issued, 0)

    def test_switch_in_startup_and_explicit_nop(self):
        app = self.debugger(memory="fast")
        app.mode_buttons[CYCLE].invoke()
        app.replace(".dm1 0,42\nnop\nset r1,7", None)
        app.advance("run")  # rate-limited cycle run advances one clock
        self.assertEqual(app.sim.frame.cycle, -5)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "startup.csv"
            for value in ("XXXXXX", "00002A"):
                with patch("sim.gui.filedialog.asksaveasfilename", return_value=str(path)):
                    app.export_dm()
                self.assertEqual(path.read_text("utf8").splitlines()[1].split(",")[2], "0x" + value)
                if value == "XXXXXX":
                    for _ in range(3):
                        app.step_cycle()
        app.mode_buttons[INSTRUCTION].invoke()
        self.assertEqual(app.sim.frame.cycle, -2)
        app.single_step()
        self.assertEqual((app.preview.line, app.preview.issued, app.sim.frame.cycle), (2, 0, 1))
        self.assertIn("NOP", app.result_text["text"])
        self.assertEqual(app.regs[1][2]["text"], "000000")
        app.reload()
        self.assertEqual(app.sim.frame.cycle, 0)
        self.assertIn("0000  NOP", app.stage_buttons[1]["text"])

    def test_hover_and_sr_bank_use_the_active_mode(self):
        app = self.debugger(EXAMPLES / "01_sum.asm", "fast")
        app.root.attributes("-alpha", 0)
        app.root.geometry("1070x640")
        app.root.deiconify()
        app.root.update()
        app.mode.set("有符号")
        for _ in range(5):
            app.single_step()
        app.regtabs[1].invoke()
        app.root.update()
        for i, name in ((2, "AR2"), (4, "SP"), (12, "FL0"), (14, "LOOPN"), (31, "VOLUME_CTRL")):
            self.assertEqual(app.regs[i][1]["text"], f"SR{i}  {name}")
        for box, name, _ in app.regs:
            self.assertGreaterEqual(name.winfo_width(), name.winfo_reqwidth(), name["text"])

        def hover(pos):
            app.editor.see(pos)
            app.root.update()
            x, y, _, _ = app.editor.bbox(pos)
            app.editor.event_generate("<Motion>", x=x+1, y=y+1)
            return app.reg_hint["text"]

        self.assertIn("SR2  AR2 = 1", hover("9.17"))
        app.select_debug_mode(CYCLE)
        self.assertIn("SR2  AR2 = 0", app.reg_hint["text"])
        self.assertIn("R2 = 0", hover("9.8"))
        app.select_debug_mode(INSTRUCTION)
        self.assertIn("R2 = 3", app.reg_hint["text"])
        app.replace("set SR4, 256\nmove r5, sp\n; r5", None)
        app.single_step()
        app.root.update()
        for pos in ("1.4", "2.9"):
            self.assertIn("SR4  SP = 256", hover(pos))
        self.assertNotIn("R5 =", hover("3.2"))

    def test_fir_repeat_preview_result_and_run(self):
        app = self.debugger(EXAMPLES / "fir_q12_ordered.asm", "compare")
        app.mode.set("有符号")
        # F11 visits each dynamic MAC, even though all four share the same PC.
        for _ in range(5):
            app.step_instruction()
        for value in (14336, 10240, 8704, -9728):
            app.step_instruction()
            self.assertIn("mac acr0", app.next_text["text"])
            app.step_instruction()
            self.assertIn(f"ACR0={value}", app.result_text["text"])
            self.assertIn("dblld" if value != -9728 else "postop", app.next_text["text"])
        app.step_instruction()  # POSTOP
        app.step_instruction()  # MOVE
        self.assertIn("set r7, 1", app.next_text["text"])
        self.assertIn("CLK 19  R3=-3", app.result_text["text"])
        self.assertEqual(app.regs[3][2]["text"], "-3")
        self.assertEqual(app.sim.frame.values[3], "000000")
        app.to_result()
        self.assertEqual(app.sim.frame.cycle, 19)
        self.assertEqual(app.regs[3][2]["text"], "-3")
        self.assertEqual(app.cells[8][2]["text"], "-3")
        app.speed.set("全速")
        app.run()
        for _ in range(100):
            app.root.update()
            if app.job is None:
                break
            app.root.after(1)
        self.assertTrue(app.sim.reason)
        self.assertEqual(app.sim.frame.cycle, 27)
        self.assertEqual(app.regs[4][2]["text"], "1")
        self.assertEqual(app.regs[5][2]["text"], "0")

    def test_unmodified_dual_load_and_edit_invalidation(self):
        app = self.debugger(EXAMPLES / "writeback_hazard.asm", "fast")
        self.assertFalse(app.sim.program.padding)
        self.assertIn("可能漏写", app.status["text"])
        for _ in range(5):
            app.step_instruction()
        self.assertEqual(app.sim.frame.pc, 5)
        app.step_instruction()
        self.assertEqual(app.sim.frame.pc, 6)
        self.assertIn("第 15 行 · PC 0006", app.next_text["text"])
        self.assertIn("dblld", app.next_text["text"])
        self.assertNotIn("补拍", app.trace.get("1.0", "end"))
        self.assertFalse(app.sim.first_risk)
        self.assertIn("R3=00003F", app.result_text["text"])
        app.step_instruction()
        self.assertIn("R4=000021", app.result_text["text"])
        self.assertIn("第 15 行 · PC 0006", app.result_title["text"])
        self.assertIn("dblld r4,dm0(ar0),r5,dm1(ar1)", app.result_title["text"])
        self.assertIn("R5 未写回", app.result_text["text"])
        self.assertIn("000017", app.result_text["text"])
        self.assertIn("第 16 行 · PC 0007", app.next_text["text"])
        self.assertIn("P6-DUAL", app.status["text"])
        self.assertIn("第 14 行 → 第 15 行", app.trace.get("1.0", "end"))
        app.editor.insert("end", "\nnop")
        app.root.update()
        self.assertIsNone(app.preview)
        self.assertEqual(app.next_text["text"], "等待汇编")
        app.to_result()
        self.assertEqual(app.sim.frame.pc, 7)
        app.step_cycle()
        self.assertEqual(app.sim.frame.cycle, -5)  # edited program reloaded in cycle mode
        for _ in range(6):
            app.step_cycle()
        self.assertEqual(app.sim.frame.cycle, 1)
        self.assertEqual(app.sim.frame.values[5], "000017")
        self.assertFalse(app.sim.first_risk)

    def test_store_uses_old_data_and_export_keeps_original_pc(self):
        app = self.debugger(EXAMPLES / "fir_q12.asm", "compare")
        app.mode.set("有符号")
        for _ in range(15):
            app.step_instruction()
        self.assertIn("CLK 19  R3=-3", app.result_text["text"])
        self.assertIn("第 18 行 · PC 0009", app.next_text["text"])
        self.assertEqual(app.regs[3][2]["text"], "-3")
        self.assertEqual(app.sim.frame.values[3], "000000")
        app.step_instruction()
        self.assertIn("CLK 17  DM1[0008]=0", app.result_text["text"])
        self.assertIn("st dm1(8), r3", app.result_title["text"])
        self.assertIn("MOVE-ST", app.status["text"])
        self.assertIn("cmp r3, 0", app.next_text["text"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.hex"
            with patch("sim.gui.filedialog.asksaveasfilename", return_value=str(path)):
                app.export()
            words = path.read_text("ascii").splitlines()
            self.assertEqual(len(words), 13)
            self.assertEqual(words[8:10], ["00C61700", "34470008"])
        while not app.sim.reason:
            app.step_instruction()
        self.assertEqual(app.sim.frame.cycle, 26)
        self.assertEqual(app.regs[3][2]["text"], "-3")
        self.assertEqual(app.cells[8][2]["text"], "0")
        self.assertIn("执行结束", app.next_text["text"])
        self.assertIn("MOVE-ST", app.status["text"])

    def test_next_instruction_tracks_real_control_flow(self):
        app = self.debugger(EXAMPLES / "step.asm", "compare")
        for src, expected in (
            ("jmp.d2 t\nset r1,1\nset r2,2\nset r3,3\nt: set r4,4", [(1, 1, 2), (2, 2, 3), (4, 4, 5)]),
            ("jmp.eq t\nset r1,1\nt: nop", [(4, 1, 2), (5, 2, 3)]),
            ("set sp,12\ncall s\njmp end\ns: ret\nend: nop", [(1, 1, 2), (5, 3, 4), (10, 2, 3), (14, 4, 5)]),
            (".reg r1,3\nrep 1,r1\naddn r2,r2,1\nnop", [(1, 1, 3), (2, 1, 3), (3, 1, 3), (4, 2, 4)]),
            ("jmp r1\n.reg r1,7\n.org 7\nmovel acr0,r1:r2", [(4, 7, 4)]),
            ("nop\n.org 5\nset r0,9", [(5, 5, 3)]),
        ):
            with self.subTest(src=src):
                app.replace(src, None)
                for clk, pc, line in expected:
                    app.step_instruction()
                    self.assertEqual((app.sim.frame.cycle, app.sim.frame.pc), (clk, pc))
                    self.assertIn(f"第 {line} 行 · PC {pc:04X}", app.next_text["text"])
                    self.assertEqual(app.pc_line, line)
                    if src.startswith("jmp.d2") and clk == 1:
                        self.assertIn("转移后 PC=0004", app.result_text["text"])
                        self.assertIn("set r1,1", app.next_text["text"])
                app.step_instruction()
                self.assertTrue(app.sim.reason)
                self.assertIn("执行结束", app.next_text["text"])

    def test_preview_fault_keeps_valid_frames_and_breakpoint(self):
        app = self.debugger(EXAMPLES / "step.asm", "fast")
        core = app.sim._core
        step = core.step

        def fault_at_four():
            if core.frame.cycle == 3:
                raise RuntimeError("模拟端口异常")
            return step()

        with patch.object(core, "step", side_effect=fault_at_four):
            app.step_instruction()
            self.assertEqual(app.sim.frame.cycle, 1)
            self.assertIn("预览不完整", app.result_text["text"])
            app.bp.add(app.sim.program.lines[2])
            app.speed.set("全速")
            app.advance("run")
            self.assertEqual(app.sim.frame.cycle, 2)
            self.assertIn("断点暂停", app.status["text"])
            app.advance("run")
            self.assertEqual(app.sim.frame.cycle, 3)
            self.assertIn("CLK 000003", app.counter["text"])
            self.assertIn("CLK 4 · 模拟端口异常", app.status["text"])
        app.step_instruction()
        self.assertEqual(app.sim.frame.cycle, 1)
        self.assertIn("CLK 4  R0=000005", app.result_text["text"])

    def test_butterfly_two_pairs_of_stores(self):
        app = self.debugger(EXAMPLES / "05_butterfly.asm", "fast")
        for _ in range(6):
            app.step_instruction()
        first, second = app.result_text["text"].splitlines()
        self.assertIn("DM0[0000]=00000C", first)
        self.assertIn("DM1[0000]=000018", first)
        self.assertIn("DM0[0001]=000008", second)
        self.assertIn("DM1[0001]=000010", second)
        self.assertEqual(app.cells[1][2]["text"], "000010")
        self.assertEqual(app.sim.read_dm(1, 1), "000004")
        app.to_result()
        self.assertEqual(app.sim.frame.cycle, app.preview.target)
        self.assertEqual(app.cells[1][2]["text"], "000010")

    def test_mode_switch_keeps_same_clock_and_pc_in_sum(self):
        app = self.debugger(EXAMPLES / "01_sum.asm", "compare")
        app.mode.set("有符号")
        self.assertEqual(app.debug_mode, INSTRUCTION)
        for _ in range(5):
            app.step_button.invoke()
        frame = app.sim.frame
        self.assertEqual((frame.cycle, frame.pc, app.pc_line), (5, 5, 10))
        self.assertIn("add r0, r0, r2", app.next_text["text"])
        self.assertEqual([cell[2]["text"] for cell in app.regs[:3]], ["0", "4", "3"])
        self.assertEqual(app.cells[0][2]["text"], "0")
        self.assertIn("CLK 8  R2=3", app.result_text["text"])
        app.select_bank(1)
        self.assertEqual(app.regs[2][2]["text"], "1")
        app.mode_buttons[CYCLE].invoke()
        self.assertIs(app.sim.frame, frame)
        self.assertEqual(app.regs[2][2]["text"], "0")
        app.select_bank(0)
        self.assertEqual(app.regs[2][2]["text"], "0")
        self.assertEqual(app.pc_line, 10)
        app.mode_buttons[INSTRUCTION].invoke()
        self.assertIs(app.sim.frame, frame)
        self.assertEqual(app.regs[2][2]["text"], "3")
        app.step_button.invoke()
        self.assertEqual(app.regs[0][2]["text"], "3")
        self.assertEqual(app.cells[0][2]["text"], "0")
        app.step_button.invoke()
        self.assertEqual(app.cells[0][2]["text"], "3")
        app.mode_buttons[CYCLE].invoke()
        self.assertEqual(app.cells[0][2]["text"], "0")
        self.assertEqual(app.regs[2][2]["text"], "0")
        app.step_button.invoke()
        self.assertEqual(app.sim.frame.cycle, 8)
        self.assertEqual(app.cells[0][2]["text"], "3")
        self.assertEqual(app.regs[2][2]["text"], "3")
        self.assertEqual(app.regs[0][2]["text"], "0")
        app.step_button.invoke()  # JMP, first flush
        self.assertTrue(app.sim.frame.bubble)
        self.assertEqual(app.sim.frame.cycle, 9)
        self.assertEqual(app.pc_line, 9)
        self.assertIn("PC 0004", app.counter["text"])
        self.assertIn("DECODE ----", app.counter["text"])
        app.mode_buttons[INSTRUCTION].invoke()
        self.assertEqual(app.sim.frame.cycle, 9)
        app.step_button.invoke()  # execute the indicated LD on the next iteration
        self.assertEqual((app.pc_line, app.sim.frame.cycle), (10, 13))
        self.assertEqual(app.regs[2][2]["text"], "5")
        self.assertEqual(app.regs[1][2]["text"], "3")

    def test_pc_arrow_and_breakpoint_are_separate(self):
        app = self.debugger(EXAMPLES / "step.asm", "fast")
        # Lay the editor out without displaying a window on the desktop.
        app.root.attributes("-alpha", 0)
        app.root.deiconify()
        app.root.update()
        app.bp.add(2)
        app.draw_lines()
        self.assertNotIn("pc", app.editor.tag_names())
        def arrow_y():
            arrow, = app.gutter.find_withtag("pc_arrow")
            bounds = app.gutter.bbox(arrow)
            return (bounds[1]+bounds[3])/2
        first_y = arrow_y()
        point, = app.gutter.find_withtag("breakpoint")
        self.assertNotIn(app.gutter.find_withtag("pc_arrow")[0],
                         app.gutter.find_overlapping(*app.gutter.bbox(point)))
        self.assertEqual(app.pc_line, 2)
        app.step_button.invoke()
        self.assertGreater(arrow_y(), first_y)
        self.assertEqual(app.pc_line, 3)
        app.reload()
        self.assertEqual(arrow_y(), first_y)
        app.editor.insert("end", "\nnop")
        app.root.update()
        self.assertFalse(app.gutter.find_withtag("pc_arrow"))
        app.reload()
        while not app.sim.reason:
            app.single_step()
        self.assertFalse(app.gutter.find_withtag("pc_arrow"))

    def test_mode_at_breakpoint_and_csv(self):
        app = self.debugger(EXAMPLES / "01_sum.asm", "fast")
        app.bp.add(12)
        app.speed.set("全速")
        app.advance("run")
        self.assertEqual(app.pc_line, 12)
        self.assertEqual(app.regs[0][2]["text"], "000003")
        self.assertEqual(app.regs[1][2]["text"], "000004")
        self.assertEqual(app.regs[2][2]["text"], "000003")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dm.csv"
            for mode, value in ((INSTRUCTION, 3), (CYCLE, 0), (INSTRUCTION, 3)):
                app.mode_buttons[mode].invoke()
                self.assertEqual(app.sim.frame.cycle, 7)
                self.assertEqual(app.cells[0][2]["text"], f"{value:06X}")
                with patch("sim.gui.filedialog.asksaveasfilename", return_value=str(path)):
                    app.export_dm()
                self.assertEqual(path.read_text("utf8").splitlines()[1], f"0x0000,0x000003,0x{value:06X}")
        app.advance("run")
        self.assertEqual(app.sim.frame.cycle, 15)
        self.assertEqual(app.regs[0][2]["text"], "000008")
        self.assertEqual(app.cells[1][2]["text"], "000008")

    def test_interactive_session(self):
        app = self.debugger()
        root = app.root
        self.assertEqual(app.sim.frame.pc, 0)
        app.bp.add(app.sim.program.lines[4])
        app.speed.set("全速")

        def run_until_stop():
            app.run()
            for _ in range(1000):
                root.update()
                if app.job is None:
                    break
                root.after(1)
            self.assertIsNone(app.job)

        run_until_stop()
        self.assertEqual(app.sim.frame.pc, 4)
        app.step_instruction()
        self.assertEqual(app.sim.frame.pc, 5)
        app.bp.clear()
        run_until_stop()
        self.assertEqual(app.cells[3][2]["text"], "000010")
        self.assertEqual(app.regs[4][2]["text"], "000010")
        app.open(EXAMPLES / "02_dot_product.asm")
        app.step_cycle()
        self.assertEqual(app.sim.frame.cycle, 1)
        app.run()
        app.pause()
        self.assertIsNone(app.job)
        app.editor.delete("1.0", "end")
        app.editor.insert("1.0", "set r0, -1\nset ar0,0x30")
        root.update()
        self.assertIsNone(app.loaded)
        run_until_stop()
        self.assertEqual(app.regs[0][2]["text"], "FFFFFF")
        app.select_bank(1)
        self.assertEqual(app.regs[0][2]["text"], "0030")
        app.memory.set("compare")
        app.x_dm.set(True)
        self.assertTrue(app.reload())
        self.assertEqual(app.cells[0][1]["text"], "XXXXXX")
        run_until_stop()
        self.assertIn("逐拍对比一致", app.status["text"])
        self.assertEqual(app.regs[0][2]["text"], "0030")
        app.editor.insert("end", "\nnot_an_opcode")
        root.update()
        self.assertFalse(app.reload())
        self.assertIn("第 3 行", app.status["text"])

