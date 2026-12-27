# 在模拟器中诊断中断

命令行的 `--irq` 模式通过原工程的 dsp_top 和引脚测试台，直接运行用户汇编。Python 负责输入、记录和判定。默认保留原版信号。单引脚连续中断可以显式启用下文的保护模式。只修改了模拟器和[仿真测试台](../tests/dsp_top_tb.v)，未修改原工程 RTL。

## 复现与对照

```powershell
python -B -X utf8 asip.py examples/irq_sleep.asm --irq INT0@22x3 --limit 100 --irq-replay --json irq.json
```

`INT0@22x3` 表示从外部时钟第 22 拍开始使 INT0 有效 3 拍。INT0、1、3、5 低有效，INT2、4 高有效。可重复指定 `--irq`。同一拍按引脚合并，同一引脚上的重叠脉冲按持续有效处理。窗口从 0 拍初始状态到 `--limit` 拍，包含停钟期间的外部时钟。引脚激励须完整落入窗口。图形界面沿用原核级后端。

[示例](../examples/irq_sleep.asm)使用低电平 INT0 和高优先级下降沿 INT1。正常完成后 R6 为 528（0x000210），R7 为 77，R0、R1 为各自的服务次数。以上命令的原始输入在第 28 拍报告 SHORT_ACK，R6 为 529（0x000211）。仅在指定 `--irq-replay` 时，另用 INT0@22x4 跑一次，得到 R6 为 528。两次各自有独立的引脚和状态记录，不会以对照结果覆盖原始结果。

| 诊断 | 触发信号 | 可选对照如何改变输入 |
|---|---|---|
| SHORT_ACK | 一段应答开始时请求已撤销 | 若能唯一定位 INT0 或 INT1 的电平脉冲，将它延长 1 拍 |
| SOURCE_CHANGE | 连续应答且请求有效时来源变化 | 将后来的脉冲推迟至检测拍之后 3 拍 |
| FOREIGN_CLEAR | 已确认压栈并取到本路向量，但压栈拍或下一拍清掉了另一条未获应答的 INT0/1 边沿标志 | 仅当能定位到清除前 4 拍的独立边沿，才将它推迟到清除后 1 拍 |
| RETI_OVERLAP | RETI 清除时或之前两个内核拍出现新请求 | 将后来的脉冲推迟至清除后 1 拍 |
| BRANCH_OVERLAP | 请求在跳转或调用尚未结束时被采样，应答开始时仍有效 | 保留原始输入，可用单引脚保护对照 |
| RET_OVERLAP | 普通 RET 尚未结束就采样了请求，应答开始时仍有效 | 同上 |
| BUTTERFLY_OVERLAP | 采样请求时蝶形仍在占用地址生成单元，应答开始时请求仍有效 | 同上 |
| REP_OVERLAP | 请求在 REP 控制状态尚未结束时被采样，应答开始时仍有效 | 保留原始输入，可用单引脚保护对照 |
| VECTOR_MISS | 连续两拍应答后，DM1 在旧 SP 写入、SP 加一，但同拍取指地址不等于应答向量 | 保留现场，不推断替代激励 |

对照按本机输入同步及仲裁延迟寻找来源，只尝试一次。多项风险、来源不明确、超出窗口或同源脉冲冲突时不试跑。对照是外部输入假设，不能说明原硬件已修复，也不能据此规定最小脉宽。过短的观察窗口可能遗漏后续风险。未报告上述风险不代表程序其余功能正确。

`--json` 的 original 和 replay 分别记录实际脉冲、外部与内核时钟、R0…7、SP、中断配置、DM1 访问及诊断。未对照时 replay 为空。`--trace` 增加逐拍数据。中断模式使用原版片内宏和零初始化，仅提供当前顶层采样字段。默认模式和 `--irq-replay` 均按原始结果退出，检测到风险返回 1，否则返回 0。

## 多源仲裁和抢占

