# ASIP DSP 汇编与仿真

**[第三天工作记录 · 2026-12-26](docs/WORKLOG-2026-12-26.md)**　已支持汇编、单步调试和命令行中断对照，106 项单元测试通过。当前运行依赖配套 RTL，产品程序尚待验收。工作记录中可查看分段前后的中断响应时间和下一步计划。

[正确性验证进度与复验命令](docs/PROGRESS.md)汇总跨仿真器、指令功能、流水线、随机长测、定点 DSP 和中断唤醒的结果与边界。

**首次接手请先读[环境与基线](docs/WORKLOG-2026-12-23.md)和[跨仿真器配置记录](docs/WORKLOG-2026-12-24.md)。** 仓库不包含 `rtl_code/`。请从项目负责人处取得配套文件，按交接文档放在仓库根目录。仅汇编也需要其中的指令和寄存器定义。手册中指向 RTL 的链接在本地补齐文件后可用。

在当前 Windows 电脑上双击 **[启动模拟器.cmd](启动模拟器.cmd)**，或在项目根目录执行 `python asip.py`。默认打开累计和示例，按 **F5** 运行。结束后，R0 和 R4 均显示 `000010`（十进制 16），DM1 地址 0…3 依次为 3、8、6、16。

[汇编指令手册](docs/ISA.md) 包含寄存器表、编码、操作数、标志、寻址、定点计算和流水线注意事项。汇编器采用手册定义的语法。新建或打开 UTF-8 编码的 `.asm` 文件即可使用。

![累计和程序在第 32 个周期向 DM1 写入 16](docs/debugger.png)

## 用 RTL 核对程序

从 **仿真模式** 菜单切换，切换后会重新汇编并复位。三种模式都运行工程的 `dsp_core`、`spec_cmp`、`clk_gated` 和[标准单元库](rtl_code/libcell/scc55nll_hd_hvt.v)里的 `HVT_CLKLANQHDV2`。缺少标准单元库时会提示错误。

| 菜单 | 命令行 | 片内 PM 和 DM |
|---|---|---|
| 55 nm 存储器宏（默认） | `--memory macro` | 原工程 `tb_memories`、PM/DM 封装和 `rtl_code/mem` 里的宏模型 |
| 简化 RAM | `--memory fast` | 用独立数组实现相同的块范围、读延迟和写入时的 Q 输出 |
| 逐拍对比 | `--memory compare` | 同时启动以上两个实例，第一处差异会报告周期、PC、字段和两侧值 |

调试新程序时，建议选 **逐拍对比**，勾选 **未初始化 DM 保留 X**，再按 F5。默认将未赋初值的 DM 清零，勾选后这些位置保留未知值，便于发现先读后写。未实装的片内地址始终读零。界面和快照仍用十六进制显示。寄存器、DM 请求数据、Q/D 输出和片内 DM 读回按位核对 0、1、X、Z，即使两边都显示 `00000X`，也能识别末位组 `000X` 和 `001X` 之间的差异。

从首条指令进入译码开始，工具逐拍检查取指和译码地址、冲刷、关钟请求、指令字、全部 R/ACR/SR、访存记录、PM 与两路 DM 的端口值及 MEM_EN。对比模式结束时（含命令行达到周期上限），工具还会直接读回两个实例各自的 3072 个片内 DM 字，与面板记录逐字核对，不推进时钟。

## 看懂一个周期

