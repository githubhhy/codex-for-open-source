# 用已知结果验收汇编程序

在 Windows 上双击项目根目录的 [自动验收.cmd](../自动验收.cmd)，会运行[内置用例](../examples/acceptance/)，并在根目录生成 `acceptance-report.json`。也可以把一个或多个 JSON 用例拖到这个脚本上。重复运行会更新上次的报告。要保留多份结果，可在项目根目录用命令行指定不同文件名。

```powershell
python -B -X utf8 -m sim.verify_acceptance
python -B -X utf8 -m sim.verify_acceptance --dsp --report acceptance-report.json
python -B -X utf8 -m sim.verify_acceptance examples/acceptance/fir_q12.json --report fir-report.json
python -B -X utf8 -m sim.verify_acceptance examples/acceptance/step.json examples/acceptance/01_sum.json
```

加上 `--dsp` 会在所选用例后追加 FIR、Biquad、FFT4、IFFT4、复数乘法、AGC 和 WOLA4。省略用例路径时共运行 15 个用例。七组扩展程序及预期由[定点参考计算](../sim/verify_dsp.py)在内存中生成，报告中以 `dsp_` 开头的用例名用于标识它们。每个输出字都检查 DM1 写入地址、写入值和最终值，同时要求 DM0 无写入。

命令行可在没有桌面的环境里运行。配套 RTL、Icarus 和 Python 的要求见[交接指南](HANDOVER.md)第 2 节。[本机扩展报告](acceptance.json)记录了 15 个用例。当前还缺真实产品程序与独立预期，不能据此确认产品正确性。

## 检查原程序能否暴露错误

自动验收始终按源码执行，报告标记 `assembly: source`。汇编时不补 NOP，不移动标签。识别到的流水线风险列在 `pipeline_risks` 中，验收对照独立给出的预期判断结果。内置通过用例使用单独的[调整顺序版 FIR](../examples/fir_q12_ordered.asm)和[调整顺序版双载入](../examples/writeback_ordered.asm)。

下面的命令保留原程序和算法预期。两例均应报告差异，退出码为 1。详见[原程序诊断报告](source-diagnostics.json)。

```powershell
python -B -X utf8 -m sim.verify_acceptance examples/diagnostics/fir_q12.json examples/diagnostics/writeback_hazard.json --report source-diagnostics.json
```

| 原程序 | 可在 F11 中核对的结果 |
|---|---|
| [四抽头 FIR](../examples/fir_q12.asm) | 第 18 行 ST（PC 0009，第 15 拍译码）在第 17 拍把 0 写到 DM1[8]，预期为 −3。第 19 拍 R3 才变为 −3。 |
| [双载入](../examples/writeback_hazard.asm) | 第 15 行 DBLLD（PC 0006，第 6 拍译码）在第 10 拍没有写回 R5，实际为 23，预期为 44。 |

## 新增一个用例

把汇编和 JSON 放在同一个本地目录。例如下面的 `gain.asm` 先把 −7 加倍，再写入 DM1 的字地址 8。

```asm
.dm0 0, -7
ld r0, dm0(0)
add r1, r0, r0
st dm1(8), r1
```

配套的 `gain.json` 可写为

```json
{
  "program": "gain.asm",
  "reference": "手算 −7 × 2 = −14，只有一次输出",
  "format": "24 位带符号整数",
  "x_dm": true,
  "limit": 50,
  "writes": {"R1": [-14], "DM0": [], "DM1": [[8, -14]]},
  "final": {"R1": -14, "DM1[8]": -14}
}
```

执行 `python -B -X utf8 -m sim.verify_acceptance 路径/gain.json`。程序路径相对 JSON 所在目录解析，两个文件都用 UTF-8。输入、系数和初值沿用汇编的 `.reg`、`.dm0` 和 `.dm1`，保证命令行和界面加载相同数据。真实数据、源码、用例与报告建议留在有权限的本地目录。报告会包含文件名、参考说明、数值、错误上下文和部分机器码。

## 如何选择检查项

`program`、`reference` 必填。预期值应来自手算、已确认的算法模型或实测基准。至少提供 `final`、`writes`、`checkpoints` 中的一项。不要用同次仿真生成的输出充当独立预期。

| 字段 | 说明 |
|---|---|
| `final` | 结束拍的寄存器或 DM 值。只检查列出的目标。可用 `R0`…`R31`、`ACR0`…`ACR3`、`SP`、`FL0` 等面板名称及 `DM0[0]`、`DM1[8]`。名称大写，DM 下标是十进制字地址。 |
| `writes` | 按每个指定寄存器或每路 DM 分别检查完整写入顺序。R 和 ACR 用数值数组，按写使能计数，写入相同值也计一次。DM 用 `[字地址, 值]` 数组，检查写请求，含 CALL 压栈。空数组要求全程零写入。省略的目标不限定写入序列。 |
| `checkpoints` | 以十进制拍号字符串为键、目标值为内容，例如 `{"5": {"R2": 0, "DM1[8]": 15}}`。第 0 拍为初始帧。检查点读取当拍可见状态，未到达就结束会失败。要限制不同目标间的相对时序，可组合多个检查点。 |
| `format` | 记录输入、系数、累加器与输出的定点约定。默认整数。比较使用原始字，不根据描述自动缩放。 |
| `x_dm` | 默认 `false`，未初始化的 DM 清零。设为 `true` 时保留未知值。数值检查遇到 X 或 Z 一律失败。 |
| `stop`、`cycles`、`limit` | 默认要求 `drain` 排空，也可指定 `sleep` 关钟。可选 `cycles` 指定准确结束拍，`limit` 默认 10000。超时、进入未实装 PM 结束或停止原因不符均失败。 |