[六路示例](../examples/irq_priority.asm)启用所有外部引脚，INT1、INT3、INT5 为高优先级。R0…R5 分别记录服务次数，主程序把 1 至 32 加入 R6，结束时写 R7=77。INT2…5 的服务程序使用 `clrb int_flag,位号` 读改写，避免用常数 0 抹掉其他挂起位。示例没有验证任意并发软件写入的原子性。

```powershell
python -B -X utf8 asip.py examples/irq_priority.asm --irq INT2@22x1 --irq INT3@32x1 --limit 150 --json nested.json
python -B -X utf8 asip.py examples/irq_priority.asm --irq INT2@22x1 --irq INT0@27x1 --limit 150 --irq-replay --json lost.json
python -B -X utf8 asip.py examples/irq_priority.asm --irq INT0@22x1 --irq INT1@26x1 --limit 150 --irq-replay --json switched.json
```

| 输入 | 应答及写栈 | 程序结果 |
|---|---|---|
| INT2 后由 INT3 抢占 | 第 30 拍 DM1[00FF] 存 0088，第 38 拍 DM1[0100] 存 002E。第 48、56 拍依次退栈 | R2、R3 各加 1，SP 恢复到 00FF，退出 0 |
| 同级 INT2 后到达 INT0 | 第 30 拍取到 002B，第 31 拍 INT0 标志被清除，INT0 没有进入服务 | 原始 R0=0，报告 FOREIGN_CLEAR。对照改为 INT0@32x1，R0=1。两次 R6 均为 528，退出 1 |
| INT0 应答期间到达 INT1 | 第 28、29 拍的有效请求向量从 0003 变成 0013，应答持续到第 30 拍 | 原始 R0=2、R1=0，报告 SOURCE_CHANGE。对照将 INT1 推迟到第 32 拍，两路各服务一次，退出 1 |

**如何判断清错标志。** 控制器在应答期间仍会更新来源。即使第二拍 REQ 已经拉低，延迟的自动清除逻辑仍可能选中另一引脚。模拟器要求该引脚已使能、处于边沿模式，前一拍来源指向它，且清除信号有效、挂起位由 1 降为 0。如果该引脚在清除拍或前一拍有有效请求，可能已进入正常抢占，不据此报告漏服务。此项只诊断 INT0、INT1 自动清除窗口，不能检测任意软件清标志导致的丢失。

多引脚命令会列出每段 ACK。JSON 的 `activity.responses` 中，`ack`、`ack_last` 是已观察到的应答首末拍，`sources` 只记录 REQ 有效的首个向量及其变化。`depth` 是成功识别的中断栈层数，普通 CALL 不计入。`address`、`resume` 是压栈字地址和保存值，`pop` 仅在读地址和数据匹配且随后观察到 RETI 清除时填入。连续应答跨来源时，保留原始 `dm1` 读写，不为无法配对的写入指定层数。保存值能被原样读回也可能是错误的返回地址，需核对恢复后的指令和写回。

两路边沿的[验证报告](irq-priority.csv)覆盖运行、休眠、同级仲裁及高优先级抢占。报告按用例重新配置优先级，示例文件保持固定配置。多源输入不支持 `--irq-guard`，可使用下节的排队模式检查逐边沿时限。

## 多源边沿排队

`--irq-queue` 保留原版轨迹，再用相同的输入时间表驱动[测试台](../tests/dsp_top_tb.v)的边沿队列。**排队会改变实际送到 dsp_top 的引脚时刻和脉宽。** 评估芯片原始行为时请查看 `original`。此选项与 `--irq-guard`、`--irq-replay` 互斥。

```powershell
python -B -X utf8 asip.py examples/irq_priority.asm --irq INT0@22x1 --irq INT1@26x1 --irq INT2@26x1 --irq INT1@28x1 --irq-queue --irq-deadline 60 --limit 150 --json queue.json
```

原版在第 29 拍切换应答来源，第 72 拍压栈后未取到正确向量，结束时 R0…R2 分别为 3、0、0，R6=525，SP=0x100。排队后 INT1 两次抢占 INT0，随后主程序恢复并响应 INT2。R0…R2 分别为 1、2、1，R6=528，SP=0xFF。