- 顶栏的 FETCH 是当前取指地址，DECODE 是当前译码地址，IR 是送入译码器的指令字。绿色源码行与 DECODE 对应。分支冲刷期间 DECODE 显示 `----`。
- **单拍 F10** 推进一个时钟。**下一条 F11** 推进到下一条有源码的有效译码，跳过冲刷和空隙。两者都保留流水线，刚送入的指令可能过几拍才写回。需要观察最后一条指令的结果时，继续推进至排空。
- **运行 F5** 以 1、5、20 Hz 或全速运行。**暂停 F6** 可随时停下。单击行号或按 F9 设置断点，暂停在目标行进入译码时。再次 F5 继续。完成后按 F5 重新开始。全速模式合并刷新面板，底部仍记录最近 1000 拍。
- 中间切换 R0…R31 与 SR0…SR31，底部常显 ACR0…ACR3。顶栏切换十六进制、有符号、无符号，轨迹固定为十六进制。浅绿色表示寄存器值改变或 DM 写请求，浅黄色表示 DM 读。FL0 有效标志为深绿色，未知状态为红色。
- 右侧输入十六进制字地址按回车，可固定观察 DM0、DM1。勾选“跟随访问”会自动定位最近的地址。左箭头表示写入，右箭头表示读取。
- 修改源码会暂停运行。按 Ctrl+Enter 重新汇编并复位，下一次单步或运行也会自动加载新源码。汇编报错时保留上一次的结果。Ctrl+O 打开，Ctrl+S 保存。自带示例默认另存。
- “文件”菜单可导出 PM HEX 和 DM CSV。HEX 每行一个 32 位指令字，空洞以 NOP 填充。`.reg` 和 `.dm0/.dm1` 只初始化测试台，不进入 PM 文件。HEX 未加入 EEPROM 或启动协议的包头。
- “指令手册”可直接查阅本地文档。建议用 Markdown 阅读器打开 [完整版](docs/ISA.md) 查看表格和 RTL 链接。

## 可复现的程序

| 文件 | 可观察结果 |
|---|---|
| [累计和与分支](examples/01_sum.asm) | 4 轮访存，DM1[3] = 16 |
| [双路载入与点积](examples/02_dot_product.asm) | REP、DBLLD、MAC，ACR0、R3、DM1[8] 均为 122 |
| [调用与返回](examples/03_call.asm) | SP 回到 0x100，DM0[0] = 81 |
| [溢出与饱和](examples/04_flags.asm) | R3 = 0x800000，R5 = 0x7fffff，R4、R6 保留两次 FL0 |
| [复数蝶形](examples/05_butterfly.asm) | DM0 保存 12、8，DM1 保存 24、16 |
| [双载入与写回](examples/writeback_hazard.asm) | 汇编器自动补一拍，R5 = 44，R6 和 R7 均为 45 |

点积例中即使删掉 `move.s7` 和 `st` 之间的 `nop`，汇编器也会补齐这一拍，DM1[8] 仍应为 122。

## 命令行

```powershell
python asip.py examples/01_sum.asm --trace
python asip.py examples/02_dot_product.asm --memory compare --x-dm --trace
python asip.py examples/02_dot_product.asm --hex program.hex --json state.json
python asip.py examples/03_call.asm --assemble-only --hex call.hex
python asip.py examples/04_flags.asm --gui
python asip.py examples/irq_sleep.asm --irq INT0@22x3 --limit 100 --irq-replay --json irq.json
python asip.py examples/irq_dispatch.asm --irq INT0@32x1 --limit 100 --json dispatch.json
python asip.py examples/irq_flow.asm --irq INT0@21x1 --irq-guard --limit 115
python asip.py examples/irq_resources.asm --irq INT0@18x1 --irq-guard --limit 260
python asip.py examples/irq_segmented.asm --irq INT0@30x1 --irq INT0@70x1 --irq INT0@110x1 --irq INT0@150x1 --irq-guard --irq-deadline 34 --limit 260
python asip.py examples/irq_burst.asm --irq INT0@22x24 --limit 150 --irq-guard --json guard.json
python -m unittest discover -s tests -v
```

无图形界面时默认最多执行 10000 拍，可用 `--limit 50000` 调整。正常结束返回 0，汇编或仿真错误返回 1，触达周期上限返回 2。JSON 中寄存器值、DM 地址和值为十六进制字符串，DM 只包含初始化或写过的位置。`--trace` 每行列出周期、刚送入流水线的地址和指令字、当拍变化、访存元组（存储区号、十进制字地址、是否写、十六进制值），以及 DM0/DM1 的直接输出 Q、寄存后输出 D 和时钟控制器的 MEM_EN。

### 统一汇编与流水线间隔

图形界面、命令行、仅汇编和 HEX 导出共用同一套编译规则。汇编器检查顺序代码、跳转、返回、延迟槽及 REP 首尾的依赖，按需要补 NOP，重新计算标签和块长度。原文件保持不变。插入记录见命令行输出或 JSON 的 `schedule.before_line`，键为源码行号，值为新增拍数。

