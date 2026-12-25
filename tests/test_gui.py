"""Exercise real Tk callbacks against the RTL without showing a desktop window."""
import tkinter as tk
import unittest
from unittest.mock import patch
from sim.gui import Debugger, EXAMPLES, fmt


class TestUI(unittest.TestCase):
    def test_number_display(self):
        self.assertEqual(fmt("FFFFFF", "有符号"), "-1")
        self.assertEqual(fmt("80000000000000", "有符号"), str(-(1 << 55)))
        self.assertEqual(fmt("FFFF", "无符号"), "65535")
        self.assertEqual(fmt("XXX0", "有符号"), "XXX0")

    def test_interactive_session(self):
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
        app = Debugger(root)
        self.addCleanup(lambda: app.sim.close() if app.sim else None)
        root.update()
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

