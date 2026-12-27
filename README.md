# ASIP DSP 汇编与仿真

**[单步调试](#试一试单步调试)**　默认使用指令级调试。按 F11 看一条指令的结果，黄色 PC 箭头指向下一条要执行的源码。点击顶栏的“时钟周期级”可在同一位置查看 RTL 当拍状态。两种模式都按源码执行，不自动插入 NOP。

**[自动验收](docs/ACCEPTANCE.md)**　双击 [自动验收.cmd](自动验收.cmd) 运行 8 个示例。执行 `python -B -X utf8 -m sim.verify_acceptance --dsp` 可同时核对 7 组定点算法的 376 个输出字。见[扩展报告](docs/acceptance.json)。真实产品程序尚待验收。

[正确性验证进度与复验命令](docs/PROGRESS.md)汇总跨仿真器、指令功能、流水线、随机长测、定点 DSP 和中断唤醒的结果与边界。

**[2026-12-28 开发记录](docs/WORKLOG-2026-12-28.md)** 汇总从原码调试、复位观察到自动验收的关键决策和复现步骤。接手时请先按[交接指南](docs/HANDOVER.md)核对代码版本和配套模型。此前的[交接包记录](docs/WORKLOG-2026-12-27.md)保留了原始基线、配套文件摘要和多源中断验证结果。

**仓库及交接包不包含 `rtl_code/`。** 请从项目负责人处单独取得配套目录，与 `asip.py` 放在同一级。仅汇编也需要其中的指令和寄存器定义。手册中指向 RTL 的链接在本地补齐文件后可用。

在当前 Windows 电脑上双击 **[启动模拟器.cmd](启动模拟器.cmd)**，或在项目根目录执行 `python asip.py`。默认打开累计和示例，按 **F5** 运行。结束后，R0 和 R4 均显示 `000010`（十进制 16），DM1 地址 0…3 依次为 3、8、6、16。

[汇编指令手册](docs/ISA.md) 包含寄存器表、编码、操作数、标志、寻址、定点计算和流水线注意事项。汇编器采用手册定义的语法。新建或打开 UTF-8 编码的 `.asm` 文件即可使用。

## 试一试单步调试

顶栏有两个调试模式。切换时会暂停运行，保留时钟、程序、断点和执行轨迹。**F11** 和旁边的单步按钮都跟随所选模式。

| 模式 | 每按一次 F11 | 寄存器、标志和数据存储器 |
|---|---|---|
| 指令级（默认） | 执行 PC 箭头所指的一条源码指令 | 显示已执行指令在 RTL 中产生的结果，包括仍在等待写回的值。结果栏标注实际生效拍。 |
| 时钟周期级 | 前进一个时钟 | 显示这一拍的真实状态，保留转发、冲刷与写回之间的时间差。 |

**观察复位与首次取指**　选择“时钟周期级”，再点“汇编 / 复位”（Ctrl+Enter）。从 CLK −6 开始，逐次按 F11，六次后到 CLK 0。单独切换模式只改变观察方式。要直接从首条指令开始，选择“指令级”再复位。

| F11 次数 | CLK | 复位信号 RST_N | FETCH | P1 取指锁存 | P2 译码 |
|---:|---:|---:|---|---|---|
| 0 | −6 | 0 | 0000 | 复位值 0000 | 启动 NOP |
| 1～3 | −5～−3 | 0 | 0000 | 保持复位 | 启动 NOP |
| 4 | −2 | 1 | 0000 | 等待锁存 | 启动 NOP，初值已预装 |
| 5 | −1 | 1 | 0001 | 0000 | 启动 NOP |
| 6 | 0 | 1 | 0002 | 0001 | 0000 的程序指令 |

[复位信号有效时的界面](docs/reset-debug.png)和[首次锁存地址时的界面](docs/startup-debug.png)都展开了 P2。负数表示距首个程序字译码还差几拍。启动时 PC 和 DECODE 显示 `----`，P1、P2 显示锁存值。此时地址寄存器的零不会触发首行断点。测试台直接预装程序和初值，跳过 I²C 加载。预装前 DM 显示 `XXXXXX`。启动 NOP 不占用源码地址，手写 NOP 仍按程序指令处理。

**观察一条指令的结果**　从指令级复位，打开默认的[累计和示例](examples/01_sum.asm)，顶栏数值选择“有符号”。

| 操作 | 观察结果 |
|---|---|
| 默认指令级，按 5 次 **F11** | 第 9 行 `ld r2, dm0(ar2++)` 已执行。R2 显示 3，特殊寄存器 AR2 显示 1。PC 0005 的箭头指向第 10 行 `add r0, r0, r2`。R0 仍为 0。 |
| 点击 **时钟周期级** | 仍在 CLK 5，PC 不动。R2 和 AR2 此时都是 0。 |
| 逐次按 **F11** | CLK 6 更新 AR2，CLK 7 写回 R1，CLK 8 写回 R2 并写入 DM1[0]。R0 到 CLK 9 才写回 3。 |
| 在 CLK 9 切回 **指令级** | JMP 正在冲刷流水线，箭头已指向下一轮 LD。按 F11 执行这条 LD，R2 显示 5。 |

两幅实测界面都停在 CLK 5、PC 0005。可以对照中间的 R2 值和左侧的黄色 PC 箭头。

| 指令级 · R2 = 3 | 时钟周期级 · R2 = 0 |
|---|---|
| [![指令级累计和](docs/instruction-debug.png)](docs/instruction-debug.png) | [![时钟周期级累计和](docs/cycle-debug.png)](docs/cycle-debug.png) |

**追踪第一次载入**　在 CLK 5 切到时钟周期级，点击顶栏下方的 **P3 读数 / 寻址**，再按一次 F11。此时第 10 行的 ADD 已读到 A=0、B=3，R2 仍为 0。点击 **P4**，再按一次 F11，可见 ALU 总线为 3。到 CLK 8，点击 **WB** 可确认第 9 行的 LD 将 3 写入 R2。[查看 CLK 6 的流水线与特殊寄存器](docs/pipeline-debug.png)。

**看寄存器别名**　在时钟周期级的 CLK 6，把鼠标移到源码中的 `ar2`，编辑器下方会显示 `SR2  AR2 = 1`。也可以点中间的“特殊寄存器 SR”，按编号查看全部 32 个名称、用途和值。`R2` 和 `SR2` 分属两组寄存器。PC 是独立的 16 位程序计数器，不占用 R 或 SR 编号。

在[单步入门](examples/step.asm)中，指令级按三次 F11 后，R2 已显示 15，下一条为 ST。此时切到时钟周期级可看到 CLK 3 的 R2 仍为 0。按 **F12** 走到第 6 拍时，R2 和 DM1[8] 都为 15。

要检查写回冲突，选择“指令级”，打开 **示例 → 双载入 · 写回冲突**，切换到“有符号”，在第 15 行下断点并按 F5。停下后按 F11，结果栏显示 R4 = 33、R5 未写回且值为 23。下一条是第 16 行 `addn r6,r5,1`。再按 F11，可见 R6 经转发得到 45。

## 用 RTL 核对程序

从 **仿真模式** 菜单切换，切换后会重新汇编并复位。三种模式都运行工程的 `dsp_core`、`spec_cmp`、`clk_gated` 和[标准单元库](rtl_code/libcell/scc55nll_hd_hvt.v)里的 `HVT_CLKLANQHDV2`。缺少标准单元库时会提示错误。

| 菜单 | 命令行 | 片内 PM 和 DM |
|---|---|---|
| 55 nm 存储器宏（默认） | `--memory macro` | 原工程 `tb_memories`、PM/DM 封装和 `rtl_code/mem` 里的宏模型 |
| 简化 RAM | `--memory fast` | 用独立数组实现相同的块范围、读延迟和写入时的 Q 输出 |
| 逐拍对比 | `--memory compare` | 同时启动以上两个实例，第一处差异会报告周期、PC、字段和两侧值 |

调试新程序时，建议选 **逐拍对比**，勾选 **未初始化 DM 保留 X**，再按 F5。默认将未赋初值的 DM 清零，勾选后这些位置保留未知值，便于发现先读后写。未实装的片内地址始终读零。界面和快照仍用十六进制显示。寄存器、DM 请求数据、Q/D 输出和片内 DM 读回按位核对 0、1、X、Z，即使两边都显示 `00000X`，也能识别末位组 `000X` 和 `001X` 之间的差异。

时钟周期级复位和自动验收均从复位有效开始对比，指令级复位从 CLK 0 开始对比。工具逐拍检查硬件 PC、取指和译码地址、冲刷、关钟请求、指令字、P3～P6 流水线类型、操作数、ALU 与 MAC 总线、条件与长写回选择、全部 R/ACR/SR、访存记录、PM 与两路 DM 的端口值及 MEM_EN。对比模式结束时（含命令行达到周期上限），工具还会直接读回两个实例各自的 3072 个片内 DM 字，与面板记录逐字核对，不推进时钟。

## 看懂一个周期

- **PC 箭头** 在启动完成后指向下一条实际执行的源码。断点为独立红点。两种模式下 PC_REG 均为硬件 PC 寄存器，FETCH 是当前取指地址，DECODE 是译码地址，IR 是译码指令字。冲刷期间 DECODE 为 `----`，箭头指向冲刷后第一条有效源码，旁边标注它的译码拍。编辑未汇编的代码、流水线排空且无下一条源码或执行结束时不显示箭头。
- **流水线** 显示顶栏 CLK 对应的当拍状态。点击阶段名展开详情，再点一次收起。顶部“流水线”按钮可隐藏整行。P1 是锁存的预取地址，P2～P5 跟随实际译码顺序，P6 仅在长写回端口被选中时列出指令。DM 展示当拍访存，WB 列出当拍实际写入的 R 和 ACR。某条指令不使用的总线也可能有值，写回以 WB 和周期轨迹为准。
- **指令级 F11** 跨过冲刷和地址空隙，这些时钟仍计入轨迹。手写的 NOP、分支延迟槽和 REP 的每轮指令都会停留。执行最后一条后继续至流水线排空。
- **时钟周期级 F11** 每次只前进一拍。**F10** 可从任一模式切到时钟周期级并前进一拍。只想切换显示时直接点击模式按钮。
- **结果预览** 最多向后读取 6 拍 RTL 记录，显示刚执行的源码行、PC、结果和对应时钟拍。R 和 ACR 按写使能追踪，即使写入值不变也会在周期轨迹标出来源行。特殊寄存器及控制流显示指定拍的状态。双载入丢失的写回会标红，并显示该拍实际值。
- **下一条** 显示下一条有效源码的行号、PC 和指令。比如在指令级，`jmp.d2` 的结果标出转移后的 PC，接下来的两次 F11 依次执行第一、第二条延迟槽指令，然后才停在目标行。程序修改或复位会清除预览。
- **F12** 切换到时钟周期级，前进到本次预览的最后一个结果所在拍。沿途的指令也会执行，遇到断点先暂停，再按 F12 继续。若要逐行检查后续指令，选择“指令级”并使用 F11。
- **运行 F5** 以 1、5、20 Hz 或全速运行。限速时，指令级每次执行一条源码，时钟周期级每次执行一拍。**暂停 F6** 可随时停下。单击行号或按 F9 设置断点，暂停在目标行进入译码时。再次 F5 继续。完成后按 F5 重新开始。全速模式合并刷新面板，底部仍记录最近 1000 拍。
- 中间切换 R0…R31 与 SR0…SR31，向下滚动可查看 ACR0…ACR3。悬停查值跟随当前面板模式。标有“影子”的外设只模拟寄存器存取。顶栏切换十六进制、有符号、无符号，轨迹固定为十六进制。浅绿色表示寄存器值改变或 DM 写请求，浅黄色表示 DM 读。FL0 有效标志为深绿色，未知状态为红色。
- 右侧输入十六进制字地址按回车，可固定观察 DM0、DM1。勾选“跟随访问”会自动定位最近的地址。左箭头表示写入，右箭头表示读取。
- 修改源码会暂停运行。按 Ctrl+Enter 重新汇编并复位，下一次单步或运行也会自动加载新源码。汇编报错时保留上一次的结果。Ctrl+O 打开，Ctrl+S 保存。自带示例默认另存。
- “文件”菜单可导出 PM HEX 和 DM CSV。CSV 与当前模式的 DM 面板一致。要导出指定时钟的实际存储内容，先选“时钟周期级”。HEX 每行一个 32 位指令字，空洞以 NOP 填充。`.reg` 和 `.dm0/.dm1` 只初始化测试台，不进入 PM 文件。HEX 未加入 EEPROM 或启动协议的包头。
- “指令手册”可直接查阅本地文档。建议用 Markdown 阅读器打开 [完整版](docs/ISA.md) 查看表格和 RTL 链接。

## 可复现的程序

| 文件 | 可观察结果 |
|---|---|
| [单步入门 · 5 + 10](examples/step.asm) | 第 6 拍 R2 = 15，结束时 R3 和 DM1[8] 也均为 15 |
| [累计和与分支](examples/01_sum.asm) | 4 轮访存，DM1[3] = 16 |
| [双路载入与点积](examples/02_dot_product.asm) | REP、DBLLD、MAC，ACR0、R3、DM1[8] 均为 122 |
| [调用与返回](examples/03_call.asm) | SP 回到 0x100，DM0[0] = 81 |
| [溢出与饱和](examples/04_flags.asm) | R3 = 0x800000，R5 = 0x7fffff，R4、R6 保留两次 FL0 |
| [复数蝶形](examples/05_butterfly.asm) | DM0 保存 12、8，DM1 保存 24、16 |
| [双载入 · 写回冲突](examples/writeback_hazard.asm) | 第 15 行 DBLLD 的 R5 未写回，仍为 23。R6 用转发值算出 45，R7 用旧值算出 24 |
| [双载入 · 调整顺序后](examples/writeback_ordered.asm) | 同样的 12 条指令，提前一拍执行 MOVE，R5 = 44，R6 和 R7 均为 45 |
| [FIR · 提前存储](examples/fir_q12.asm) | 第 17 拍 DM1[8] 写入 0，第 19 拍 R3 才变为 −3 |
| [FIR · 调整顺序后](examples/fir_q12_ordered.asm) | 在 MOVE 与 ST 之间设置计数步长，第 18 拍 DM1[8] 写入 −3，最终 R3 = −3，R4 = 1 |

在指令级调试时，从点积示例中删掉 `move.s7` 和 `st` 之间手写的 `nop`，再按 Ctrl+Enter 复位。用 F11 分别观察两条指令，就能看到 ST 在第 14 拍写入 0，R3 在第 16 拍才变为 122。

[多源中断排队](docs/IRQ-FIX.md#多源边沿排队)包含 834 组对照，覆盖双源冲突、三路竞争和六路密集输入。排队会改变送到 RTL 的边沿时刻，默认仍运行原版。[前四阶段工作记录](docs/WORKLOG-2026-12-26.md)包含分段前后的中断响应时间。

## 命令行

```powershell
python asip.py examples/01_sum.asm --trace
python asip.py examples/02_dot_product.asm --memory compare --x-dm --trace
python asip.py examples/02_dot_product.asm --hex program.hex --json state.json
python asip.py examples/03_call.asm --assemble-only --hex call.hex
python asip.py examples/04_flags.asm --gui
python -B -X utf8 -m sim.verify_acceptance examples/acceptance/fir_q12.json --report acceptance-report.json
python asip.py examples/irq_sleep.asm --irq INT0@22x3 --limit 100 --irq-replay --json irq.json
python asip.py examples/irq_dispatch.asm --irq INT0@32x1 --limit 100 --json dispatch.json
python asip.py examples/irq_flow.asm --schedule --irq INT0@21x1 --irq-guard --limit 115
python asip.py examples/irq_resources.asm --schedule --irq INT0@18x1 --irq-guard --limit 260
python asip.py examples/irq_segmented.asm --schedule --irq INT0@30x1 --irq INT0@70x1 --irq INT0@110x1 --irq INT0@150x1 --irq-guard --irq-deadline 34 --limit 260
python asip.py examples/irq_burst.asm --irq INT0@22x24 --limit 150 --irq-guard --json guard.json
python asip.py examples/irq_priority.asm --irq INT2@22x1 --irq INT3@32x1 --limit 150 --json nested.json
python asip.py examples/irq_priority.asm --irq INT0@22x1 --irq INT1@26x1 --irq INT2@26x1 --irq INT1@28x1 --irq-queue --irq-deadline 60 --limit 150 --json queue.json
python -m unittest discover -s tests -v
```

无图形界面时默认最多执行 10000 拍，可用 `--limit 50000` 调整。正常结束返回 0，汇编或仿真错误返回 1，触达周期上限返回 2。JSON 中寄存器值、DM 地址和值为十六进制字符串，DM 只包含初始化或写过的位置。`--trace` 每行列出周期、刚送入流水线的地址和指令字、当拍变化、访存元组（存储区号、十进制字地址、是否写、十六进制值），以及 DM0/DM1 的直接输出 Q、寄存后输出 D 和时钟控制器的 MEM_EN。

### 原样执行与流水线诊断

图形界面、命令行、仅汇编、HEX 导出和自动验收默认都保留原指令、地址、REP 长度和延迟槽。除 `.org` 明确留下的地址空洞外，不添加指令。`--trace` 给出实际执行的源码行，JSON 的 `pipeline_risks` 记录运行时发现的相关风险。可能的冲突只作提示，实际结果取自 RTL。要检测输出是否符合算法预期，可使用[自动验收](docs/ACCEPTANCE.md)。

```powershell
python -B -X utf8 asip.py examples/writeback_hazard.asm --memory compare --trace
python -B -X utf8 asip.py examples/writeback_hazard.asm --assemble-only --hex program.hex
```

### 复现历史调度实验

仅在命令行显式指定 `--schedule` 才会尝试插入 NOP 并重算地址。该选项会改变输出的指令映像和时序，不能与 `--gui` 同用。旧报告中的调度结果见[写回实验](docs/writeback.csv)和[跨分支、循环复验](docs/schedule.csv)。限制见[指令手册第 9.1 节](docs/ISA.md)。

用上面的 [中断与间接调用示例](examples/irq_dispatch.asm) 和 `INT0@32x1` 运行，R0、R5、R6、R7 依次为 1、149、20、14。在同一命令中显式加 `--schedule` 会插入三拍，四个值变成 64、150、83、70。两次 SP 都恢复到 0x0100。JSON 的 `schedule.before_line` 列出各行之前补入的拍数，原样运行时为空。

### 命令行中断诊断和保护

`--irq INT0@22x3` 从第 22 拍起使 INT0 有效 3 拍，可多次指定。该模式用原工程顶层和片内宏运行固定的外部时钟窗口，在 SLEEP 期间继续观察引脚，输出 R0…7、SP、中断配置和 DM1 访问。默认按原始轨迹判定，检测到风险返回 1，否则返回 0。`--irq-replay` 另跑调整引脚时序的对照，保留原退出码。

单源外部中断可选 `--irq-guard`，与 `--irq-replay` 互斥。它保留原版结果，再用相同输入跑一次，在测试台保持已开始应答的请求，暂存与跳转、调用、普通返回、REP、蝶形访存或 RETI 清理重叠的请求，并在控制器未置服务标志时屏蔽重入直到返回。退出码按保护轨迹判定，有风险为 1，未完成为 2，正常结束为 0。保护会改变内核接收中断的时刻，验证原硬件行为时请使用默认模式。详见[中断示例、诊断与边界](docs/IRQ-FIX.md)。图形界面暂未接入这一模式。

上面三个带 `--schedule` 的命令用于复现历史实验。去掉该参数即可观察原程序。

[跳转表与中断示例](examples/irq_flow.asm)从 DM0[256] 加载跳转目标，服务程序包含两层 CALL。分别传入 `INT0@18x1` 和 `INT0@21x1`，可以观察到跳转和 REP 重叠风险。两次保护仿真均得到 R6=0x000180（384）并恢复 SP=0x00FF。跳转表的可重定位条件见[指令手册第 9.1 节](docs/ISA.md)。

[蝶形与长循环示例](examples/irq_resources.asm)展示两种不同的处理。在 `--schedule` 下，汇编器在蝶形后补两拍，避开非零立即数对 DM1 写地址的影响。若运行中恰遇中断，单引脚保护会等共享访存通路空闲再递送。JSON 的 `guarded.activity.holds` 记录每次等待的原因、起点、内核拍数和递送时刻。长循环可能使多个引脚边沿合并，需同时查看 `EDGE_COALESCED` 和实际服务次数。

需要每个边沿都独立响应时，可对单引脚边沿触发程序加 `--irq-deadline N`，按引脚有效到正确向量取指的外部时钟拍数验收。超时或合并返回 1，无法配对或窗口未结束返回 2。已有中断风险仍优先返回 1。[分段循环示例](examples/irq_segmented.asm)把 32 轮 REP 拆为四段，以上四次激励在保护模式下分别用 33、6、8、12 拍响应。时限由使用者指定，省略时沿用默认退出规则。[判定方法与限制](docs/IRQ-FIX.md#逐边沿响应时限)

多路引脚一起使用时，命令行会列出每段应答的来源、取指地址、中断栈层数、保存的返回地址和配对退栈时刻。用[六路示例](examples/irq_priority.asm)观察 INT3 抢占 INT2，或改用 `--irq INT2@22x1 --irq INT0@27x1` 复现同级请求被误清的情况。后一组主程序结果仍为 528，INT0 的服务次数却为零。详见[复现与对照](docs/IRQ-FIX.md#多源仲裁和抢占)。

需要检查多路边沿能否逐次得到服务时，可选 `--irq-queue`。它保留原始结果，再由测试台按优先级逐个输出单拍脉冲。上面的三路命令中，INT1 两次抢占 INT0，随后 INT2 得到服务，最长响应为 56 拍。六路在第 22 和 24 拍各触发一次时，休眠用例最长等待至向量取指共 229 拍。时限包含排队时间。详见[使用条件与逐边沿记录](docs/IRQ-FIX.md#多源边沿排队)。

## 回归验证

- 运行 `python -B -X utf8 -m sim.verify_irq_queue --cross --jobs 5`，对照[原版和排队模式下的服务次数、时刻和堆栈](docs/irq-queue.csv)。
- 运行 `python -B -X utf8 -m sim.verify_irq_priority --cross --jobs 4`，核对[多源仲裁、连续应答和嵌套退栈](docs/irq-priority.csv)。省略 `--jobs` 时串行运行。
- 运行 `python -B -X utf8 -m sim.verify_irq_latency --cross`，核对[六路引脚与三种循环分段](docs/irq-latency.csv)下的响应拍数、清标志边界、合并次数与主程序结果。
- 运行 `python -B -X utf8 -m sim.verify_irq_resources --cross`，对照 [246 组 CALL、RET、蝶形与长 REP 中断](docs/irq-resources.csv)，检查栈读写、蝶形数据、主程序逐次写回和中断服务次数。
- 运行 `python -B -X utf8 -m sim.verify_irq_flow --cross`，逐拍核对间接跳转、REP 和服务程序嵌套调用，见 [176 组中断对照](docs/irq-flow.csv)。
- 运行 `python -B -X utf8 -m sim.verify_layout --cross`，核对六路中断唤醒后通过寄存器跳转或调用的 [48 组混合布局](docs/layout.csv)。用 `--seed` 更换主程序位置、栈地址、间距和运算数据。
- 运行 `python -B -X utf8 -m sim.verify_special --cross` 核对 SQRT、EXP、LOG2、RECIP 和 LEDL 的四种读写路径。见[指令说明第 8.1 节](docs/ISA.md)和[逐组精度记录](docs/special-functions.csv)。
- 运行 `python -B -X utf8 -m sim.verify_mac_flags --cross` 验证 MAC 粘滞标志和 FL0 全宽读回。用 `--seed` 改变输入及标志初值。见[逐程序记录](docs/mac-flags.csv)及[标志说明](docs/ISA.md)。
- 运行 `python -B -X utf8 -m sim.verify_irq_diagnostics --cross` 检查模拟器的风险提示和可选引脚输入对照。见[85 组实测结果](docs/irq-diagnostics.csv)。
- 运行 `python -B -X utf8 -m sim.verify_irq_bursts --cross` 检查持续电平、连续边沿和压栈后取指地址。用[连续中断示例](examples/irq_burst.asm)及[复验命令](docs/IRQ-FIX.md)查看各引脚应答和配对返回次数。
- 运行 `python -B -X utf8 -m sim.verify_irq_guard --cross` 在相同输入下对比[原版和保护模式](docs/irq-guard.csv)，检查逐次主程序写回、中断向量、栈和返回。
- 运行 `python -B -X utf8 -m sim.verify_irq_protocol --cross` 检查首次短应答和[不同程序下的中断握手](docs/irq-protocol.csv)。用 `--seed` 改变测试程序与激励。
- 运行 `python -B -X utf8 -m sim.verify_interrupts --cross`，从独立顶层的六路外部引脚验证停钟、唤醒、中断优先级和 RETI。省略 `--cross` 仅运行 Icarus。INT0、INT1 低电平短脉冲有四组可复现的写回异常，见[逐例记录](docs/interrupts.csv)。增加 `--strict` 可让这些已知异常也触发失败退出。
- 本机运行 `python -B -X utf8 -m sim.verify_verilator`，使用 D 盘的 Verilator 5.054 与 Icarus 逐拍核对五个示例。请参阅[工具路径、二态模型适配与验证边界](docs/WORKLOG-2026-12-24.md)。
- 运行 `python -B -X utf8 -m sim.verify_top`，用[独立测试台](tests/dsp_top_tb.v)实例化原工程 `dsp_top`，与调试器的宏模式对照五个示例。需补齐 `rtl_code/rtl/digital/asip/periph/`。本机 Icarus 实测 125 拍及 5 个初始帧一致。运行 `python -B -X utf8 -m unittest discover -s tests -p test_top.py` 还会逐拍核对原程序、调整版和删去手写 NOP 的点积共 116 帧。[导出、回放与 VCS 验证步骤](docs/WORKLOG-2026-12-24.md)说明了采样方式和适用范围。
- [边界测试](tests/test_boundaries.py)用 Python 整数运算核对有符号饱和与定点舍入，并检查双路访存跨块转发、REP 后分支、外部 RAM 和部分位未知的读写。
- [存储器测试](tests/test_memory.py) 检查编译产物中 8 个时钟门、11 个 PM 宏和 12 个 DM 宏。五个示例分别运行 44、21、27、14、19 拍。固定种子 5501 的程序覆盖所有实装块，按源操作数独立核对 768 次写和 612 次读。另有跨块、地址回卷、未实装地址、X 传播、关钟前写回和人为制造差异的测试。
- [时钟门测试台](tests/clock_gate.v) 单独驱动原版 `clk_gated`，检查关钟延迟、高电平期间使能切换、调试暂停和中断恢复时的时钟输出。汇编调试器内没有中断激励。
- [指令测试](tests/test_asip.py) 使用已知编码和预期结果检查代表性程序。[界面测试](tests/test_gui.py) 检查断点、单步、复位、模式切换、流水线详情、寄存器别名和数值显示。两种存储器模式共用同一 CPU、时钟和外部接口模型，逐拍一致无法排除这些共享逻辑中的错误。

## 环境与边界

本机已验证 Python 3.12、Tk 和 Icarus Verilog 12。运行不需要联网或 pip 包。本版包含 Windows x64 用的 [Icarus 工具包](.tools/ucrt64/)及其[许可证](.tools/ucrt64/share/licenses/iverilog/COPYING)，仍需可用的 MSYS2 UCRT64 运行库。请安装 Python 3.10+（图形界面需要 Tk）并在本地补齐 `rtl_code`。引擎优先选择 `.tools/ucrt64/bin` 下的程序，文件不存在时才从 PATH 查找 `iverilog` 和 `vvp`。Windows 下可运行 `python setup_iverilog.py` 从 MSYS2 包仓库恢复工具，脚本在解压前校验 SHA-256。Python 字节码缓存由本机生成，已从版本控制中排除。

- [汇编器](sim/assembler.py) 从 `rtl_code/vcs/system_defines` 读取编码和寄存器宏。119 个具体译码条目中有 117 个已做汇编编码覆盖检查。当前 `dsp_core.v` 注释掉 IO 模块，IN、OUT 的助记符会报错。编码覆盖不等于所有操作数组合均经过功能验证。
- [仿真引擎](sim/engine.py) 按 `hearing_soc_v.f` 选取 ASIP、JTAG 和 LUT 源文件。Icarus 要求拼接项宽度明确，编译时只在临时副本将 `pm_addr+1` 和 `pm_addr-1` 的常量写为 `16'd1`。退出时清除会话临时目录。修改 RTL 后请重启界面重新编译。
- [测试台](sim/bridge.v)和[存储器连接](sim/memory.vh)在开始取指前直接预装程序和数据。外设寄存器仅存取，外部 DM 按普通 RAM 处理。跳过 bootloader，未连接真实中断、音频处理链和模拟外设。Icarus 以 `-gno-specify` 运行核级功能仿真，未验证全芯片、时序检查或延迟反标。
- 工具在译码地址低 11 位连续 8 拍超出程序末尾时结束，或在 SLEEP 使 MEM_EN 拉低后停止。片内 PM 有 1408 个可用字，每路 DM 有 1536 个可用字。**从 0x0580 开始的未实装 PM 返回零指令字，可能改写 R0。** 请在程序中安排结束路径，详见[手册第 9.2 节](docs/ISA.md)。