例如 `JMP.d3` 的最后一个延迟槽执行 `move.s7 r3,acr0`，目标第一条执行 `st dm1(8),r3`，两条指令紧邻。汇编器会让目标入口先执行一条 NOP，使 ST 取得新值。循环体扩展时，REP 编码中的长度同步更新。

### 编译和运行示例

```powershell
python -B -X utf8 asip.py examples/writeback_hazard.asm --memory compare
python -B -X utf8 asip.py examples/writeback_hazard.asm --assemble-only --hex program.hex
```

运行示例时，双载入前自动增加一条 NOP。R5 为 44，两次读取再加一的结果均为 45。第二条命令导出同一份指令字。详见[写回报告](docs/writeback.csv)和[跨分支、循环复验](docs/schedule.csv)。

建议使用标签表达程序地址，例如 `.reg r19,entry`、`.dm1 72,resume`。如果插入间隔会破坏固定地址、超过容量、超出延迟槽或 REP 长度，或动态目标无法安全重定位，汇编器会报出源码行号。外部中断、程序运行中构造的地址和固定时序仍需按实际程序验证。详见[指令手册第 9 节](docs/ISA.md)。

[中断与间接调用示例](examples/irq_dispatch.asm)用 `addn r5,r4,1` 计算子程序入口。汇编器自动补三拍，分别位于中断服务程序、主程序和间接调用目标。用上面的 `INT0@32x1` 命令运行后，检查 JSON 中的 `schedule.before_line` 和 `original.dm1`。中断返回到 0x008E，随后 CALL 进入 0x0096，RET 回到 0x0093。最终 R6 为 83，R7 为 70，SP 恢复为 0x0100。

### 命令行中断诊断和保护

`--irq INT0@22x3` 从第 22 拍起使 INT0 有效 3 拍，可多次指定。该模式用原工程顶层和片内宏运行固定的外部时钟窗口，在 SLEEP 期间继续观察引脚，输出 R0…7、SP、中断配置和 DM1 访问。默认按原始轨迹判定，检测到风险返回 1，否则返回 0。`--irq-replay` 另跑调整引脚时序的对照，保留原退出码。

单源外部中断可选 `--irq-guard`，与 `--irq-replay` 互斥。它保留原版结果，再用相同输入跑一次，在测试台保持已开始应答的请求，暂存与跳转、调用、普通返回、REP、蝶形访存或 RETI 清理重叠的请求，并在控制器未置服务标志时屏蔽重入直到返回。退出码按保护轨迹判定，有风险为 1，未完成为 2，正常结束为 0。保护会改变内核接收中断的时刻，验证原硬件行为时请使用默认模式。详见[中断示例、诊断与边界](docs/IRQ-FIX.md)。图形界面暂未接入这一模式。

[跳转表与中断示例](examples/irq_flow.asm)从 DM0[256] 加载跳转目标，服务程序包含两层 CALL。分别传入 `INT0@18x1` 和 `INT0@21x1`，可以观察到跳转和 REP 重叠风险。两次保护仿真均得到 R6=0x000180（384）并恢复 SP=0x00FF。跳转表的可重定位条件见[指令手册第 9.1 节](docs/ISA.md)。

[蝶形与长循环示例](examples/irq_resources.asm)展示两种不同的处理。汇编器在蝶形后自动补两拍，避开非零立即数对 DM1 写地址的影响。若运行中恰遇中断，单引脚保护会等共享访存通路空闲再递送。JSON 的 `guarded.activity.holds` 记录每次等待的原因、起点、内核拍数和递送时刻。长循环可能使多个引脚边沿合并，需同时查看 `EDGE_COALESCED` 和实际服务次数。

