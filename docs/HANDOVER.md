# ASIP DSP 模拟器开发交接

更新于 2026-12-28　·　[本轮工作记录](WORKLOG-2026-12-28.md)　·　[使用说明](../README.md)　·　[指令手册](ISA.md)　·　[验证记录](PROGRESS.md)

**项目目标是让汇编开发者能按源码单步，确认每条指令的实际结果，并在需要时追到具体时钟拍。** 当前可以运行和调试示例，使用配套 RTL 检查寄存器、双路数据存储器和流水线行为。下一项优先工作是拿一段真实产品程序及已知正确的结果做验收。

**交接后的增量**　[原样单步](../README.md#试一试单步调试)保留原有汇编的指令布局，显示执行结果和下一条源码。[流水线栏与特殊寄存器](pipeline-debug.png)可逐拍核对指令来源、操作数和写回。[自动验收指南](ACCEPTANCE.md)介绍内置批次、产品用例模板与错误定位。原始 `ASIP-DSP-2026-12-27.zip` 已含早期单步预览，尚未提供以上完整功能。接手时已逐字节核对压缩包内 151 个文件，并确认本机 RTL 组合摘要和文件表摘要吻合。

## 1　先确认拿到的是哪一版

仓库为 [githubhhy/codex-for-open-source](https://github.com/githubhhy/codex-for-open-source)，交付分支为 `main`。2026-12-28 验证的代码提交是 [`3136b3a`](https://github.com/githubhhy/codex-for-open-source/commit/3136b3a7183520092214476c66b2d20c6af35530)。紧随其后的文档提交同步了本指南和工作记录。要复现当日版本，在仓库根目录执行 `git rev-parse HEAD` 记录当前版本，并用下面的命令检查源码、示例和测试是否有变化。

```powershell
git diff --stat 3136b3a HEAD -- asip.py sim tests examples 自动验收.cmd
git status --short --untracked-files=all
```

`27543fb` 是交接前最后一次 Git 提交。12 月 27 日的 ZIP 还包含当时尚未提交的单步和中断功能。若发现调试器自动补 NOP，先核对检出的版本和命令行是否显式启用了 `--schedule`。

| 接手材料 | 如何确认 |
|---|---|
| 模拟器源码、示例和测试 | 同时具备 [sim/debugger.py](../sim/debugger.py)、[examples/step.asm](../examples/step.asm)、[tests/test_stepping.py](../tests/test_stepping.py)。调试器示例菜单有“单步入门 · 5 + 10”。 |
| 版本与验收材料 | 运行 `git rev-parse HEAD` 和 `git status --short --untracked-files=all`，保留提交及本机改动。确认有[正例报告](acceptance.json)、[两项预期差异](source-diagnostics.json)、[验收入口](../自动验收.cmd)及配套用例。 |
| 私有 RTL 和工艺模型 | **需向项目负责人单独取得匹配的 `rtl_code/`**，与 [asip.py](../asip.py) 同级。交接包和代码仓库都不含这些文件。即使只做汇编，也会在导入时读取其中的定义。 |
| 产品验收材料 | 当前尚缺实际汇编、系数、输入、初始状态和独立确认的预期输出。示例数据可用来检查环境。 |

## 2　准备开发环境

本机验证环境为 Windows x64、Python 3.12.4、Tk 8.6、Icarus Verilog 12。程序用 Python 标准库。以下命令在项目根目录的 PowerShell 中运行，`-B` 避免改写 Python 缓存。图形界面需要可用的桌面和 Tk。

| 相对项目根目录的路径 | 作用 |
|---|---|
| `rtl_code/vcs/hearing_soc_v.f`、`rtl_code/vcs/system_defines/` | 文件表及头文件，含 `mnemonics.h`、`registers.h`、`senior_defines.vh` 等。保留原目录结构。 |
| `rtl_code/rtl/digital/asip/`、`rtl_code/rtl/digital/asic/lut_math/` | 使用 `core`、`jtag` 和数学单元。独立顶层、外部中断测试还需 `asip/periph`。 |
| `rtl_code/libcell/scc55nll_hd_hvt.v` | 三种存储器模式都依赖其中的时钟门。 |
| `rtl_code/mem/` | 默认宏模式、对比模式和顶层测试需 `S55NLLG1PH_X64Y2D32.v` 与 `S55NLLG1PH_X64Y4D24.v`。 |
| `.tools/ucrt64/bin/` | Windows 优先选这里的 `iverilog.exe`、`vvp.exe`。缺失时从 PATH 查找。若提示 DLL 缺失，将本机 MSYS2 UCRT64 运行库目录加入 PATH。本机引擎额外查找 `D:\msys64\ucrt64\bin`。 |

先检查解释器、工具位置及 RTL 文件表。本机从文件表中选出 58 个模块文件。出现缺文件错误时，先核对目录名和配套版本。[工作记录末尾](WORKLOG-2026-12-27.md#配套文件版本核对)提供 67 个配套文件的组合摘要、文件表摘要及计算方法。

```powershell
python -B -X utf8 -c "import sys, tkinter; print(sys.version, tkinter.TkVersion)"
python -B -X utf8 -c "from sim.engine import executable, rtl_sources; print(executable('iverilog'), executable('vvp')); print(len(rtl_sources(peripherals=True)))"
```

独立交叉验证才需要 Verilator 和 G++。本机 [verify_verilator.py](../sim/verify_verilator.py) 中的 `UCRT`、`GCC` 分别指向 `D:/codex_tools/verilator-5.054/ucrt64` 和 `D:/msys64/ucrt64/bin/g++.exe`。在其他电脑上运行 `--cross` 前先核对这两处路径。普通单步和下节的 Icarus 验证可以独立进行。

## 3　第一次运行与验收

建议逐条执行。先让小程序得到正确结果，再跑整套回归。将错误输出连同首个异常周期保存下来。

```powershell
python -B -X utf8 asip.py examples/step.asm --memory compare --trace
python -B -X utf8 asip.py examples/02_dot_product.asm --memory compare --x-dm
python -B -X utf8 -m sim.verify_top
python -B -X utf8 -m sim.verify_acceptance --dsp --report acceptance-report.json
python -B -X utf8 -m unittest discover -s tests
python -B -X utf8 asip.py examples/step.asm --gui
```

| 核对项 | 当前版本的预期 |
|---|---|
| 加法、存储和载入 | 14 拍排空，R2、R3、DM1[8] 均为 `00000F`，逐拍对比一致。 |
| 点积和未初始化数据 | 21 拍排空，ACR0、R3、DM1[8] 均为十进制 122。 |
| 独立顶层 | 5 个程序依次为 44、21、27、14、19 拍。每个再计初始帧，共 130 帧一致。 |
| 自动验收 | 8 个基础用例与 7 个 DSP 用例通过，共检查 90 个启动观察点和 853 个数值。另按[诊断步骤](ACCEPTANCE.md#检查原程序能否暴露错误)复现两处原程序冲突，确认退出码为 1。 |
| 单元测试 | 原始 ZIP 基线 125 项通过，新增自动验收、源码单步、流水线显示和复位逐拍观察后[163 项通过](PROGRESS.md)。检查末尾的 `skipped`，无桌面时部分 Tk 测试可能跳过。 |
| 图形界面 | 用下面的步骤核对预览、当前拍、断点和结束状态。双击 [启动模拟器.cmd](../启动模拟器.cmd) 时默认打开累计和，可从示例菜单切到加法。 |

### 手工核对单步

1. 打开 [01_sum.asm](../examples/01_sum.asm)，选择“指令级”和“有符号”。按五次 **F11**，R2 为 3，AR2 为 1，R0 仍为 0。PC 0005 旁的黄色箭头指向第 10 行 ADD。在这一行加断点，箭头和红点应同时可见。
2. 切到“时钟周期级”，保持 CLK 5 和 PC 0005。R2 和 AR2 仍为 0。按一次 **F11** 到 CLK 6，点击 P3 可见第 10 行 ADD 的 A=0、B=3。切到特殊寄存器页并悬停在第 9 行的 `ar2`，两处均应显示 SR2、AR2 和值 1。[界面示例](pipeline-debug.png)。按到 CLK 8，R2 和 DM1[0] 为 3，WB 可查到第 9 行 LD 的写回。再按一次到 CLK 9，DECODE 为 `----`，PC 箭头指向下一轮第 9 行 LD。切回“指令级”，按 **F11** 后 R2 应为 5。
3. 打开 [step.asm](../examples/step.asm)，保持“指令级”，选择 HEX。按三次 **F11**，PC 停在 ST，R2 为 `00000F`，DM1[8] 仍为 0。给 LD 设置断点。按 **F12** 切到时钟周期级，应先停在第 4 拍，再按 **F12** 到第 6 拍。R2 与 DM1[8] 均为 15。按 **F5** 到结束，R3 也为 15，箭头消失。

**核对启动过程**　选“时钟周期级”再点“汇编 / 复位”。在 CLK −6，复位有效，源码箭头隐藏。逐拍观察三拍复位保持、CLK −2 的初值预装、CLK −1 的 P1 取指锁存，以及 CLK 0 的首条译码。单独切换模式不回退到复位。界面和时序表见[使用说明](../README.md#试一试单步调试)。

**如何理解单步**　F11 按所选模式执行一条源码或走一拍。F10 从任一模式切到时钟周期级并走一拍。F12 也切到时钟周期级，期间后续指令会推进。PC 箭头指向下一条实际执行的源码，保留手写 NOP、延迟槽及 REP 跨轮执行。用[原程序诊断](ACCEPTANCE.md#检查原程序能否暴露错误)复验提前存储和双载入漏写。

## 4　改代码时从哪里开始

| 要改的行为 | 实现入口 | 最先跑的检查 |
|---|---|---|
| 助记符、编码和布局 | [assembler.py](../sim/assembler.py) 的 `assemble` 负责原样汇编。仅历史对照显式用 `assemble_scheduled` 或命令行 `--schedule`。 | [test_asip.py](../tests/test_asip.py)、[test_branches.py](../tests/test_branches.py)、[test_writeback.py](../tests/test_writeback.py) |
| 时钟、访存、端口与寄存器采样 | [bridge.v](../sim/bridge.v)、[memory.vh](../sim/memory.vh)、[engine.py](../sim/engine.py) 的 `Simulation.step`、`compare_frames` 和 `verify_dm` | [test_memory.py](../tests/test_memory.py)、[test_top.py](../tests/test_top.py)、`sim.verify_top` |
| 源码单步、结果预览、断点与显示 | [debugger.py](../sim/debugger.py) 的 `DebugSession` 管理可见状态，[gui.py](../sim/gui.py) 的 `advance`、`render_preview` 管理操作与显示 | [test_stepping.py](../tests/test_stepping.py)、[test_gui.py](../tests/test_gui.py) |
| 命令行、JSON、顶层中断 | [asip.py](../asip.py)、[interrupts.py](../sim/interrupts.py)、[dsp_top_tb.v](../tests/dsp_top_tb.v) | [test_interrupts.py](../tests/test_interrupts.py)、[中断复验方法](IRQ-FIX.md) |
| 用例、检查点和首次差异 | [acceptance.py](../sim/acceptance.py)、[verify_acceptance.py](../sim/verify_acceptance.py)、[内置用例](../examples/acceptance/) | [test_acceptance.py](../tests/test_acceptance.py)、`python -B -X utf8 -m sim.verify_acceptance` |
| 独立预期与跨工具复验 | [golden.py](../sim/golden.py) 覆盖部分语义，[verify_isa.py](../sim/verify_isa.py) 提供基础向量，[verify_top.py](../sim/verify_top.py) 连接独立顶层 | [test_reference.py](../tests/test_reference.py)、[验证记录](PROGRESS.md)中相应章节 |

单独运行某个测试文件时，可用 `python -B -X utf8 -m unittest discover -s tests -p test_stepping.py -v`，替换文件名即可。

### 调试器必须保持的行为

- **不自动修改程序。** 调试、验收和默认导出均不插入 NOP、不重排指令。遇到流水线冲突时显示实际写入或漏写，按实际译码定位下一条源码。历史对照使用单独的调度入口。
- **按时间顺序显示状态。** CLK 0 是地址 0000 的程序字进入译码。传入 `startup=True` 时，[测试台](../sim/bridge.v)在 CLK −6 至 −1 每拍暂停，先发 `B` 帧报告 RST_N、PC 状态机、是否完成预装和 P1 有效性。启动期间不把启动 NOP 加入译码历史。时钟推进前的 PC、IR 与推进后采样的值出现在同条轨迹中，写回可能来自更早的指令。一次指令结果查到译码后最多 6 拍。`next_source()` 还可越过冲刷和地址空洞定位下一条有效源码。`panels(True)` 只合并已经执行的指令产生的结果，`panels(False)` 保留当前时钟状态。导出 DM 跟随所选模式。断点、错误和结束原因按实际走到的拍生效。换程序和切换存储器模式应清空缓存。
- **区分写入和数值变化。** 启用 `+track_writes` 后，桥接层用 `W` 记录写使能与端口选择，`M`、`P`、`T`、`S` 分别传递访存、端口、流水线信号及寄存器状态。按动态译码拍关联来源，避免 REP 中同一 PC 的多次执行互相覆盖。R、ACR 写入相同数值也能留下记录。DM 显示写请求，特殊寄存器与控制流显示选定拍的状态。
- **区分 PC 和取指。** PC 箭头取 `next_source()`，PC_REG 取当拍硬件程序计数器。`DebugSession.stages()` 用当前的取指锁存地址和历史译码帧还原流水线。两个模式下的阶段栏均显示当前时钟，不能从指令结果预览取值。检查 `P6` 端口选择和 `WB` 的实际写回时注意采样沿的区别。
- **更换 RTL 后检查层次和时序。** 重启仿真进程，核对层次引用、寄存器写端口优先级、预览拍数以及存储器预装和读回。用同一程序逐拍比较预览开关前后的寄存器、DM 和结束拍，保留同拍竞争、条件不成立、X 值与 REP 等回归。

## 5　定位问题与验证边界

| 现象 | 优先检查 |
|---|---|
| 只运行汇编也提示找不到文件 | 核对 `rtl_code/vcs/system_defines`。本机引擎按原工程的相对目录取文件，路径层级不能多一层。 |
| 编译超时、子进程异常退出 | 核对 Icarus、UCRT64 运行库和项目目录写权限。受限沙箱中曾出现超时或 `0xC0000005`，本机复验使用允许启动编译器的 Windows 环境。 |
| 两种模式下数值不同 | 先比较当前 CLK 和结果栏的写回 CLK。指令级会先显示结果，时钟周期级等待写回。用 F10 核对真实写使能、条件及来源行。仍有差异时保存前后几拍和最小程序。 |
| 最终寄存器正确，内存或流程异常 | 用 `--trace` 检查 DM 写地址、写数据和顺序，再核对写回、转发和实际分支路径。用 `--x-dm` 检查先读后写。中断还要检查服务次数、栈及返回地址。 |
| 两种存储器模式都给出相同错误 | `compare` 共用 CPU RTL。用独立预期、顶层轨迹和产品已知输出继续核对。跨仿真器一致也可能复现同一个设计问题。 |

核级 GUI 直接预装 PM、DM，保留核级复位和取指启动过程，跳过 I²C 引导加载，外部 DM 用普通 RAM 模拟。IN、OUT 未接入。PM 实装 1,408 字，每路 DM 实装 1,536 字。未实装 PM 返回零字，可能改写 R0。SLEEP 关钟或连续 8 拍越过程序末尾时核级仿真停止。真实外设、音频链、门级时序和实板仍待验证。

外部中断使用命令行 `--irq` 和独立顶层。核对原始硬件请看 `original`。可选的重放、单源保护和多源排队改变输入或递送时序。**229 拍**来自 [six_sleep 排队对照](IRQ-FIX.md#多源边沿排队)，其中 223 拍在测试台等待，送达 RTL 后到向量取指又用了 6 拍。该结果不适用于普通 GUI 单步，也不能作为芯片响应上限。

## 6　接入真实产品程序

**用一段有独立预期的产品汇编做回归。** 优先选择能够分享给开发者、包含一次运算和一次写存储器的最小片段。涉及保密的程序、系数和波形保留在有权限的环境内。

1. 记录源码及 RTL 版本、系数和输入、寄存器与 DM 初值、定点格式、期望结果的来源和允许误差。缺少独立预期时先标记待确认。
2. 按[用例格式](ACCEPTANCE.md)填写预期，用 `python -B -X utf8 -m sim.verify_acceptance 用例.json --report acceptance-report.json` 复验。核对关键写回、循环中间值、DM 地址与最终输出。遇到差异时，在报告指向的源码行设置断点，用 F11/F12 与命令行 `--memory compare --trace` 复查。
3. 将可公开复现的最小用例加入 `tests/`，同时检查单步与连续运行。修复后复跑相关测试和整套回归，在 [PROGRESS.md](PROGRESS.md) 留下命令与结果。

| 每次验收应保留的内容 | 填写项 |
|---|---|
| 环境 | 模拟器提交或快照、RTL 版本或摘要、Python 与仿真器版本、运行模式、命令 |
| 用例 | 程序标识、输入与初值、定点格式、预期来源、容差、停止条件 |
| 结果 | 期望与实际写回、DM 输出、首个差异拍与源码位置、复验结论、未解决事项 |

交付前复查 `git status --short`、`git diff --check` 和 `git diff --cached --name-only`。私有 `rtl_code/` 与 `.tools/asip-*/` 临时目录应留在本机，后者可能含有 RTL 副本。请勿直接打包整个工作目录。
