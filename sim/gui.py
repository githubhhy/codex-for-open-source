"""Local, dependency-free Tk debugger for the ASIP RTL bridge."""
import re
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path

from .assembler import ROOT, assemble, AssemblyError
from .engine import Simulation, NAMES, MODES

NAVY = "#12263d"
TEAL = "#087969"
PAPER = "#ffffff"
GRAY = "#e6edf3"
MUTED = "#526a81"
RED = "#b13642"
ACTIVE = "#c9f5e6"
MONO = ("Consolas", -16)
UI = ("Microsoft YaHei UI", -14)
EXAMPLES = ROOT / "examples"


def label(parent, text="", bg=PAPER, fg=NAVY, font=UI, **kw):
    return tk.Label(parent, text=text, bg=bg, fg=fg, font=font, bd=0, **kw)


def button(parent, text, fn, bg=GRAY, fg=NAVY):
    return tk.Button(parent, text=text, command=fn, font=UI, bg=bg, fg=fg,
                     activebackground="#b9dfda", activeforeground=NAVY,
                     bd=0, padx=12, pady=6, cursor="hand2", relief="flat")


def fmt(value, mode):
    if mode == "HEX" or not re.fullmatch("[0-9A-F]+", value):
        return value
    v = int(value, 16)
    width = len(value) * 4
    if mode == "有符号" and v >= 1 << (width - 1):
        v -= 1 << width
    return str(v)