| 来源 | 输入拍 | 递送至 RTL | 向量取指 | 从输入到取指 | 配对退栈 |
|---|---:|---:|---:|---:|---:|
| INT0 | 22 | 22 | 30 | 8 | 72 |
| INT1 | 26 | 31 | 37 | 11 | 47 |
| INT1 | 28 | 51 | 57 | 29 | 67 |
| INT2 | 26 | 76 | 82 | 56 | 92 |

- **输入条件**　从首个边沿前一拍至观察结束，所有用到的引脚须保持使能、边沿触发及固定优先级。连续有效多拍或重叠的脉冲仅计一次，需先回到无效电平才有第二个边沿。仅验证外部引脚，不支持并发内部请求和软件置位。
- **递送策略**　每路独立计数。空闲时优先选择高优先级，同级选编号较小的引脚，每次输出一拍。已送出的请求会等待应答结束和挂起标志清除，后来到达的高优先级请求需等到下一次选择。低优先级服务期间允许高优先级抢占。遇到未完成的控制流、蝶形访存或 RETI 清理时，测试台还会暂缓内核请求。按固定优先级排队时，低优先级可能长期等待。
- **读取结果**　`queued.activity.queue` 按原始输入顺序记录引脚、起始拍 `start`、实际递送拍 `drive`、应答 `ack`、向量取指 `vector_clk`、总延迟 `latency` 和返回清除 `clear`。未观察到的事件保留 null。用 `--trace` 可逐拍对照 `pins` 与 `driven`，位 0 对应 INT0。
- **时限和退出码**　队列模式按 `queued` 判定。总延迟从原始输入算起，包含排队、同步、唤醒和暂缓。例中时限设为 56 拍恰好通过，55 拍超时。完整且无风险、满足所设时限时返回 0，检测到风险、配置错误或完整轨迹超时返回 1，仍有排队、在途、未配对或返回未完成的事件时返回 2。窗口不足时可增大 `--limit`。

[834 组对照](irq-queue.csv)包含两路冲突、三路同时到达、重复边沿和六路密集输入。休眠用例 `six_sleep` 中，INT0 至 INT5 均在外部第 22、24 拍各触发一次。原版在观察窗内各路服务次数为 `0 1 0 1 0 0`，报告 `VECTOR_MISS`。启用队列后 12 次服务均完成。

**最长 229 拍来自排队模式下 INT4 的第二个边沿。** 该边沿第 24 拍到达，第 247 拍送至 RTL，第 253 拍取到向量。测试台等待 223 拍，递送后再用 6 拍。原版没有该边沿对应的完整服务记录。队列未设硬件容量上限，实测结果不能用作芯片响应上限或 GUI 单步耗时。

## 持续电平和连续边沿

使用[短服务程序](../examples/irq_burst.asm)分别观察 INT0 的持续低电平和 INT1 的两次下降沿。

```powershell
python -B -X utf8 asip.py examples/irq_burst.asm --irq INT0@22x24 --limit 100 --json level.json
python -B -X utf8 asip.py examples/irq_burst.asm --irq INT1@22x1 --irq INT1@28x1 --limit 100
python -B -X utf8 asip.py examples/irq_burst.asm --irq INT1@22x1 --irq INT1@29x1 --limit 100
```

第一条命令中，INT0 只拉低一次。第 30、40、50 拍均有压栈，前两次取指进入 0x0003。第 50 拍取指为 0x008C，触发 VECTOR_MISS。第 100 拍 R0 为 2、R6 为 525、SP 为 0x0101。后两条命令只相差一个外部时钟周期，用来检查第二次边沿与挂起标志清除的关系。

