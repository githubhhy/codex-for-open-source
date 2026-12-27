"""Local, dependency-free Tk debugger for the ASIP RTL bridge."""
import re
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path

from .assembler import ROOT, assemble, AssemblyError
from .debugger import DebugSession
from .engine import NAMES, MODES, PORTS, RESET_CYCLE, read_dm_word

NAVY = "#12263d"
TEAL = "#087969"
PAPER = "#ffffff"
GRAY = "#e6edf3"
MUTED = "#526a81"
RED = "#b13642"
ACTIVE = "#c9f5e6"
BLUE = "#174d9b"
INSTRUCTION = "指令级"
CYCLE = "时钟周期级"
MONO = ("Consolas", -16)
UI = ("Microsoft YaHei UI", -14)
EXAMPLES = ROOT / "examples"
STAGE_TITLES = ("P1  取指锁存", "P2  译码", "P3  读数 / 寻址", "P4  ALU / SR",
                "P5  MAC / 写回", "P6  长写回", "DM  当拍访存", "WB  R/ACR 写回")
PIPE_TYPES = {"00": "E2", "01": "E1", "10": "CONV", "11": "E2 提前写回"}
SR_ROLES = (
    "地址指针", "地址指针", "地址指针", "地址指针", "DM1 栈指针",
    "AR0 下界", "AR0 上界", "AR0 步长", "AR1 下界", "AR1 上界", "AR1 步长",
    "位反转", "运算标志", "定时器模式", "循环计数", "循环起点", "循环终点",
    "定时器数据", "ACR0/1 保护位", "ACR2/3 保护位", "增益控制", "GPIO 端口 0", "GPIO 端口 1",
    "模拟控制", "模拟控制", "中断使能", "中断标志", "中断优先级", "中断标志",
    "流程控制", "流程控制", "音量控制",
)
REG_INDEX = {name: i for i, name in enumerate(NAMES)}
REG_INDEX.update({f"SR{i}": i + 36 for i in range(32)})


def register_name(idx):
    return NAMES[idx] if idx < 36 else f"SR{idx - 36}  {NAMES[idx]}"


def startup_phase(f):
    if not f.startup.reset_n:
        return f"复位保持  {f.cycle - RESET_CYCLE}/3"
    return "首个地址已锁存" if f.startup.p1_valid else "解除复位 · 预装完成"


def register_role(idx):
    if idx >= 36:
        addr = idx - 36
        shadow = addr in (13, 17) or addr >= 20
        return SR_ROLES[addr] + ("·影子" if shadow else "")
    if idx >= 32:
        return "56 位累加器"
    if idx in (26, 27):
        return "蝶形旋转因子" + ("虚部" if idx == 26 else "实部")
    return "24 位通用寄存器"


def label(parent, text="", bg=PAPER, fg=NAVY, font=UI, **kw):
    return tk.Label(parent, text=text, bg=bg, fg=fg, font=font, bd=0, **kw)


def button(parent, text, fn, bg=GRAY, fg=NAVY):
    return tk.Button(parent, text=text, command=fn, font=UI, bg=bg, fg=fg,
                     activebackground="#b9dfda", activeforeground=NAVY,
                     bd=0, padx=12, pady=6, cursor="hand2", relief="flat")