**数值和误差**　可写十进制整数或带 `0x` 的十六进制字符串。按目标位宽解释补码，R 和 DM 为 24 位、ACR 为 56 位、特殊寄存器为 16 位。默认逐位准确。允许 ±1 个最低有效位时，把单个数值改成 `{"value": -14, "tolerance_lsb": 1}`。误差为有符号实际值减有符号预期值，不跨正负极限回绕。地址、写入次数和顺序始终严格比较。

## 定位首个差异

例如把[加法用例](../examples/acceptance/step.json)的副本中第 6 拍的 R2 预期从 15 改为 16，报告会指向 **CLK 6、PC 0002、第 4 行、译码 CLK 2**。第 4 行的加法在第 2 拍进入译码，第 6 拍才写回。可在源码第 4 行下断点，在指令级按 F11 看结果，再按 F12 到第 6 拍。第 5 拍就能看到 DM1[8] 的写入。

- 检查点和写入序列在到达对应拍时核对。只写 `final` 时，最早能确认不一致的时间是结束拍。要找出循环中第一次算错的位置，请补充中间写回序列。
- 报告的 `failure` 记录发现差异的拍和能关联到的来源。R、ACR 通过动态写回拍关联，DM 写请求通过预览关联。双载入目标漏写时关联到该次译码。其他缺少写入或只有状态快照的情况，查看当前译码和 `last_source`，后者仅供定位。相邻机器码按 PM 地址排列，分支执行顺序可用 `asip.py 文件.asm --memory compare --trace` 查看。
- 批次中某个用例失败后，其余用例继续。退出码 0 表示全部通过，1 表示存在验收差异，2 表示用例、加载、编译或报告等错误。两类问题同时出现时返回 2。已有的非验收文件不会被报告覆盖。

## 复核报告所用的版本

交付前先记下 `git rev-parse HEAD` 和 `git status --short` 的输出。报告的 `environment.simulator_sha256` 只覆盖[验收脚本列出的八个文件](../sim/verify_acceptance.py)，界面与测试的版本请看 Git 提交号。`source_sha256`、`case_sha256` 和 `generator_sha256` 分别核对汇编、用例和扩展用例生成器。配套模型与文件表的算法见[原始交接记录](WORKLOG-2026-12-27.md#配套文件版本核对)。

这些摘要按原始字节计算。仓库中的[换行规则](../.gitattributes)将验收代码、汇编示例和用例 JSON 固定为 LF。若更新前的工作目录保留了 CRLF，同一份程序也会产生不同的摘要。请先检查 `git ls-files --eol -- sim/bridge.v examples/01_sum.asm`。仅在确认输入、程序和预期的变化后更新基准报告。产品用例的报告保留在授权环境内。

## 覆盖边界

正常运行路径逐拍比较宏存储器与简化 RAM，结束时读回片内 DM。同时独立启动一份宏存储器调试会话，逐拍核对可见状态、内存和停止原因。每次有效源码译码都取一次指令级预览。验收会在目标拍同时核对预览值、执行后面板上的 R、ACR 及已实装存储写入结果，并检查预览给出的控制或特殊寄存器状态。时钟周期级面板逐拍与连续运行对照。冲刷和地址空隙中的 PC 箭头需与随后实际执行的源码一致。双载入提示漏写时，还要核对该次译码的写使能与当拍实际寄存器值。单步和连续运行的流水线风险按拍比对。对未实装 DM 的写请求不代表数据已保存，检查实际存储值时需另加 `final` 或 `checkpoints`。

每个用例先核对 CLK −6 到 −1 的启动状态，包括复位、程序计数器状态机、预装时机、首次地址锁存和启动 NOP。启动期间不应出现有效源码、提前写回或访存。报告的 `startup_cycles` 单独记录启动拍数（正常为 6）。`cycles`、`limit`、`checkpoints` 和所有结果时间仍沿用地址 0000 首次译码为 CLK 0 的时标。

进入程序后，流水线检查使用独立连续运行的最近五帧。P1 和 PC_REG 应与上一拍 FETCH 相同，P1 指令字应与下一拍冲刷前的 PM 数据相同。P2～P6 核对动态译码时间、地址、指令字、行号和冲刷状态，并单独检查 P6 是否选中。相同地址的 REP 各轮按时钟区分。宏与简化 RAM 还逐拍对比流水线类型、条件、操作数和 ALU、MAC 总线。

批量验收不操作窗口。[图形界面回归](../tests/test_gui.py)另经 Tk 回调检查模式切换、PC 箭头与断点、流水线展开与刷新、源码悬停及寄存器别名、F11、F12、F5 及两种模式的 DM 导出。在[调整顺序版四抽头 FIR](../examples/fir_q12_ordered.asm)中可逐次观察 ACR0 的 14336、10240、8704 和 −9728。算术右移 12 位得到 −3，DM1[8] 在第 18 拍写入，R3 在第 19 拍写回。

上述路径共用 CPU RTL，独立预期的覆盖范围取决于用例本身。中断唤醒、外设时序和音频整链需另外验收。