JSON 的 `activity.pins` 按引脚记录实际有效段起点、应答段、确认压栈、正确向量取指和配对返回的次数。`activity.responses` 记录应答开始、向量、压栈时刻、压栈拍取指地址和 RETI 清除时刻。按栈顺序匹配清除前一个内核拍的 DM1 读地址和数据。连续应答中发生来源切换时，不将多次写入强行归给某个引脚。配对次数仅反映上述证据，不能代替对用户程序副作用的验证。

以下观察提示保存在 `activity.notes`。默认模式下它们不单独触发失败退出。

- `LEVEL_REPEAT` 表示同一引脚的向量取指次数多于有效电平段数。服务结束时电平仍有效可以再次触发。
- `EDGE_COALESCED` 表示已使能的边沿触发引脚有后续边沿到达时标志仍挂起，窗口结束后观察到的向量取指少于边沿。相邻两拍连续有效只计一段。
- `WINDOW_OPEN` 表示窗口末尾仍有近期输入、已使能的挂起标志、请求、服务或返回过程。增大 `--limit` 可区分尚未观察完和状态长期未清除的情形。

## 单引脚中断握手保护

```powershell
python -B -X utf8 asip.py examples/irq_burst.asm --irq INT0@22x24 --limit 150 --irq-guard --trace --json guard.json
python -B -X utf8 asip.py examples/irq_sleep.asm --irq INT0@22x3 --limit 100 --irq-guard
```