class Debugger:
    def __init__(self, root, path=None, memory="macro", x_dm=False):
        self.root = root
        w, h = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{min(w-36,1460)}x{min(h-90,900)}")
        root.minsize(1070, 640)
        root.configure(bg=GRAY)
        root.option_add("*Font", UI)
        self.sim = self.loaded = self.path = self.job = None
        self.saved = ""
        self.bp = set()
        self.mode = tk.StringVar(value="HEX")
        self.memory = tk.StringVar(value=memory)
        self.x_dm = tk.BooleanVar(value=x_dm)
        self.speed = tk.StringVar(value="5 Hz")
        self.bank = 0
        self.base = 0
        self.follow = tk.BooleanVar(value=True)
        self.trace_size = 0
        self.bp_hit = None
        self.make_menu()
        self.make_toolbar()
        self.make_footer()
        body = tk.Frame(root, bg=GRAY)
        body.pack(fill="both", expand=True, padx=10, pady=9)
        body.rowconfigure(0, weight=1)
        for col, weight in enumerate((41, 32, 27)):
            body.columnconfigure(col, weight=weight, uniform="panel")
        self.panels = []
        for col in range(3):
            panel = tk.Frame(body, bg=PAPER)
            panel.grid(row=0, column=col, padx=4, sticky="nsew")
            panel.grid_propagate(False)
            self.panels.append(panel)
        self.make_editor(self.panels[0])
        self.make_registers(self.panels[1])
        self.make_memory(self.panels[2])
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        for key, fn in (("<F5>", self.run), ("<F6>", self.pause), ("<F9>", self.toggle_bp),
                        ("<F10>", self.step_cycle), ("<F11>", self.step_instruction),
                        ("<Control-s>", self.save), ("<Control-o>", self.open),
                        ("<Control-Return>", self.reload)):
            root.bind(key, lambda e, f=fn: (f(), "break")[1])
        self.open(path or EXAMPLES / "01_sum.asm", initial=True)

    def make_menu(self):
        top = tk.Menu(self.root)
        file = tk.Menu(top, tearoff=False)
        file.add_command(label="新建", command=self.new)
        file.add_command(label="打开…     Ctrl+O", command=self.open)
        file.add_command(label="保存       Ctrl+S", command=self.save)
        file.add_command(label="另存为…", command=lambda: self.save(True))
        file.add_separator()
        file.add_command(label="导出 PM 机器码…", command=self.export)
        file.add_command(label="导出当前 DM0 / DM1…", command=self.export_dm)
        top.add_cascade(label="文件", menu=file)
        examples = tk.Menu(top, tearoff=False)
        titles = ["累计和与跳转", "双路载入与点积", "子程序与栈", "溢出与饱和", "复数蝶形运算"]
        for path, title in zip(sorted(EXAMPLES.glob("0*.asm")), titles):
            examples.add_command(label=title, command=lambda p=path: self.open(p))
        top.add_cascade(label="示例", menu=examples)
        models = tk.Menu(top, tearoff=False)
        for key, name in MODES.items():
            models.add_radiobutton(label=name, variable=self.memory, value=key, command=self.reload)
        models.add_separator()
        models.add_checkbutton(label="未初始化 DM 保留 X", variable=self.x_dm, command=self.reload)
        top.add_cascade(label="仿真模式", menu=models)
        top.add_command(label="指令手册", command=self.help)
        self.root.configure(menu=top)

    def make_toolbar(self):
        row = tk.Frame(self.root, bg=NAVY, padx=14, pady=12)
        row.pack(fill="x")
        label(row, "ASIP  /  DSP", NAVY, "#68ebca", ("Consolas", -21, "bold")).pack(side="left", padx=(0, 18))
        for text, fn in [("汇编 / 复位", self.reload), ("单拍  F10", self.step_cycle),
                         ("下一条  F11", self.step_instruction), ("运行  F5", self.run), ("暂停  F6", self.pause)]:
            button(row, text, fn, TEAL if fn == self.run else "#27415c", PAPER).pack(side="left", padx=3)
        for var, options, title in [(self.mode, ("HEX", "有符号", "无符号"), "数值"),
                                    (self.speed, ("1 Hz", "5 Hz", "20 Hz", "全速"), "速度")]:
            box = ttk.Combobox(row, textvariable=var, values=options, state="readonly", width=7, font=UI)
            box.pack(side="right", padx=(7, 10))
            if var is self.mode:
                box.bind("<<ComboboxSelected>>", lambda _: self.render())
            label(row, title, NAVY, "#cad9e8").pack(side="right")
        strip = tk.Frame(self.root, bg=PAPER, padx=16, pady=9)
        strip.pack(fill="x")
        self.counter = label(strip, "等待汇编", font=("Consolas", -17, "bold"))
        self.counter.pack(side="left")
        self.flags = {}
        for name in "MV MS MN MZ AV AC AN AZ".split():
            v = label(strip, name, GRAY, MUTED, ("Consolas", -15, "bold"), padx=7, pady=3)
            v.pack(side="right", padx=2)
            self.flags[name] = v
        label(strip, "FL0   ", fg=MUTED).pack(side="right")

    def make_footer(self):
        self.status = label(self.root, "", NAVY, PAPER, UI, anchor="w", padx=16, pady=6)
        self.status.pack(side="bottom", fill="x")
        bottom = tk.Frame(self.root, bg=PAPER)
        bottom.pack(side="bottom", fill="x", padx=14, pady=(0, 8))
        label(bottom, "周期轨迹     CLK       送入流水线的 PC / 指令字                  当拍寄存器变化和 DM 访问",
              fg=MUTED, anchor="w", padx=10, pady=4).pack(fill="x")
        self.trace = tk.Text(bottom, height=5 if self.root.winfo_screenheight() > 840 else 3,
                             font=("Consolas", -15), bg="#f6f9fb", fg=NAVY, bd=0, padx=10, pady=3,
                             wrap="none", state="disabled")
        self.trace.tag_configure("event", foreground=TEAL)
        scroll = ttk.Scrollbar(bottom, command=self.trace.yview)
        scroll.pack(side="right", fill="y")
        xscroll = ttk.Scrollbar(bottom, command=self.trace.xview, orient="horizontal")
        xscroll.pack(side="bottom", fill="x")
        self.trace.configure(yscrollcommand=scroll.set, xscrollcommand=xscroll.set)
        self.trace.pack(fill="both", expand=True)

    def make_editor(self, panel):
        bar = tk.Frame(panel, bg=PAPER, pady=7, padx=10)
        bar.pack(fill="x")
        self.file_label = label(bar, font=("Consolas", -16, "bold"))
        self.file_label.pack(side="left")
        label(bar, "点击行号切换断点", fg=MUTED).pack(side="right")
        self.gutter = tk.Canvas(panel, width=86, bg="#eff4f8", highlightthickness=0)
        self.gutter.pack(side="left", fill="y")
        self.gutter.bind("<Button-1>", self.toggle_bp)
        self.editor = tk.Text(panel, wrap="none", undo=True, maxundo=200, bd=0, padx=7, pady=6,
                              bg="#fcfdff", fg=NAVY, insertbackground=NAVY, font=MONO,
                              spacing1=3, spacing3=3, tabs=(36,))
        scroll = ttk.Scrollbar(panel, command=self.editor.yview)
        scroll.pack(side="right", fill="y")
        xs = ttk.Scrollbar(panel, command=self.editor.xview, orient="horizontal")
        xs.pack(side="bottom", fill="x")
        self.editor.configure(yscrollcommand=lambda a, b: (scroll.set(a, b), self.draw_lines()),
                              xscrollcommand=xs.set)
        self.editor.pack(fill="both", expand=True)
        self.editor.tag_configure("pc", background=ACTIVE)
        self.editor.tag_configure("err", background="#ffe0df")
        self.editor.tag_configure("comment", foreground="#688299")
        self.editor.tag_configure("op", foreground="#00699e")
        self.editor.tag_configure("target", foreground="#a35e0d")
        self.editor.tag_raise("sel")
        self.editor.bind("<<Modified>>", self.modified)
        self.editor.bind("<Configure>", lambda _: self.draw_lines())

    def make_registers(self, panel):
        row = tk.Frame(panel, bg=PAPER, pady=6)
        row.pack(fill="x")
        self.regtabs = []
        for i, text in enumerate(("通用寄存器  R", "特殊寄存器  SR")):
            tab = button(row, text, lambda k=i: self.select_bank(k))
            tab.pack(side="left", padx=6, expand=True, fill="x")
            self.regtabs.append(tab)
        table = tk.Frame(panel, bg=PAPER)
        table.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.regs = []
        for i in range(36):
            j = i % 16 if i < 32 else i - 16
            col = 0 if i < 16 or i >= 32 else 1
            table.rowconfigure(j, weight=1, uniform="row")
            table.columnconfigure(col, weight=1, uniform="col")
            box = tk.Frame(table)
            box.grid(row=j, column=col, sticky="nsew", padx=2, columnspan=2 if i >= 32 else 1)
            box.grid_propagate(False)
            name = label(box, font=("Consolas", -14, "bold"), fg=MUTED, anchor="w")
            value = label(box, font=MONO, anchor="e")
            value.pack(side="right", fill="y", padx=5)
            name.pack(side="left", fill="both", expand=True, padx=4)
            self.regs.append((box, name, value))
        self.select_bank(0)

    def select_bank(self, i):
        self.bank = i
        for j, tab in enumerate(self.regtabs):
            tab.configure(bg=TEAL if j == i else GRAY, fg=PAPER if j == i else NAVY)
        self.render()

    def make_memory(self, panel):
        bar = tk.Frame(panel, bg=PAPER, padx=8, pady=8)
        bar.pack(fill="x")
        label(bar, "数据存储器", font=("Microsoft YaHei UI", -15, "bold")).pack(side="left")
        tk.Checkbutton(bar, text="跟随访问", variable=self.follow, bg=PAPER, fg=MUTED,
                       activebackground=PAPER, font=UI).pack(side="right")
        row = tk.Frame(panel, bg=PAPER, padx=8)
        row.pack(fill="x")
        label(row, "起址  0x", fg=MUTED).pack(side="left")
        self.addr = tk.Entry(row, width=5, font=MONO, relief="solid", bd=1, justify="center")
        self.addr.insert(0, "0000")
        self.addr.bind("<Return>", lambda _: self.jump())
        self.addr.pack(side="left", padx=5)
        for text, fn in (("定位", self.jump), ("−16", lambda: self.jump(self.base-16)),
                         ("+16", lambda: self.jump(self.base+16))):
            button(row, text, fn).pack(side="left", padx=2)
        table = tk.Frame(panel, bg=PAPER)
        table.pack(fill="both", expand=True, padx=7, pady=6)
        self.cells = []
        for r in range(17):
            table.rowconfigure(r, weight=1, uniform="mem")
            cells = []
            for c, text in enumerate(("地址", "DM0", "DM1")):
                table.columnconfigure(c, weight=(2, 3, 3)[c], uniform="m")
                cell = label(table, text if not r else "", GRAY, MUTED if not c else NAVY,
                             UI if not r else MONO, width=1, height=1)
                cell.grid(row=r, column=c, sticky="nsew")
                cells.append(cell)
            if r:
                self.cells.append(cells)
        self.last_access = label(panel, "尚无访存", fg=TEAL, font=MONO, pady=8)
        self.last_access.pack(fill="x")

    def source(self):
        return self.editor.get("1.0", "end-1c")

    def say(self, message, error=False):
        self.status.configure(text=message.replace("\n", "  "), bg=RED if error else NAVY)

    def title(self):
        name = self.path.name if self.path else "untitled.asm"
        self.file_label.configure(text=name[:28] + (" *" if self.source() != self.saved else ""))
        model = MODES[self.memory.get()] + ("  ·  DM 初值 X" if self.x_dm.get() else "")
        self.root.title(f"{name}   |   ASIP DSP  ·  {model}")

    def modified(self, event):
        if not self.editor.edit_modified():
            return
        self.editor.edit_modified(False)
        self.title()
        if self.source() != self.loaded:
            self.pause()
            self.loaded = None
            self.editor.tag_remove("pc", "1.0", "end")
            self.editor.tag_remove("err", "1.0", "end")
            self.say("源码已修改，面板保留上次状态。运行或单步时自动重新汇编。")
        self.highlight()
        self.draw_lines()

    def highlight(self):
        for tag in ("op", "comment", "target"):
            self.editor.tag_remove(tag, "1.0", "end")
        for i, s in enumerate(self.source().splitlines(), 1):
            m = re.match(r"\s*(?:(\w+:)\s*)?([\w.]+)?", s)
            for n, tag in ((1, "target"), (2, "op")):
                if m[n]:
                    self.editor.tag_add(tag, f"{i}.{m.start(n)}", f"{i}.{m.end(n)}")
            comment = re.search(r";|//", s)
            if comment:
                self.editor.tag_add("comment", f"{i}.{comment.start()}", f"{i}.end")

    def draw_lines(self):
        self.gutter.delete("all")
        addresses = {v: k for k, v in self.sim.program.lines.items()} if self.loaded else {}
        idx = self.editor.index("@0,0")
        while info := self.editor.dlineinfo(idx):
            n = int(idx.split(".")[0])
            y = info[1] + info[3] / 2
            self.gutter.create_text(37, y, text=str(n), font=("Consolas", -13), anchor="e", fill=MUTED)
            if n in self.bp:
                self.gutter.create_oval(5, y-4, 13, y+4, fill=RED, outline="")
            if n in addresses:
                self.gutter.create_text(80, y, text=f"{addresses[n]:04X}", font=("Consolas", -14),
                                        anchor="e", fill=TEAL)
            idx = self.editor.index(f"{n+1}.0")

    def toggle_bp(self, e=None):
        line = int(self.editor.index(f"@0,{e.y}" if e else "insert").split(".")[0])
        self.bp.symmetric_difference_update({line})
        self.draw_lines()
        self.say("断点在该行进入译码时暂停。空行、注释和伪指令不触发。")

    def jump(self, addr=None):
        if addr is None:
            try:
                addr = int(self.addr.get(), 16)
                if not 0 <= addr <= 65535:
                    raise ValueError
            except ValueError:
                self.say("请输入 0000 到 FFFF 的十六进制地址", True)
                return
        self.follow.set(False)
        self.base = min(65520, max(0, addr))
        self.update_address()
        self.render()

    def update_address(self):
        self.addr.delete(0, "end")
        self.addr.insert(0, f"{self.base:04X}")

    def render(self, changes=None, accesses=()):
        if self.sim is None or not hasattr(self, "cells"):
            return
        f = self.sim.frame
        mode = self.mode.get()
        changes = f.changes if changes is None else changes
        pc = "----" if f.bubble else f"{f.pc:04X}"
        self.counter.configure(text=f"CLK {f.cycle:06d}    FETCH {f.fetch:04X}    DECODE {pc}    IR {f.word}")
        for i, (box, name, val) in enumerate(self.regs):
            idx = i + 36 if i < 32 and self.bank else i
            key = NAMES[idx]
            bg = ACTIVE if key in changes else ("#f2f6fa" if i % 2 == 0 else PAPER)
            box.configure(bg=bg)
            name.configure(text=key, bg=bg, font=("Consolas", -12 if len(key) > 10 else -14, "bold"))
            val.configure(text=fmt(f.values[idx], mode), bg=bg, fg=TEAL if key in changes else NAVY)
        for bit, v in enumerate(reversed(list(self.flags.values()))):
            nibble = f.values[48][-1-bit//4]
            bg = RED if nibble in "XZ" else (TEAL if int(nibble, 16) & (1 << (bit % 4)) else GRAY)
            v.configure(bg=bg, fg=MUTED if bg == GRAY else PAPER)
        if accesses:
            b, addr, wr, val = accesses[-1]
            note = " (未实装)" if 0x600 <= addr < 0x800 else ""
            self.last_access.configure(text=f"DM{b}[{addr:04X}] {'←' if wr else '→'} {val}{note}")
            if self.follow.get() and not self.base <= addr < self.base+16:
                self.base = addr & ~15
                self.update_address()
        touched = {(b, a): wr for b, a, wr, _ in accesses or f.accesses}
        for i, cells in enumerate(self.cells):
            a = self.base + i
            bg = "#f2f6fa" if i % 2 == 0 else PAPER
            cells[0].configure(text=f"{a:04X}", bg=bg)
            for b in (0, 1):
                color = {True: ACTIVE, False: "#ffedc6"}.get(touched.get((b, a)), bg)
                value = self.sim.read_dm(b, a)
                cells[b+1].configure(text=fmt(value, mode), bg=color)
        self.editor.tag_remove("pc", "1.0", "end")
        line = self.sim.program.lines.get(f.pm_address)
        if self.loaded and line and not f.bubble:
            self.editor.tag_add("pc", f"{line}.0", f"{line}.end+1c")
            if not self.editor.dlineinfo(f"{line}.0"):
                self.editor.see(f"{line}.0")
        self.draw_lines()

    def reload(self):
        self.pause()
        self.title()
        self.loaded = None
        self.editor.tag_remove("err", "1.0", "end")
        self.editor.tag_remove("pc", "1.0", "end")
        try:
            program = assemble(self.source())
            settings = self.memory.get(), self.x_dm.get()
            if self.sim is None or (self.sim.memory, self.sim.x_dm) != settings:
                new = Simulation(program, *settings)
                if self.sim is not None:
                    self.sim.close()
                self.sim = new
            else:
                self.sim.reset(program)
        except AssemblyError as exc:
            self.editor.tag_add("err", f"{exc.line}.0", f"{exc.line}.end+1c")
            self.editor.see(f"{exc.line}.0")
            self.say(str(exc), True)
            return False
        except (RuntimeError, OSError) as exc:
            self.say(str(exc), True)
            messagebox.showerror("仿真核加载失败", str(exc))
            return False
        self.loaded = self.source()
        self.bp_hit = None
        self.trace.configure(state="normal")
        self.trace.delete("1.0", "end")
        self.trace.configure(state="disabled")
        self.trace_size = 0
        self.last_access.configure(text="尚无访存")
        self.render()
        if program.warnings:
            self.say(program.warnings[0], True)
        else:
            self.say(f"{MODES[self.sim.memory]}    ·    已载入 {len(program.words)} 条指令    ·    浅绿为变化值，浅黄为读取    ·    译码后还需数拍才能写回")
        return True

    def ensure(self):
        return self.loaded == self.source() or self.reload()

    def advance(self, action):
        changes, accesses, records = {}, [], []
        deadline = time.monotonic() + 0.022
        try:
            while not self.sim.reason:
                prev = self.sim.frame
                n = self.sim.program.lines.get(prev.pm_address)
                if action == "run" and not prev.bubble and n in self.bp and prev.cycle != self.bp_hit:
                    self.bp_hit = prev.cycle
                    self.pause()
                    self.say(f"断点暂停    ·    第 {n} 行    ·    PC {prev.pc:04X}")
                    break
                f = self.sim.step()
                changes.update(f.changes)
                accesses.extend(f.accesses)
                delta = "  ".join(f"{k}={v}" for k, v in f.changes.items())
                for b, a, wr, v in f.accesses:
                    delta += f"  DM{b}[{a:04X}] {'←' if wr else '→'} {v}"
                pc = "----" if prev.bubble else f"{prev.pc:04X}"
                records.append((f"  {f.cycle:7d}       {pc}    {prev.word}       {delta}\n", bool(delta)))
                if action == "cycle" or (action == "instruction" and not f.bubble and
                                         f.pm_address in self.sim.program.words):
                    break
                if action == "run" and (self.speed.get() != "全速" or time.monotonic() >= deadline):
                    break
        except (RuntimeError, OSError) as exc:
            self.pause()
            self.loaded = None
            self.say(str(exc), True)
            return
        self.trace.configure(state="normal")
        for record, event in records:
            self.trace.insert("end", record, "event" if event else "")
        self.trace_size += len(records)
        if self.trace_size > 1000:
            self.trace.delete("1.0", f"{self.trace_size-999}.0")
            self.trace_size = 1000
        self.trace.yview_moveto(1)
        self.trace.configure(state="disabled")
        self.render(changes, accesses)
        if self.sim.reason:
            self.pause()
            result = "逐拍对比一致    ·    " if self.sim.memory == "compare" else ""
            self.say(f"{self.sim.reason}    ·    {self.sim.frame.cycle} 周期    ·    {result}点击「汇编 / 复位」可重新执行")
        elif action != "run":
            self.say("单步暂停    ·    绿色行是当前译码指令，写回请看下方当拍变化")

    def step_cycle(self):
        self.pause()
        if self.ensure():
            self.advance("cycle")

    def step_instruction(self):
        self.pause()
        if self.ensure():
            self.advance("instruction")

    def run(self):
        if self.job is not None or not self.ensure():
            return
        if self.sim.reason and not self.reload():
            return
        self.say("运行中    ·    F6 暂停")
        self.job = self.root.after(0, self.tick)

    def tick(self):
        self.advance("run")
        if self.job is not None:
            delay = {"全速": 1, "1 Hz": 1000, "5 Hz": 200, "20 Hz": 50}[self.speed.get()]
            self.job = self.root.after(delay, self.tick)

    def pause(self):
        if self.job is not None:
            self.root.after_cancel(self.job)
            self.job = None
            self.say("已暂停    ·    F5 继续")

    def confirm(self):
        self.pause()
        if self.saved == self.source():
            return True
        result = messagebox.askyesnocancel("未保存的修改", "是否先保存当前汇编源码？")
        return result is False or (result is True and self.save())

    def replace(self, text, path):
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", text)
        self.editor.mark_set("insert", "1.0")
        self.editor.yview_moveto(0)
        self.editor.xview_moveto(0)
        self.editor.edit_reset()
        self.editor.edit_modified(False)
        self.path, self.saved = path, text
        self.bp.clear()
        self.base = 0
        self.update_address()
        self.title()
        self.highlight()
        self.reload()

    def new(self):
        if self.confirm():
            self.replace("nop\n", None)

    def open(self, path=None, initial=False):
        if not initial and not self.confirm():
            return
        path = path or filedialog.askopenfilename(filetypes=[("汇编源码", "*.asm *.s *.txt"), ("全部", "*")])
        if path:
            try:
                self.replace(Path(path).read_text("utf-8-sig"), Path(path))
            except (OSError, UnicodeError) as exc:
                messagebox.showerror("打开失败，请使用 UTF-8", str(exc))

    def write(self, path, text):
        try:
            Path(path).write_text(text, encoding="utf8")
        except OSError as exc:
            messagebox.showerror("保存失败", str(exc))
            return False
        self.say(f"已保存 {path}")
        return True

    def save(self, force=False):
        path = self.path
        if force or not path or path.parent.resolve() == EXAMPLES:
            path = filedialog.asksaveasfilename(defaultextension=".asm", filetypes=[("汇编源码", "*.asm")])
        if path and self.write(path, self.source()):
            self.path, self.saved = Path(path), self.source()
            self.title()
            return True
        return False

    def export(self):
        self.pause()
        if self.ensure():
            path = filedialog.asksaveasfilename(defaultextension=".hex", filetypes=[("PM HEX", "*.hex")])
            if path:
                self.write(path, self.sim.program.hex())

    def export_dm(self):
        self.pause()
        if self.ensure():
            path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("DM CSV", "*.csv")])
            if path:
                x, y = self.sim.dm
                addresses = sorted(set(range(1536)) | set(x) | set(y))
                rows = [f"0x{i:04X},0x{self.sim.read_dm(0,i)},0x{self.sim.read_dm(1,i)}" for i in addresses]
                self.write(path, "Address,DM0,DM1\n" + "\n".join(rows) + "\n")

    def help(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("ASIP DSP  ·  指令手册")
        dlg.geometry("900x680")
        view = tk.Text(dlg, font=MONO, wrap="word", padx=20, pady=14, spacing3=4, fg=NAVY)
        scroll = ttk.Scrollbar(dlg, command=view.yview)
        scroll.pack(side="right", fill="y")
        view.configure(yscrollcommand=scroll.set)
        view.pack(fill="both", expand=True)
        view.tag_configure("header", font=("Microsoft YaHei UI", -19, "bold"), foreground=TEAL, spacing1=10)
        for line in (ROOT / "docs/ISA.md").read_text("utf8").splitlines():
            line = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", line)
            view.insert("end", line.lstrip("# ").replace(chr(96), "") + "\n", "header" if line.startswith("#") else "")
        view.configure(state="disabled")

    def close(self):
        if self.confirm():
            if self.sim:
                self.sim.close()
            self.root.destroy()


def launch(path=None, memory="macro", x_dm=False):
    root = tk.Tk()
    app = Debugger(root, path, memory, x_dm)
    try:
        root.mainloop()
    finally:
        if app.sim:
            app.sim.close()

