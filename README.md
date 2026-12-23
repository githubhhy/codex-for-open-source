# ASIP DSP 汇编与仿真

**首次接手请先读[工作记录与开发交接](docs/WORKLOG-2026-12-23.md)。** 仓库不包含 `rtl_code/`。请从项目负责人处取得配套文件，按交接文档放在仓库根目录。仅汇编也需要其中的指令和寄存器定义。手册中指向 RTL 的链接在本地补齐文件后可用。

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

调试新程序时，建议选 **逐拍对比**，勾选 **未初始化 DM 保留 X**，再按 F5。默认将未赋初值的 DM 清零，勾选后这些位置保留未知值，便于发现先读后写。未实装的片内地址始终读零。显示和对比使用十六进制，含 X 的半字节会丢失部分位信息。两边都显示 X 时，仍需检查数据来源。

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

点积例中尝试删掉 `move.s7` 和 `st` 之间的 `nop`，就能观察到 ST 取了 R3 的旧值。汇编器会提示这一特定风险，不会自动插入 NOP。

## 命令行

```powershell
python asip.py examples/01_sum.asm --trace
python asip.py examples/02_dot_product.asm --memory compare --x-dm --trace
python asip.py examples/02_dot_product.asm --hex program.hex --json state.json
python asip.py examples/03_call.asm --assemble-only --hex call.hex
python asip.py examples/04_flags.asm --gui
python -m unittest discover -s tests -v
```

无图形界面时默认最多执行 10000 拍，可用 `--limit 50000` 调整。正常结束返回 0，汇编或仿真错误返回 1，触达周期上限返回 2。JSON 中寄存器值、DM 地址和值为十六进制字符串，DM 只包含初始化或写过的位置。`--trace` 每行列出周期、刚送入流水线的地址和指令字、当拍变化、访存元组（存储区号、十进制字地址、是否写、十六进制值），以及 DM0/DM1 的直接输出 Q、寄存后输出 D 和时钟控制器的 MEM_EN。

## 回归验证

- [存储器测试](tests/test_memory.py) 检查编译产物中 8 个时钟门、11 个 PM 宏和 12 个 DM 宏。五个示例分别运行 44、21、27、14、19 拍。固定种子 5501 的程序覆盖所有实装块，按源操作数独立核对 768 次写和 612 次读。另有跨块、地址回卷、未实装地址、X 传播、关钟前写回和人为制造差异的测试。
- [时钟门测试台](tests/clock_gate.v) 单独驱动原版 `clk_gated`，检查关钟延迟、高电平期间使能切换、调试暂停和中断恢复时的时钟输出。汇编调试器内没有中断激励。
- [指令测试](tests/test_asip.py) 使用已知编码和预期结果检查代表性程序。[界面测试](tests/test_gui.py) 检查断点、单步、复位、模式切换和数值显示。两种存储器模式共用同一 CPU、时钟和外部接口模型，逐拍一致无法排除这些共享逻辑中的错误。

## 环境与边界

本机已验证 Python 3.12、Tk 和 Icarus Verilog 12。运行不需要联网或 pip 包。本版包含 Windows x64 用的 [Icarus 工具包](.tools/ucrt64/)及其[许可证](.tools/ucrt64/share/licenses/iverilog/COPYING)，仍需可用的 MSYS2 UCRT64 运行库。请安装 Python 3.10+（图形界面需要 Tk）并在本地补齐 `rtl_code`。引擎优先选择 `.tools/ucrt64/bin` 下的程序，文件不存在时才从 PATH 查找 `iverilog` 和 `vvp`。Windows 下可运行 `python setup_iverilog.py` 从 MSYS2 包仓库恢复工具，脚本在解压前校验 SHA-256。仓库同时保存了 Python 3.12 缓存，开发时可用 `python -B` 避免改写这些文件。

- [汇编器](sim/assembler.py) 从 `rtl_code/vcs/system_defines` 读取编码和寄存器宏。119 个具体译码条目中有 117 个已做汇编编码覆盖检查。当前 `dsp_core.v` 注释掉 IO 模块，IN、OUT 的助记符会报错。编码覆盖不等于所有操作数组合均经过功能验证。
- [仿真引擎](sim/engine.py) 按 `hearing_soc_v.f` 选取 ASIP、JTAG 和 LUT 源文件。Icarus 要求拼接项宽度明确，编译时只在临时副本将 `pm_addr+1` 和 `pm_addr-1` 的常量写为 `16'd1`。退出时清除会话临时目录。修改 RTL 后请重启界面重新编译。
- [测试台](sim/bridge.v)和[存储器连接](sim/memory.vh)在开始取指前直接预装程序和数据。外设寄存器仅存取，外部 DM 按普通 RAM 处理。跳过 bootloader，未连接真实中断、音频处理链和模拟外设。Icarus 以 `-gno-specify` 运行核级功能仿真，未验证全芯片、时序检查或延迟反标。
- 工具在译码地址低 11 位连续 8 拍超出程序末尾时结束，或在 SLEEP 使 MEM_EN 拉低后停止。片内 PM 有 1408 个可用字，每路 DM 有 1536 个可用字。**从 0x0580 开始的未实装 PM 返回零指令字，可能改写 R0。** 请在程序中安排结束路径，详见[手册第 9.2 节](docs/ISA.md)。