原版[取指状态机](../rtl_code/rtl/digital/asip/core/pc_fsm.v#L124)在新请求上升沿保存当前状态，优先于 RETI 的延迟清理。立即再次进入中断会保存返回过程中的 s13，下一次紧接的请求可能恢复到该状态，出现写栈却未取向量的现象。若持续电平恰在应答开始时撤销，还会出现短应答。

指定 `--irq-guard` 后，先跑原版，再用同一程序、外部时钟和引脚激励重跑。测试台根据有效内核时钟沿上的请求、来源、应答、服务状态、取指控制状态和返回清理信号推进握手，在接口用 `force/release` 控制 `int_req` 和 `int_src`。PC、栈、控制器服务标志和寄存器结果均来自实际仿真。保护逻辑不读取原版运行结果、程序地址、用例名或预期寄存器值。该模式改变中断递送时序，仅用于模拟器功能验证。

| 轨迹 guard | 处理规则 |
|---|---|
| 0 直通 | 正常请求维持原信号。仅唤醒而未进入应答的脉冲不补发 |
| 1 暂存 | 保存来源，等跳转、调用、普通返回或 REP 的控制状态结束，蝶形释放地址生成单元、返回清理完成且内核可用 |
| 2 等待应答 | 递送暂存请求，保持来源直至内核开始应答 |
| 3 完成握手 | 保持请求至内核实际采样到请求和应答同时有效。若首次应答刚开始时请求被撤销，也从直通进入该状态，使用内核已采样的来源 |
| 4 服务中 | 控制器因电平撤销未置服务标志时，模拟器屏蔽同源重入，直到内核返回清理。此时已撤销的电平不重放，仍有效的电平重新仲裁 |

| 上述示例 | 原版 original | 保护 guarded |
|---|---|---|
| 暂存请求的拍号 | 无 | 37、48 |
| 压栈拍号 | 30、40、50 | 30、41、52 |
| 进入正确向量并配对返回 | 2 次 | 3 次 |
| R6 / SP | 525 / 0x0101 | 528 / 0x0100 |

JSON 同时保留 `original` 与 `guarded`，`selected` 指明判定退出码的结果。`activity.deferred` 列出暂存拍号。若外部电平提前撤销，内核仍可接受已缓存的请求，真实控制器的服务标志可能为 0。此时保留真实读数，以 `BUFFERED_SERVICE` 提示，并在 `activity.buffered_pushes` 记录对应压栈拍号。上例为第 52 拍。保护模式下有风险返回 1，仍在等待服务或返回时返回 2，其余返回 0。退出码只反映中断检查，程序结果需单独核对。

第二条命令的原版在第 28 拍出现 SHORT_ACK。保护模式在这一拍保持请求，压栈、进入向量并返回一次，R6 从原版的 529 恢复为 528。`activity.retained` 记录应答开始时保持已撤销请求的拍号。原始服务标志仍为 0，轨迹中的 guard=4 表示模拟器在独立跟踪这次服务。

仅适用于单一外部中断源，可重复指定同一引脚，不能和 `--irq-replay` 合用。状态 4 会屏蔽共享请求线，不能用于内部中断并发或多源抢占。核对硬件行为时请使用原版轨迹。原始控制器及取指状态机的行为没有改变。

## 中断打断跳转或硬件循环

本节及后面两节的 `irq_flow`、`irq_resources`、`irq_segmented` 时序取自历史调度实验。为复现相同的 PM 映像，相应命令显式使用 `--schedule`。去掉该参数即可按原始汇编运行，指令地址、结果和中断时刻可能不同。

运行[带跳转表和两层子调用的示例](../examples/irq_flow.asm)。两条命令分别注入一次下降沿，每次运行都保留原版和保护轨迹。

```powershell
python -B -X utf8 asip.py examples/irq_flow.asm --schedule --irq INT0@18x1 --irq-guard --limit 115
python -B -X utf8 asip.py examples/irq_flow.asm --schedule --irq INT0@21x1 --irq-guard --limit 115
```

| 引脚起点 | 诊断与采样拍 | 原版 R6 | 保护 R6 |
|---|---|---:|---:|
| 18 | BRANCH_OVERLAP，第 21 拍 | 655 | 384 |
| 21 | REP_OVERLAP，第 24 拍 | 368 | 384 |

两次原版均有向量取指、配对返回且 SP 恢复，单看握手无法发现计算偏差。预期值为 5 到 15 的和，加上五轮 16、17、18，最后加 19。中断服务程序对 R0、R1、R2 分别加 3、7、5，使用 DM1[255…257] 存放三个返回地址。

`--trace` 中的 FLOW 对应 JSON 轨迹的 `flow`。测试台在取指控制器处于 s0 时采样译码控制，跳转或调用标为 1，REP 标为 2，普通 RET 标为 3，控制器回到 s0 后恢复为 0。RETI 由译码清除信号区分，仍按单独的清理时序检查。BF 对应 `butterfly`，独立记录蝶形占用状态。短应答只报告 SHORT_ACK。重叠诊断表示存在风险，即使计算结果正常也会触发原版退出码 1。

暂存会增加服务延迟。长循环内的多个边沿可能合并，不能按每个引脚边沿都得到一次服务来推算时序。保护模式不保证多源抢占、任意循环或实时响应期限。

## 蝶形访存与长循环连续请求

运行[同一份程序](../examples/irq_resources.asm)，分别观察蝶形期间的单次中断和 32 轮 REP 中的三个边沿。

```powershell
python -B -X utf8 asip.py examples/irq_resources.asm --schedule --irq INT0@18x1 --irq-guard --limit 260
python -B -X utf8 asip.py examples/irq_resources.asm --schedule --irq INT0@30x1 --irq INT0@37x1 --irq INT0@50x1 --irq-guard --limit 260 --json holds.json
```

第一组原版有应答，未观察到配对压栈。保护模式在第 21 拍暂存，第 26 拍递送，R1…4 依次为 12、8、24、16。第二组保护模式在第 33 拍暂存，第 156 拍递送。三个下降沿只对应一次服务，保留 EDGE_COALESCED 提示。两次保护轨迹最终 R6 均为 2075，SP 均恢复为 0x00FF。

JSON 中 `activity.holds` 的 `start` 和 `offer` 为外部拍号，分别表示开始暂存及重新送出请求的时刻。`clocks` 统计等待期间观察到的内核拍数，`reasons` 列出开始暂存时的原因。若观察窗口在等待中结束，`offer` 为 null，等待时间仅统计到当前拍。保留原有 `activity.deferred` 起点列表。

## 逐边沿响应时限

本节说明原始输入和单引脚保护的判定方法。开启 `--irq-queue` 时使用上文的[多源边沿排队](#多源边沿排队)记录。

以下两个示例的蝶形和累加工作量相同。仅改变 REP 的分段和轮数，使用相同的四个 INT0 下降沿。这里选用 34 拍演示自动验收，实际时限应由应用确定。

```powershell
python -B -X utf8 asip.py examples/irq_resources.asm --schedule --irq INT0@30x1 --irq INT0@70x1 --irq INT0@110x1 --irq INT0@150x1 --irq-guard --irq-deadline 34 --limit 260 --json long.json
python -B -X utf8 asip.py examples/irq_segmented.asm --schedule --irq INT0@30x1 --irq INT0@70x1 --irq INT0@110x1 --irq INT0@150x1 --irq-guard --irq-deadline 34 --limit 260 --json split.json
```

| 保护仿真 | 向量取指拍号 | 自首个对应边沿起算的延迟 | 合并边沿拍号 | R0 / R6 / SP | 退出码 |
|---|---|---|---|---|---:|
| [一段 32 轮](../examples/irq_resources.asm) | 159 | 129 | 70、110、150 | 1 / 2075 / 255 | 1 |
| [四段各 8 轮](../examples/irq_segmented.asm) | 63、76、118、162 | 33、6、8、12 | 无 | 4 / 2075 / 255 | 0 |

分段版多用 15 个程序字，执行时多发出 3 条 REP。汇编器不会自动拆分循环。两次原版仿真都在 6 拍内取到每个向量，但发生 REP_OVERLAP，最终 R6 分别为 1471 和 2029。要分别核对响应时间、控制流风险和程序输出。

`activity.edge_timing` 按一次配对服务记录一行。每行包含引脚 `pin`、首个有效边沿 `start`、合并的后续边沿拍号 `merged`、首次应答 `ack`、压栈且正确取向量的拍号 `vector_clk`、延迟 `latency` 和本次最后的标志清除信号拍号 `flag_clear`。延迟等于 `vector_clk - start`，包含停钟唤醒、同步、仲裁和暂存期间的外部时钟。相邻或重叠的有效段只有一个物理起点。

在此顶层，引脚有效后两拍参与标志更新。[测试台](../tests/dsp_top_tb.v)在外部时钟沿前采集清除信号，轨迹中 FLAGS 和 FLAG_CLR 的 bit 5…0 分别对应 INT0…5。[中断控制器](../rtl_code/rtl/digital/asip/periph/interrupt.v)在置位和清除同时发生时优先置位。INT0、INT1 的两次自动清除中，新边沿赶上第一次仍可能在下一拍被清掉。赶上最后一次则可再次服务。INT2…5 的示例在服务程序中写一次 INT_FLAG 清除，若同拍出现新边沿，标志可能连续为 1，仍可再次服务。

只对单引脚、已使能且保持边沿模式、向量取指与返回配对、清除时序可识别的完整轨迹给出时间。INT2…5 要求每次服务期间对该标志有一次写零。条件不满足时 `edge_timing` 为 null。指定 `--irq-deadline N` 后，JSON 增加 `deadline.clocks` 和 `deadline.passed`。逐边沿独立取指且延迟均不超过 N 拍时为 true，任一超时或合并为 false，不能判定为 null。选中轨迹有中断风险或明确未通过时退出 1，不能判定时退出 2，通过时退出 0。省略时限仍提供时间记录，保持原有退出规则。

## 验证

运行 `python -B -X utf8 -m sim.verify_irq_latency --cross --report docs/irq-latency.csv`。在[180 组保护仿真](irq-latency.csv)中分别单独激励六路引脚，每个程序均执行 32 轮四条累加指令，预期 R6 为 1970。[验证脚本](../sim/verify_irq_latency.py)按指令数、分段和引脚时刻独立推算递送、应答、清除与合并边界，另用无中断轨迹核对压栈 PC。表中 max_latency 仅统计实际取到向量的各组首个边沿，需结合 merged 和 services 阅读。last_write 是首次写出完成标志 R7=77 的拍号。

运行 `python -B -X utf8 -m sim.verify_irq_resources --cross --report docs/irq-resources.csv` 生成[逐组对照](irq-resources.csv)。original 中 MAIN 表示主程序逐次写回或完成标志异常，STACK 表示栈操作或最终 SP 异常，DATA 表示蝶形写地址、数据或读回异常，IRQ 表示服务状态、请求或清除次数异常。raw_services 与 guarded_services 是两次实际的服务计数，merged 是保护模式下引脚边沿数与服务次数之差，first_wait 仅记录第一次等待拍数。验证脚本独立检查已挂起时的边沿合并、服务期间到达的下一次请求和返回后再次触发的请求。

运行 `python -B -X utf8 -m sim.verify_irq_flow --cross --report docs/irq-flow.csv`。在[176 组对照](irq-flow.csv)中，64 组未重叠，启用保护前后整段轨迹相同。重叠的 112 组中，100 组原版写回或结束标志偏离预期，12 组原版结果正常。保护模式全部通过。表中 original 判断每次 R6 写回和结束标志，finished 表示原版是否写出 R7=77，deferred 是延后拍数，resume 是保护模式返回地址，地址和值均为十进制。

运行 `python -B -X utf8 -m sim.verify_irq_protocol --cross --report docs/irq-protocol.csv` 复核[独立程序测试](irq-protocol.csv)。可用 `--seed` 切换随机种子。测试生成 48 个程序，改变主程序地址、栈位置、中断优先级、服务程序长度和指令序列。先用一次正常中断确认保护模式与原版逐帧一致，再用实测返回时刻安排后续激励。期望服务次数由输入场景独立设定，逐条检查 R2、R3 写回，核对 R4、R5 服务结果、向量、栈及配对返回。运行时保护逻辑不访问测试生成器。

新增 72 组场景中，36 组为连续 3 至 6 个边沿，另 36 组分别覆盖首次应答时撤销、服务中再次短暂有效、服务中再次有效且持续到返回之后。脚本还复核之前的 20 组首次短应答，原版全部保留 SHORT_ACK，保护模式全部通过。这 20 组不计入新场景表。两种模式均在 Icarus 和 Verilator 间逐帧核对。

运行 `python -B -X utf8 -m sim.verify_irq_guard --cross --report docs/irq-guard.csv` 生成[同输入对照表](irq-guard.csv)。每次运行采样第 0 至 150 拍，两种模式共 141,336 帧，Icarus 和 Verilator 逐字段一致。原版风险按原有第 0 至 100 拍窗口复核。保护模式按输入和服务程序推算应答次数、拍号和返回地址，独立检查每次应答、向量取指、栈写读、RETI、服务计数和主程序 1 至 32 的全部写回增量。长电平允许再次进入服务，实际次数随延后应答时电平是否仍有效而变。

保护模式下，40 组 VECTOR_MISS 和 8 组连续中断 SHORT_ACK 均通过上述检查。原本正常的 420 组中，306 组未触发暂存，全部采样字段保持一致，另外 114 组改变了递送时刻，服务次数和主程序结果保持一致。16 组有 `BUFFERED_SERVICE`，其中 12 组原来有风险，4 组原来正常。表中 `raw_` 开头的列和 `risk` 是原始记录，`deferred`、`buffered` 分别对应保护模式的暂存拍号和服务标志为 0 的压栈拍号。

运行 `python -B -X utf8 -m sim.verify_irq_bursts --cross --report docs/irq-bursts.csv` 复验[连续中断明细](irq-bursts.csv)。用例名中的 w 是低电平持续拍数，n 是注入次数，g 是两次起始拍的间隔。时间均以外部时钟计算。services 来自服务程序内的计数寄存器，returns 来自本组程序的 DM1 读次数。脚本另外检查压栈、退栈地址和数据、清除时刻、主程序逐次加数、最终 SP 及服务状态。已知偏差按观测结果做回归，出现新偏差或已知现象发生改变时会报错。

| 激励 | 组数 | VECTOR_MISS | SHORT_ACK |
|---|---:|---:|---:|
| INT0 和 INT1 低电平持续 7 至 26 拍及 40 拍 | 84 | 20 | 8 |
| INT0 至 INT5 连续两次或三次单拍激励，起点相隔 1 至 16 拍 | 384 | 20 | 0 |

本轮 40 组 VECTOR_MISS 都在第三次压栈时出现，观察结束时 SP 比初始值高 1，R6 在运行组为 512，休眠组为 525。8 组 SHORT_ACK 中有 4 组 R6 仍为 528。190 组边沿合并提示和 60 组电平重复提示按实测事件计数，提示与风险可同时出现。这些结果只适用于所测程序、时钟相位和输入范围，不能用于推算芯片故障率或通用安全间隔。

运行 `python -B -X utf8 -m sim.verify_irq_diagnostics --cross --report docs/irq-diagnostics.csv`。省略 `--cross` 仅跑 Icarus。[结果表](irq-diagnostics.csv)用原输入的实际写回序列、服务计数、DM1 栈读写和结束状态独立核对[模拟器诊断](../sim/interrupts.py)。effect 列为程序检查结果，risk 为信号判定。replay 开头的列只记录调整了引脚时序的对照。

## 当前可用的固件规避办法

若外设以单次下降沿表示一次事件，可在使能对应中断前按需设置 INT_PRIORITY 的触发位。

| 引脚 | 单独配置 | 测试前寄存器 | 测试后寄存器 |
|---|---|---|---|
| INT0 | `setb int_priority,0` | 0x0100 | 0x0101 |
| INT1 | `setb int_priority,2` | 0x0100 | 0x0104 |

[固件对照测试](../tests/test_interrupts.py)在原版 Icarus 顶层分别执行这两条指令，保留了既有的 bit 8。运行时低 1 拍、休眠时低 3 拍，四组都从 R6=529 恢复为 528，且逐次写回增量为 1 至 32。这里验证的是单独置位。不要以整寄存器常数覆盖其他源的设置。

如果外设必须维持电平直至服务，切换到下降沿会改变语义。应与外设确认保持及撤销条件。上述办法也无法解决两个中断在应答或返回期间相遇的问题。运行和休眠的固定拍数仅是复现条件，不能当作芯片脉宽指标。

## 三处失配

1. **短请求只进入了中断流程的第一拍。** [中断控制器](../rtl_code/rtl/digital/asip/periph/interrupt.v#L766)在外部时钟每拍重新选择请求和来源。[译码器](../rtl_code/rtl/digital/asip/core/id_decode_logic.v#L287)首拍用中断控制替代当前指令并产生应答。[PC 状态机](../rtl_code/rtl/digital/asip/core/pc_fsm.v#L171)在请求上升沿保持 s0，取指地址停留，下一拍才会进入跳转冲刷。压栈还要求当前和上次内核采样均有请求。若中间撤销，当前加法被跳过，后一个加法被重复取到。运行用例少加 16、多加 17，休眠用例少加 3、多加 4。仅放宽压栈条件无法修复取指和向量错误。
2. **应答期间来源会改变。** `priority_t26` 中，低优先级 INT0 已开始应答，稍后到达的高优先级 INT1 与它共用正在更新的来源和优先级寄存器。原版 R0、R1 分别计数 2、0，R6 仍为 528，单看主程序结果会漏检。
3. **退栈后恢复尚未完成就接受了抢占。** `priority_t38` 和 `priority_t39` 在第 42 拍读出了正确的 0x0088，后续又把旧服务程序的 RETI 地址 0x000B 压栈，返回时重复退栈，从 DM1[0x00FE] 读到 0。观察窗末 R6=3。`priority_t40` 把 0x0087 当作返回地址，多加 2，得到 530。这三组使用下降沿触发。