def data_table(panel, rows):
    """Keep values legible in short windows, without a scrollbar when all rows fit."""
    host = tk.Frame(panel, bg=PAPER)
    host.pack(fill="both", expand=True, padx=6, pady=(0, 6))
    canvas = tk.Canvas(host, bg=PAPER, highlightthickness=0, width=1, height=1)
    scroll = ttk.Scrollbar(host, command=canvas.yview)
    canvas.configure(yscrollcommand=scroll.set)
    canvas.pack(side="left", fill="both", expand=True)
    table = tk.Frame(canvas, bg=PAPER)
    window = canvas.create_window(0, 0, anchor="nw", window=table)

    def layout(event):
        height = max(rows * 21, event.height)
        if height > event.height:
            scroll.pack(side="right", fill="y")
        else:
            scroll.pack_forget()
        canvas.itemconfigure(window, width=event.width, height=height)
        canvas.configure(scrollregion=(0, 0, event.width, height))

    def wheel(event):
        if str(event.widget).startswith(str(host) + ".") and scroll.winfo_ismapped():
            canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    canvas.bind("<Configure>", layout)
    panel.winfo_toplevel().bind("<MouseWheel>", wheel, add="+")
    return table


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
        self.debug_mode = INSTRUCTION
        self.pc_line = None
        self.displayed = None
        self.memory = tk.StringVar(value=memory)
        self.x_dm = tk.BooleanVar(value=x_dm)
        self.speed = tk.StringVar(value="5 Hz")
        self.bank = 0
        self.base = 0
        self.follow = tk.BooleanVar(value=True)
        self.trace_size = 0
        self.bp_hit = None
        self.preview = self.last_issued = None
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
                        ("<F10>", self.step_cycle), ("<F11>", self.single_step),
                        ("<F12>", self.to_result),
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
        examples.add_command(label="单步入门 · 5 + 10", command=lambda: self.open(EXAMPLES / "step.asm"))
        examples.add_separator()
        titles = ["累计和与跳转", "双路载入与点积", "子程序与栈", "溢出与饱和", "复数蝶形运算"]
        for path, title in zip(sorted(EXAMPLES.glob("0*.asm")), titles):
            examples.add_command(label=title, command=lambda p=path: self.open(p))
        examples.add_separator()
        for path, title in (("fir_q12", "FIR · 提前存储"), ("fir_q12_ordered", "FIR · 调整顺序后"),
                            ("writeback_hazard", "双载入 · 写回冲突"), ("writeback_ordered", "双载入 · 调整顺序后")):
            examples.add_command(label=title, command=lambda p=path: self.open(EXAMPLES / (p+".asm")))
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
        label(row, "ASIP / DSP", NAVY, "#c0dcff", ("Consolas", -19, "bold")).pack(side="left", padx=(0, 14))
        switch = tk.Frame(row, bg="#4c6681", padx=1, pady=1)
        switch.pack(side="left", padx=(0, 12))
        self.mode_buttons = {}
        for mode in (INSTRUCTION, CYCLE):
            tab = button(switch, mode, lambda m=mode: self.select_debug_mode(m))
            tab.configure(padx=10, pady=5)
            tab.pack(side="left")
            self.mode_buttons[mode] = tab
        button(row, "汇编 / 复位", self.reload, "#27415c", PAPER).pack(side="left", padx=3)
        self.step_button = button(row, "", self.single_step, "#2858a3", PAPER)
        self.step_button.pack(side="left", padx=3)
        self.update_switch()
        for text, fn in [("运行  F5", self.run), ("暂停  F6", self.pause)]:
            button(row, text, fn, TEAL if fn == self.run else "#27415c", PAPER).pack(side="left", padx=3)
        self.pipeline_toggle = button(row, "流水线 ▴", self.toggle_pipeline, "#27415c", PAPER)
        self.pipeline_toggle.pack(side="left", padx=3)
        for var, options, title in [(self.mode, ("HEX", "有符号", "无符号"), "数值"),
                                    (self.speed, ("1 Hz", "5 Hz", "20 Hz", "全速"), "速度")]:
            box = ttk.Combobox(row, textvariable=var, values=options, state="readonly", width=7, font=UI)
            box.pack(side="right", padx=(7, 10))
            if var is self.mode:
                box.bind("<<ComboboxSelected>>", lambda _: self.render())
            label(row, title, NAVY, "#cad9e8").pack(side="right")
        strip = tk.Frame(self.root, bg=PAPER, padx=16, pady=6)
        strip.pack(fill="x")
        self.counter = label(strip, "等待汇编", font=("Consolas", -17, "bold"))
        self.counter.pack(side="left")
        self.flags = {}
        for name in "MV MS MN MZ AV AC AN AZ".split():
            v = label(strip, name, GRAY, MUTED, ("Consolas", -15, "bold"), padx=7, pady=3)
            v.pack(side="right", padx=2)
            self.flags[name] = v
        label(strip, "SR12  FL0   ", fg=MUTED).pack(side="right")
        self.make_pipeline()

    def make_pipeline(self):
        self.stage_index = None
        self.pipeline_visible = True
        self.pipeline_bar = tk.Frame(self.root, bg=PAPER)
        self.pipeline_bar.pack(fill="x", padx=14, pady=(0, 5))
        self.stage_buttons = []
        for i, title in enumerate(STAGE_TITLES):
            self.pipeline_bar.columnconfigure(i, weight=1, uniform="stage")
            tab = button(self.pipeline_bar, title, lambda k=i: self.select_stage(k))
            tab.configure(padx=1, pady=1, width=1, font=("Microsoft YaHei UI", -13),
                          activebackground="#dbe9fb", activeforeground=BLUE)
            tab.grid(row=0, column=i, sticky="ew", padx=1)
            self.stage_buttons.append(tab)
        self.stage_detail = label(self.pipeline_bar, font=UI, fg=BLUE, anchor="w", justify="left",
                                  width=1, pady=3)
        self.stage_detail.bind("<Configure>", lambda e: self.stage_detail.configure(wraplength=max(1, e.width-4)))

    def toggle_pipeline(self):
        self.pipeline_visible = not self.pipeline_visible
        if self.pipeline_visible:
            self.pipeline_bar.pack(after=self.counter.master, fill="x", padx=14, pady=(0, 5))
            self.render_pipeline()
        else:
            self.pipeline_bar.pack_forget()
        self.pipeline_toggle.configure(text="流水线 ▴" if self.pipeline_visible else "流水线 ▾")

    def select_stage(self, index):
        self.stage_index = None if self.stage_index == index else index
        self.render_pipeline()

    def render_pipeline(self):
        if not self.pipeline_visible:
            return
        frame = self.sim.frame if self.loaded else None
        slots = self.sim.stages() if frame else ()
        texts = ["—"] * len(STAGE_TITLES)
        if frame:
            if frame.startup:
                texts[0] = f"{frame.pipeline.pm_latch:04X}  " + ("等待" if frame.startup.reset_n else "复位")
                texts[1] = f"{frame.pc:04X}  启动 NOP"
            for i, slot in enumerate(slots):
                if not slot:
                    continue
                if slot.bubble:
                    texts[i] = "冲刷"
                    continue
                if slot.line:
                    op = self.instruction_text(slot.line).partition(" ")[0].upper()
                    op = op if len(op) <= 9 else op[:8] + "…"
                else:
                    op = "未实装" if (slot.pc & 0x7ff) >= 1408 else "空址"
                texts[i] = f"{slot.pc:04X}  {op}"
            if frame.accesses:
                texts[6] = "  ".join(f"DM{b}{'写' if wr else '读'}" for b, _, wr, _ in frame.accesses)
            if frame.writes:
                texts[7] = "  ".join(NAMES[idx] for _, idx in frame.writes)
        for i, tab in enumerate(self.stage_buttons):
            selected = self.stage_index == i
            tab.configure(text=f"{STAGE_TITLES[i]}\n{texts[i]}",
                          bg="#d6e7ff" if selected else "#f0f4f9",
                          fg=BLUE if selected else MUTED if texts[i] == "—" else NAVY)
        if self.stage_index is None or not frame:
            self.stage_detail.grid_remove()
            self.stage_detail.configure(text="")
        else:
            detail = self.stage_description(self.stage_index, frame, slots)
            self.stage_detail.configure(text=f"CLK {frame.cycle}    ·    {detail}")
            self.stage_detail.grid(row=1, column=0, columnspan=len(texts), padx=4, sticky="ew")

    def stage_description(self, i, f, slots):
        p = f.pipeline
        mode = self.mode.get()
        if i == 6:
            events = [f"DM{b}[{a:04X}] {'写入' if wr else '读取'} {fmt(v, mode)}"
                      + ("（未实装）" if 0x600 <= a < 0x800 else "") for b, a, wr, v in f.accesses]
            ports = [f"{name}={fmt(val, mode)}" for name, val in zip(PORTS[1:5], f.ports[1:5])]
            return "    ".join((events or ["无访存"]) + ports + [f"MEM_EN={f.ports[5]}"])
        if i == 7:
            lines = self.sim.write_sources()
            writes = []
            for age, idx in f.writes:
                name = NAMES[idx]
                line = f"第 {lines[name]} 行，" if name in lines else ""
                writes.append(f"{name}={fmt(f.values[idx], mode)}（{line}CLK {f.cycle-age} 译码）")
            return "    ".join(writes) or "当拍没有 R 或 ACR 写回"
        slot = slots[i]
        bus = (f"硬件 PC_REG={p.pc_reg:04X}    取指 FETCH={f.fetch:04X}    预取指令可能被冲刷",
               f"PM={f.ports[0]}    IR={f.word}    冲刷={int(f.bubble)}",
               f"操作数 A={fmt(p.operand_a, mode)}    B={fmt(p.operand_b, mode)}",
               f"ALU 总线={fmt(p.alu, mode)}    条件={p.cond_p4}",
               f"MAC 总线={fmt(p.mac, mode)}    条件={p.cond_p5}",
               f"长写回通路选择={p.late_port}    实际写入请看 WB")[i]
        if f.startup and i == 1:
            return f"启动 NOP    ·    地址锁存值 {f.pc:04X}    ·    {bus}    ·    暂无程序指令译码"
        if f.startup and i == 0 and not slot:
            return f"尚未锁存程序地址    ·    P1={p.pm_latch:04X}    ·    {bus}"
        if not slot:
            return "空闲    ·    " + bus
        if slot.bubble:
            return f"冲刷    ·    原地址 {slot.pc:04X}    ·    {bus}"
        source = (f"第 {slot.line} 行   {self.instruction_text(slot.line)}" if slot.line else
                  ("未实装 PM" if (slot.pc & 0x7ff) >= 1408 else "无对应源码"))
        timing = "预取" if i == 0 else f"CLK {slot.decoded_at} 译码"
        if i != 1:
            timing += f"   {slot.word}"
        if i >= 2:
            path = p.pipe_types[i-2]
            timing += "   " + PIPE_TYPES.get(path, path)
        return f"{slot.pc:04X}   {source}    ·    {timing}    ·    {bus}"

    def update_switch(self):
        for mode, tab in self.mode_buttons.items():
            active = mode == self.debug_mode
            tab.configure(bg="#e1edff" if active else "#223b55", fg=BLUE if active else PAPER,
                          activebackground="#c7ddff", activeforeground=BLUE)
        self.step_button.configure(text="下一条  F11" if self.debug_mode == INSTRUCTION else "下一拍  F11")

    def select_debug_mode(self, mode):
        if self.debug_mode == mode:
            return
        self.pause()
        self.debug_mode = mode
        self.update_switch()
        if self.loaded:
            if mode == INSTRUCTION:
                self.preview = self.last_issued
            self.displayed = None
            self.render()
            if self.debug_mode == INSTRUCTION:
                self.say("指令级    ·    面板显示已执行指令的结果，F11 执行 PC 箭头所指的指令")
            else:
                self.say("时钟周期级    ·    F11 前进一拍    ·    点击「汇编 / 复位」可从复位信号开始逐拍观察")

    def make_footer(self):
        self.status = label(self.root, "", NAVY, PAPER, UI, anchor="w", padx=16, pady=6)
        self.status.pack(side="bottom", fill="x")
        bottom = tk.Frame(self.root, bg=PAPER)
        bottom.pack(side="bottom", fill="x", padx=14, pady=(0, 8))
        strip = tk.Frame(self.root, bg="#edf4ff", padx=16, pady=4)
        strip.pack(fill="x")
        strip.columnconfigure(1, weight=1)
        self.result_title = label(strip, bg="#edf4ff", fg=NAVY, font=("Microsoft YaHei UI", -14, "bold"),
                                  justify="left", wraplength=355)
        self.result_title.grid(row=0, column=0, sticky="w")
        self.result_button = button(strip, "到该拍  F12", self.to_result, TEAL, PAPER)
        self.result_button.configure(pady=2, disabledforeground="#6b7f8f", state="disabled", bg=GRAY)
        self.result_button.grid(row=0, column=2, rowspan=2, padx=(6, 0))
        self.result_text = label(strip, bg="#edf4ff", font=MONO, anchor="w", justify="left", width=1)
        self.result_text.bind("<Configure>", lambda e: self.result_text.configure(wraplength=max(1, e.width-4)))
        self.result_text.grid(row=0, column=1, sticky="ew", padx=12)
        self.next_text = label(strip, bg="#edf4ff", fg=BLUE, font=("Microsoft YaHei UI", -15, "bold"),
                               anchor="w", width=1)
        self.next_text.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(3, 0))
        self.render_preview()
        label(bottom, "周期轨迹     CLK       送入流水线的 PC / 指令字                  当拍寄存器写回（来源行）和 DM 访问",
              fg=MUTED, anchor="w", padx=10, pady=4).pack(fill="x")
        self.trace = tk.Text(bottom, height=4 if self.root.winfo_screenheight() > 840 else 3,
                             font=("Consolas", -15), bg="#f6f9fb", fg=NAVY, bd=0, padx=10, pady=3,
                             wrap="none", state="disabled")
        self.trace.tag_configure("event", foreground=TEAL)
        self.trace.tag_configure("risk", foreground=RED)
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
        label(bar, "PC → 下一条   ·   点击行号设断点", fg=MUTED).pack(side="right")
        self.gutter = tk.Canvas(panel, width=108, bg="#eff4f8", highlightthickness=0)
        self.hovered_reg = None
        self.reg_hint = label(panel, bg="#f0f4f9", fg=MUTED, font=("Microsoft YaHei UI", -13),
                              anchor="w", padx=9, pady=3, width=1)
        self.reg_hint.pack(side="bottom", fill="x")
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
        self.editor.tag_configure("err", background="#ffe0df")
        self.editor.tag_configure("comment", foreground="#688299")
        self.editor.tag_configure("op", foreground="#00699e")
        self.editor.tag_configure("target", foreground="#a35e0d")
        self.editor.tag_raise("sel")
        self.editor.bind("<<Modified>>", self.modified)
        self.editor.bind("<Configure>", lambda _: self.draw_lines())
        self.editor.bind("<Motion>", self.hover_register)
        self.editor.bind("<Leave>", lambda _: self.show_register(None))

    def hover_register(self, event):
        pos = self.editor.index(f"@{event.x},{event.y}")
        token = self.editor.get(f"{pos} wordstart", f"{pos} wordend")
        idx = None if {"comment", "target"} & set(self.editor.tag_names(pos)) else REG_INDEX.get(token.upper())
        self.show_register(idx)

    def show_register(self, idx):
        self.hovered_reg = idx
        if idx is None:
            self.reg_hint.configure(text="悬停寄存器可查值与别名    ·    PC 是独立程序计数器", fg=MUTED)
            return
        value = fmt(self.displayed[idx], self.mode.get()) if self.loaded and self.displayed else "待汇编"
        self.reg_hint.configure(text=f"{register_name(idx)} = {value}    ·    {register_role(idx)}", fg=BLUE)

    def make_registers(self, panel):
        row = tk.Frame(panel, bg=PAPER, pady=6)
        row.pack(fill="x")
        self.regtabs = []
        for i, text in enumerate(("通用寄存器  R", "特殊寄存器  SR")):
            tab = button(row, text, lambda k=i: self.select_bank(k))
            tab.pack(side="left", padx=6, expand=True, fill="x")
            self.regtabs.append(tab)
        self.reg_banks = [self.make_bank(panel, special) for special in (False, True)]
        self.select_bank(0)

    def make_bank(self, panel, special):
        host = tk.Frame(panel, bg=PAPER)
        table = data_table(host, 36 if special else 20)
        regs = []
        indices = list(range(36, 68)) + list(range(32, 36)) if special else range(36)
        for i, idx in enumerate(indices):
            j = i if special else (i % 16 if i < 32 else i - 16)
            col = int(not special and 16 <= i < 32)
            table.rowconfigure(j, weight=1, uniform="row")
            table.columnconfigure(col, weight=1, uniform="col")
            box = tk.Frame(table)
            span = 2 if not special and i >= 32 else 1
            box.grid(row=j, column=col, sticky="nsew", padx=2, columnspan=span)
            box.grid_propagate(False)
            size = -13 if special else -14
            name = label(box, register_name(idx), font=("Consolas", size, "bold"), fg=MUTED, anchor="w")
            value = label(box, font=MONO, anchor="e")
            if idx >= 36:
                value.configure(width=6)
            value.pack(side="right", fill="y", padx=5)
            name.pack(side="left", fill="y", padx=4)
            if special:
                label(box, register_role(idx), fg=MUTED, font=("Microsoft YaHei UI", -12),
                      anchor="e").pack(side="right", fill="y", padx=2)
            for widget in (box, *box.winfo_children()):
                widget.bind("<Enter>", lambda e, k=idx: self.show_register(k))
                widget.bind("<Leave>", lambda e: self.show_register(None))
            regs.append((box, name, value))
        return host, indices, regs

    def select_bank(self, i):
        self.reg_banks[self.bank][0].pack_forget()
        self.bank = i
        host, self.reg_indices, self.regs = self.reg_banks[i]
        host.pack(fill="both", expand=True)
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
        table = data_table(panel, 17)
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
        self.root.title(f"{name}   |   ASIP DSP  ·  原样执行  ·  {model}")

    def modified(self, event):
        if not self.editor.edit_modified():
            return
        self.editor.edit_modified(False)
        self.title()
        if self.source() != self.loaded:
            self.pause()
            self.loaded = None
            self.preview = self.last_issued = None
            self.show_register(None)
            self.render_preview()
            self.counter.configure(text="等待汇编")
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
            self.gutter.create_text(43, y, text=str(n), font=("Consolas", -13), anchor="e", fill=MUTED)
            if n in self.bp:
                self.gutter.create_oval(3, y-4, 11, y+4, fill=RED, outline="", tags=("breakpoint",))
            if n in addresses:
                self.gutter.create_text(82, y, text=f"{addresses[n]:04X}", font=("Consolas", -14),
                                        anchor="e", fill=BLUE if n == self.pc_line else MUTED)
            if n == self.pc_line:
                self.gutter.create_polygon(87, y-3, 96, y-3, 96, y-7, 105, y, 96, y+7, 96, y+3, 87, y+3,
                                           fill="#ffbd31", outline="#8b5000", tags=("pc_arrow",))
            idx = self.editor.index(f"{n+1}.0")

    def toggle_bp(self, e=None):
        line = int(self.editor.index(f"@0,{e.y}" if e else "insert").split(".")[0])
        self.bp.symmetric_difference_update({line})
        self.render_preview()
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

    def instruction_text(self, line):
        source = self.loaded_lines[line - 1]
        instruction = re.sub(r"^\s*\w+\s*:", "", re.split(r";|//", source, 1)[0])
        return " ".join(instruction.split())

    def render_preview(self):
        self.render_pipeline()
        self.pc_line = None
        upcoming = self.sim.next_source() if self.loaded and self.sim else None
        if not self.loaded or not self.sim:
            next_text = "等待汇编"
        elif self.sim.frame.startup:
            boot = self.sim.frame.startup
            if not boot.reset_n:
                next_text = "复位有效，地址寄存器清零。CLK 0 为程序地址 0000 进入译码的时刻。"
            elif not boot.p1_valid:
                next_text = "FETCH 请求地址 0000，下一拍将锁存到 P1。"
            else:
                next_text = "P1 已锁存地址 0000，下一拍进入 P2 译码。"
        elif self.sim.reason:
            next_text = f"执行结束   ·   {self.sim.reason}"
        elif upcoming:
            line = self.pc_line = self.sim.program.lines[upcoming.pm_address]
            next_text = f"下一条   第 {line} 行 · PC {upcoming.pc:04X}     {self.instruction_text(line)}"
            if upcoming.cycle != self.sim.frame.cycle:
                next_text += f"    [CLK {upcoming.cycle} 译码]"
            if line in self.bp:
                next_text += "    [断点]"
        else:
            next_text = "暂无下一条源码   ·   可继续观察剩余时钟"
        self.next_text.configure(text=next_text)
        self.next_pc = f"{upcoming.pc:04X}" if upcoming else "----"
        future = self.preview and self.preview.target > self.sim.frame.cycle
        self.result_button.configure(state="normal" if future else "disabled",
                                     text=f"到 CLK {self.preview.target}  F12" if future else "到该拍  F12",
                                     bg=TEAL if future else GRAY, cursor="hand2" if future else "arrow")
        if self.loaded and self.sim.frame.startup:
            f = self.sim.frame
            boot = f.startup
            image = "已预装" if boot.image_ready else "待预装"
            self.result_title.configure(text=startup_phase(f))
            self.result_text.configure(text=f"RST_N={int(boot.reset_n)}    PC_FSM=S{boot.state}    "
                                            f"PM/DM {image}    P2 启动 NOP", fg=NAVY)
            return
        result = self.preview if self.debug_mode == INSTRUCTION else None
        if not result:
            if self.debug_mode == CYCLE and self.sim and self.loaded:
                f = self.sim.frame
                changes = dict(f.changes)
                for _, idx in f.writes:
                    changes[NAMES[idx]] = f.values[idx]
                items = [f"{key}={fmt(val, self.mode.get())}" for key, val in changes.items()]
                for bank, addr, write, val in f.accesses:
                    items.append(f"DM{bank}[{addr:04X}]{'←' if write else '→'}{fmt(val, self.mode.get())}")
                self.result_title.configure(text=f"当拍变化   CLK {f.cycle}")
                self.result_text.configure(text="   ".join(items) or "无写回或访存", fg=NAVY)
            else:
                self.result_title.configure(text="指令结果")
                self.result_text.configure(text="按 F11 执行 PC 箭头所指的指令" if upcoming else "—", fg=MUTED)
            return
        self.result_title.configure(text=f"结果   第 {result.line} 行 · PC {result.pc:04X}     "
                                         f"{self.instruction_text(result.line)}")
        chunks = []
        last = None
        for event in result.results:
            if event.cycle != last:
                chunks.append(f"CLK {event.cycle}")
                last = event.cycle
            if event.name == "DECODE":
                chunks[-1] += f"  转移后 PC={event.value}"
            else:
                value = event.value if event.name == "MEM_EN" else fmt(event.value, self.mode.get())
                chunks[-1] += f"  {event.name}={value}"
        for event in result.missing:
            value = fmt(event.value, self.mode.get())
            chunks.append(f"{event.name} 未写回（CLK {event.cycle} 值为 {value}）")
        # Keep both pairs of butterfly stores readable at the minimum window width.
        text = "     ".join(chunks)
        if len(text) > 52:
            text = "\n".join(chunks)
        self.result_text.configure(text=result.note or text, fg=RED if result.missing else NAVY)

    def render(self, changes=None, accesses=()):
        if self.sim is None or not hasattr(self, "cells"):
            return
        f = self.sim.frame
        self.render_preview()
        mode = self.mode.get()
        instruction = self.debug_mode == INSTRUCTION
        panels = self.sim.panels(instruction)
        pc = "----" if f.bubble or f.startup else f"{f.pc:04X}"
        if self.loaded or changes is not None:
            clk = str(f.cycle) if f.startup else f"{f.cycle:06d}"
            self.counter.configure(text=f"PC {self.next_pc}  CLK {clk}  PC_REG {f.pipeline.pc_reg:04X}  "
                                        f"FETCH {f.fetch:04X}  DECODE {pc}  IR {f.word}")
        if instruction:
            changes = {name for name, old, new in zip(NAMES, self.displayed or (), panels.values) if old != new}
            accesses = panels.accesses
        else:
            changes = f.changes if changes is None else changes
        self.displayed = panels.values
        self.show_register(self.hovered_reg)
        for i, (box, _, val) in enumerate(self.regs):
            idx = self.reg_indices[i]
            key = NAMES[idx]
            bg = ACTIVE if key in changes else ("#f2f6fa" if i % 2 == 0 else PAPER)
            box.configure(bg=bg)
            for child in box.winfo_children():
                child.configure(bg=bg)
            val.configure(text=fmt(panels.values[idx], mode), fg=TEAL if key in changes else NAVY)
        for bit, v in enumerate(reversed(list(self.flags.values()))):
            nibble = panels.values[48][-1-bit//4]
            bg = RED if nibble in "XZ" else (TEAL if int(nibble, 16) & (1 << (bit % 4)) else GRAY)
            v.configure(bg=bg, fg=MUTED if bg == GRAY else PAPER)
        accesses = accesses or panels.accesses
        if accesses:
            b, addr, wr, val = accesses[-1]
            note = " (未实装)" if 0x600 <= addr < 0x800 else ""
            self.last_access.configure(text=f"DM{b}[{addr:04X}] {'←' if wr else '→'} {val}{note}")
            if self.follow.get() and not self.base <= addr < self.base+16:
                self.base = addr & ~15
                self.update_address()
        else:
            self.last_access.configure(text="等待预装" if not f.image_ready else
                                       "本条无访存" if instruction else "当拍无访存")
        touched = {(b, a): wr for b, a, wr, _ in accesses}
        for i, cells in enumerate(self.cells):
            a = self.base + i
            bg = "#f2f6fa" if i % 2 == 0 else PAPER
            cells[0].configure(text=f"{a:04X}", bg=bg)
            for b in (0, 1):
                color = {True: ACTIVE, False: "#ffedc6"}.get(touched.get((b, a)), bg)
                value = read_dm_word(panels.dm, self.sim.dm_unknown_by_default, b, a)
                cells[b+1].configure(text=fmt(value, mode), bg=color)
        if self.pc_line:
            self.editor.see(f"{self.pc_line}.0")
        self.draw_lines()

    def reload(self):
        self.pause()
        self.title()
        self.loaded = None
        self.preview = self.last_issued = None
        self.displayed = None
        self.counter.configure(text="等待汇编")
        self.render_preview()
        self.editor.tag_remove("err", "1.0", "end")
        self.draw_lines()
        try:
            program = assemble(self.source())
            settings = self.memory.get(), self.x_dm.get()
            startup = self.debug_mode == CYCLE
            if self.sim is None or (self.sim.memory, self.sim.x_dm) != settings:
                new = DebugSession(program, *settings, startup=startup)
                if self.sim is not None:
                    self.sim.close()
                self.sim = new
            else:
                self.sim.reset(program, startup=startup)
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
        self.loaded_lines = self.loaded.splitlines()
        self.bp_hit = None
        self.trace.configure(state="normal")
        self.trace.delete("1.0", "end")
        if startup:
            self.trace.insert("end", self.startup_record(self.sim.frame))
        self.trace.configure(state="disabled")
        self.trace_size = int(startup)
        self.last_access.configure(text="尚无访存")
        self.render()
        if program.warnings:
            self.say("按原码执行   ·   可能的流水线冲突   ·   " + program.warnings[0], True)
        elif startup:
            self.say("从复位开始    ·    F11 每次推进一个时钟，6 拍后到 CLK 0    ·    负数表示距首次译码的拍数")
        else:
            self.say(f"{MODES[self.sim.memory]}    ·    已载入 {len(program.words)} 条指令    ·    "
                     "F11 按所选模式单步，F10 切到时钟周期级并前进一拍")
        return True

    def ensure(self):
        return self.loaded == self.source() or self.reload()

    @staticmethod
    def startup_record(f):
        # Regular records describe the previously issued instruction. During
        # startup there is none, so show the signals at the new stop instead.
        phase = startup_phase(f) if f.startup else "首次译码"
        reset_n = int(f.startup.reset_n) if f.startup else 1
        return (f"  {f.cycle:7d}       ----    {f.word}   {phase}    RST_N={reset_n}    "
                f"FETCH={f.fetch:04X}  P1={f.pipeline.pm_latch:04X}  P2={f.pc:04X}\n")

    def advance(self, action):
        changes, accesses, records = {}, [], []
        stopped = False
        error = None
        risk = ""
        deadline = time.monotonic() + 0.022
        by_source = self.debug_mode == INSTRUCTION and action in ("instruction", "run")
        issued = False
        try:
            if action == "run":
                self.preview = None
            while not self.sim.reason:
                prev = self.sim.frame
                n = self.sim.current_line
                if action in ("run", "result") and n in self.bp and prev.cycle != self.bp_hit:
                    self.bp_hit = prev.cycle
                    self.pause()
                    self.say(f"断点暂停    ·    第 {n} 行    ·    PC {prev.pc:04X}")
                    stopped = True
                    break
                if action == "result" and prev.cycle >= self.preview.target:
                    break
                if n is not None:
                    self.last_issued = self.sim.preview()
                    if by_source:
                        self.preview = self.last_issued
                    issued = True
                f = self.sim.step()
                changes.update(f.changes)
                accesses.extend(f.accesses)
                if prev.startup:
                    records.append((self.startup_record(f), ""))
                    if action == "cycle" or (action == "run" and not by_source and self.speed.get() != "全速"):
                        break
                    continue
                origins = self.sim.write_sources()
                updates = dict(f.changes)
                for _, idx in f.writes:
                    updates[NAMES[idx]] = f.values[idx]
                delta = "  ".join(f"{k}={v}" + (f" (行{origins[k]})" if k in origins else "")
                                  for k, v in updates.items())
                for b, a, wr, v in f.accesses:
                    delta += f"  DM{b}[{a:04X}] {'←' if wr else '→'} {v}"
                pc = "----" if prev.bubble else f"{prev.pc:04X}"
                source = "冲刷" if prev.bubble else (f"行{n}" if n else "空位")
                tag = "event" if delta else ""
                if self.sim.edge_risks:
                    risk = self.sim.risk_text()
                    delta += "  " + risk
                    tag = "risk"
                records.append((f"  {f.cycle:7d}       {pc}    {prev.word}   {source:<6}  {delta}\n", tag))
                if action == "cycle":
                    break
                if by_source and not (issued and self.sim.current_line):
                    continue
                if action == "instruction":
                    break
                if action == "run" and (self.speed.get() != "全速" or time.monotonic() >= deadline):
                    break
        except (RuntimeError, OSError) as exc:
            self.pause()
            self.loaded = None
            self.preview = self.last_issued = None
            error = str(exc)
        self.trace.configure(state="normal")
        for record, tag in records:
            self.trace.insert("end", record, tag)
        self.trace_size += len(records)
        if self.trace_size > 1000:
            self.trace.delete("1.0", f"{self.trace_size-999}.0")
            self.trace_size = 1000
        self.trace.yview_moveto(1)
        self.trace.configure(state="disabled")
        self.render(changes, accesses)
        if error is not None:
            self.say(error, True)
            return
        if stopped:
            return
        if self.sim.reason:
            self.pause()
            result = "逐拍对比一致    ·    " if self.sim.memory == "compare" else ""
            summary = self.sim.first_risk or "点击「汇编 / 复位」可重新执行"
            self.say(f"{self.sim.reason}    ·    {self.sim.frame.cycle} 周期    ·    {result}{summary}",
                     bool(self.sim.first_risk))
        elif risk:
            self.say(risk, True)
        elif action == "result":
            if self.sim.frame.cycle >= self.preview.target:
                self.say("已到达结果拍    ·    寄存器和 DM 显示此拍的实际状态，后续指令可能已进入流水线")
        elif action == "instruction":
            self.say("指令级    ·    面板显示已执行指令的结果，PC 指向下一条    ·    切换到时钟周期级可查看当拍状态")
        elif action == "cycle":
            self.say("时钟周期级    ·    寄存器和 DM 显示当拍状态，PC 箭头指向下一条有效源码")

    def single_step(self):
        if self.debug_mode == INSTRUCTION:
            self.step_instruction()
        else:
            self.step_cycle()

    def step_cycle(self):
        self.pause()
        self.select_debug_mode(CYCLE)
        if self.ensure():
            self.advance("cycle")

    def step_instruction(self):
        self.pause()
        self.select_debug_mode(INSTRUCTION)
        if self.ensure():
            self.advance("instruction")

    def to_result(self):
        if (self.preview and self.sim and self.loaded == self.source()
                and self.preview.target > self.sim.frame.cycle):
            self.pause()
            self.select_debug_mode(CYCLE)
            self.advance("result")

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
        self.show_register(None)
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
                dm = self.sim.panels(self.debug_mode == INSTRUCTION).dm
                addresses = sorted(set(range(1536)) | set(dm[0]) | set(dm[1]))
                unknown = self.sim.dm_unknown_by_default
                rows = [f"0x{i:04X},0x{read_dm_word(dm, unknown, 0, i)},"
                        f"0x{read_dm_word(dm, unknown, 1, i)}" for i in addresses]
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