需要每个边沿都独立响应时，可对单引脚边沿触发程序加 `--irq-deadline N`，按引脚有效到正确向量取指的外部时钟拍数验收。超时或合并返回 1，无法配对或窗口未结束返回 2。已有中断风险仍优先返回 1。[分段循环示例](examples/irq_segmented.asm)把 32 轮 REP 拆为四段，以上四次激励在保护模式下分别用 33、6、8、12 拍响应。时限由使用者指定，省略时沿用默认退出规则。[判定方法与限制](docs/IRQ-FIX.md#逐边沿响应时限)

## 回归验证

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
- 运行 `python -B -X utf8 -m sim.verify_top`，用[独立测试台](tests/dsp_top_tb.v)实例化原工程 `dsp_top`，与调试器的宏模式对照五个示例。需补齐 `rtl_code/rtl/digital/asip/periph/`。本机 Icarus 实测 125 拍及 5 个初始帧一致。[导出、回放与 VCS 验证步骤](docs/WORKLOG-2026-12-24.md)说明了采样方式和适用范围。
- [边界测试](tests/test_boundaries.py)用 Python 整数运算核对有符号饱和与定点舍入，并检查双路访存跨块转发、REP 后分支、外部 RAM 和部分位未知的读写。
- [存储器测试](tests/test_memory.py) 检查编译产物中 8 个时钟门、11 个 PM 宏和 12 个 DM 宏。五个示例分别运行 44、21、27、14、19 拍。固定种子 5501 的程序覆盖所有实装块，按源操作数独立核对 768 次写和 612 次读。另有跨块、地址回卷、未实装地址、X 传播、关钟前写回和人为制造差异的测试。
- [时钟门测试台](tests/clock_gate.v) 单独驱动原版 `clk_gated`，检查关钟延迟、高电平期间使能切换、调试暂停和中断恢复时的时钟输出。汇编调试器内没有中断激励。
- [指令测试](tests/test_asip.py) 使用已知编码和预期结果检查代表性程序。[界面测试](tests/test_gui.py) 检查断点、单步、复位、模式切换和数值显示。两种存储器模式共用同一 CPU、时钟和外部接口模型，逐拍一致无法排除这些共享逻辑中的错误。

## 环境与边界

本机已验证 Python 3.12、Tk 和 Icarus Verilog 12。运行不需要联网或 pip 包。本版包含 Windows x64 用的 [Icarus 工具包](.tools/ucrt64/)及其[许可证](.tools/ucrt64/share/licenses/iverilog/COPYING)，仍需可用的 MSYS2 UCRT64 运行库。请安装 Python 3.10+（图形界面需要 Tk）并在本地补齐 `rtl_code`。引擎优先选择 `.tools/ucrt64/bin` 下的程序，文件不存在时才从 PATH 查找 `iverilog` 和 `vvp`。Windows 下可运行 `python setup_iverilog.py` 从 MSYS2 包仓库恢复工具，脚本在解压前校验 SHA-256。仓库同时保存了 Python 3.12 缓存，开发时可用 `python -B` 避免改写这些文件。

- [汇编器](sim/assembler.py) 从 `rtl_code/vcs/system_defines` 读取编码和寄存器宏。119 个具体译码条目中有 117 个已做汇编编码覆盖检查。当前 `dsp_core.v` 注释掉 IO 模块，IN、OUT 的助记符会报错。编码覆盖不等于所有操作数组合均经过功能验证。
- [仿真引擎](sim/engine.py) 按 `hearing_soc_v.f` 选取 ASIP、JTAG 和 LUT 源文件。Icarus 要求拼接项宽度明确，编译时只在临时副本将 `pm_addr+1` 和 `pm_addr-1` 的常量写为 `16'd1`。退出时清除会话临时目录。修改 RTL 后请重启界面重新编译。
- [测试台](sim/bridge.v)和[存储器连接](sim/memory.vh)在开始取指前直接预装程序和数据。外设寄存器仅存取，外部 DM 按普通 RAM 处理。跳过 bootloader，未连接真实中断、音频处理链和模拟外设。Icarus 以 `-gno-specify` 运行核级功能仿真，未验证全芯片、时序检查或延迟反标。
- 工具在译码地址低 11 位连续 8 拍超出程序末尾时结束，或在 SLEEP 使 MEM_EN 拉低后停止。片内 PM 有 1408 个可用字，每路 DM 有 1536 个可用字。**从 0x0580 开始的未实装 PM 返回零指令字，可能改写 R0。** 请在程序中安排结束路径，详见[手册第 9.2 节](docs/ISA.md)。

