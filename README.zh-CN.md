<a id="top"></a>

<div align="center">

<img src="assets/readme/banner-zh.png" width="100%" alt="R2GSkills · 面向电路数据集构建的智能体框架">

<p>
<a href="https://arxiv.org/abs/2612.32188"><img src="assets/readme/paper.svg" height="22" alt="arXiv 2612.32188"></a>
<a href="docs/guide.zh-CN.md"><img src="assets/readme/python.svg" height="22" alt="Python 3.10+"></a>
<a href="LICENSE"><img src="assets/readme/license.svg" height="22" alt="MIT"></a>
<a href="#quick-start"><img src="assets/readme/os.svg" height="22" alt="Linux x86_64"></a>
<a href="https://github.com/The-OpenROAD-Project/OpenROAD"><img src="assets/readme/flow.svg" height="22" alt="OpenROAD"></a>
<a href="agent/r2g_agent/mcp_server.py"><img src="assets/readme/mcp.svg" height="22" alt="MCP stdio"></a>
</p>

<b><a href="#architecture">框架总览</a> &nbsp;·&nbsp; <a href="#quick-start">快速开始</a> &nbsp;·&nbsp; <a href="#demo">修复实例</a> &nbsp;·&nbsp; <a href="#data">数据集</a> &nbsp;·&nbsp; <a href="#results">实验结果</a> &nbsp;·&nbsp; <a href="#docs">文档</a> &nbsp;·&nbsp; <a href="#citation">引用</a> &nbsp;·&nbsp; <a href="README.md">English</a></b>

</div>

**R2GSkills 是一套从 RTL 构建电路数据集的智能体框架。** 你可以提交自己的 Verilog 工程，也可以让智能体搜索开源设计。框架负责调度物理设计工具，在不同电路遇到同类问题时复用已经验证的修复方案。

## ✨ 项目亮点

<img src="assets/readme/stack.svg" width="20" height="20" alt="" align="absmiddle"> **从源代码到数据集。** 同一套框架负责筛选 RTL、运行综合与布局布线、检查最终版图，再按需生成训练数据。

<img src="assets/readme/reuse.svg" width="20" height="20" alt="" align="absmiddle"> **跨设计复用修复经验。** 在 [1,198 个失败案例](#results)中，框架仅用已有配方就修复了 **931 个**。

<img src="assets/readme/verified.svg" width="20" height="20" alt="" align="absmiddle"> **版图和数据分别检查。** DRC 和 LVS 检查同一份最终版图。数据校验器从原始文件重建参考值，核对特征和标签。

<img src="assets/readme/graph.svg" width="20" height="20" alt="" align="absmiddle"> **数据集可持续扩展。** 我们用 **1,795 个 RTL 设计**在 4 个工艺平台上生成了 [**6,010 个物理实现**](https://arxiv.org/abs/2612.32188)。新设计可以沿用同一套实现、修复和校验流程。

<a id="architecture"></a>

## 01. 框架总览

![网页、命令行和 MCP 共用调度程序。签核失败时匹配修复配方并重跑，签核通过后生成并校验数据。](assets/readme/harness-zh.png)

配置模型后，你可以直接向智能体描述任务。

> 把 `./designs` 里的电路都跑一遍。用 Nangate45，时钟周期设为 2 ns。通过签核的设计生成图数据集，失败的按原因分组，列出对应的报告。

智能体把要求转成工具调用，框架为每个设计调度任务并记录结果。不同的电路常常违反同一条工艺规则。如果每次都从头读日志、查原因、试参数，工程师就要反复做同样的工作。

**修复知识库（RKB）** 将经验保存为可执行的修复配方。每条配方都写明适用条件、要改的配置、从哪一步重跑，以及需要复查的项目。遇到相似报错时，框架先核对工艺和报告特征，再试用匹配的配方。新生成的版图仍要通过原来的检查。

<a id="skills"></a>

## 02. 四个 Skills 如何协作

[任务调度器](agent/r2g_agent/pipeline.py)根据工程需要调用下列能力。已有工具环境和本地 RTL 时，可以直接从物理实现开始。

<table>
<tr>
<td valign="top" width="50%">
<img src="assets/readme/chip.svg" width="32" alt=""><br>
<b>准备环境</b> &nbsp; <a href="r2g-skills/eda-install/SKILL.md"><code>eda-install</code></a><br>
检测服务器，安装并核对综合、布局布线和签核所需的工具与工艺文件。
</td>
<td valign="top" width="50%">
<img src="assets/readme/find.svg" width="32" alt=""><br>
<b>获取 RTL</b> &nbsp; <a href="r2g-skills/rtl-acquire/SKILL.md"><code>rtl-acquire</code></a><br>
搜索开源工程，补齐源文件依赖，用综合结果筛选符合目标规模的设计。
</td>
</tr>
<tr>
<td valign="top" width="50%">
<img src="assets/readme/route.svg" width="32" alt=""><br>
<b>物理实现与修复</b> &nbsp; <a href="r2g-skills/signoff-loop/SKILL.md"><code>signoff-loop</code></a><br>
从综合运行到布线。遇到违例时，按工艺和症状匹配配方，修改工程并复检新版图。
</td>
<td valign="top" width="50%">
<img src="assets/readme/db.svg" width="32" alt=""><br>
<b>构建数据集</b> &nbsp; <a href="r2g-skills/def-graph/SKILL.md"><code>def-graph</code></a><br>
将设计快照转换为电路图或网格图像，核对特征与标签，打包数据和校验报告。
</td>
</tr>
</table>

<details>
<summary><b>智能体能做哪些决定？什么才算通过？</b></summary>

智能体可以[调用工具](agent/r2g_agent/tools.py)检查环境、提交任务、查询状态、分析失败原因。调度器负责执行、重跑和记录结果。直接提交工程时，内置配方可以在没有模型密钥的情况下运行。

设计规则检查（DRC）核对金属间距、通孔等是否满足工艺要求。版图与原理图一致性检查（LVS）核对版图中实际的电路连接。两项报告必须对应同一份最终版图。缺失、超时或跳过的检查都不能作为通过依据。时序是否达标单独报告。

[智能体架构](docs/agent/AGENT_DESIGN.md) · [签核判定规则](r2g-skills/signoff-loop/references/signoff-contract.md) · [修复策略实现](r2g-skills/signoff-loop/scripts/reports/diagnose_signoff_fix.py)

</details>

<a id="demo"></a>

## 03. 修复实例

### 一个设计，两轮修复

在 ASAP7 上，图像模糊模块 `blur` 的第一次检查报告了 **22 处违例**。第一轮修复消除了全部 17 处上层金属间距违例，通孔间距违例却从 5 处增至 6 处。第二轮修复因此转向了通孔。

| 初始布线 · 22 处违例 | 第一轮修复 · 6 处违例 | 第二轮修复 · 0 处违例 |
|:---:|:---:|:---:|
| ![初始布线 (22)](assets/readme/r0-markers.png) | ![第一轮修复 (6)](assets/readme/r1-markers.png) | ![第二轮修复 (0)](assets/readme/r2-metal.png) |
| 金属 17 处 · 通孔 5 处 | 金属 0 处 · 通孔 6 处 | 金属 0 处 · 通孔 0 处 |

第一轮，框架把布线器采用的上层金属间距增加了 1 nm。第二轮，它把通孔周围的避让范围扩大了 10 nm。两轮修复调整的都是布线器的输入，三次检查使用同一份规则文件。

最终版图通过了全部 **334 项 DRC 规则**和 LVS。系统生成五种电路图视图及一张网表图，**297 项数据校验全部通过**。该设计的建立时序仍未达标。

[逐轮报告](docs/examples/blur.json) · [违例坐标](docs/examples/markers.csv) · [297 项校验记录](docs/examples/verify-checks.csv)

<details>
<summary><b>查看真实任务录屏和检查细节</b></summary>

![blur 在网页中从综合、修复到生成数据包的任务录屏](assets/readme/replay-zh.gif)

橙红圈标出上层金属间距违例，金色圈标出通孔间距违例，位置接近的标记会重叠。前两轮各执行了 333 项规则，发现明确违例后跳过一项慢检查。最终一轮执行了全部 334 项规则。

本次任务使用 [`blur.v`](https://github.com/bushbecky/image-processing/blob/792b012778b278b82225b372f1bff5a320316334/Blurring/Blurring.srcs/sources_1/new/blur.v) 和两条内置配方。ASAP7 签核需要自备 Calibre 许可证和官方规则文件。下方的开源自检使用 Nangate45。

</details>

### 同一种故障，三个不同设计

在 Nangate45 上，两个独立设计遇到相似的 LVS 不匹配。两次修复都把综合参数 `ABC_AREA` 设为 `0`，并通过 DRC 和 LVS。框架将共同的改动和适用条件整理为一条配方。

| 设计名称 | 这次运行的作用 | LVS 不匹配数 |
|---|---|---:|
| [`sync_fifo`](https://github.com/Anbu-terminator/Sync-FIFO-Verilog/blob/2cb613006aa2fabf25c6af0239a2b8801337cb08/rtl/sync_fifo.v#L16) | 首个设计验证了这项修改 | 31 → 0 |
| [`uart_full_duplex_32bit`](https://github.com/124107157-KV/UART/blob/db2efaf84236e83508c1a0af2d03f33c900be1e3/Sources/uart_full_duplex_32bit.v#L23) | 独立设计再次验证 | 33 → 0 |
| [`cxl_ucie_bridge`](https://github.com/markrthomas/ucie-cxl-bridge/blob/ecb4264aaff304f1defa4e4d3380bbebc4197f87/src/cxl_ucie_bridge.v#L12) | 匹配已有配方，从综合阶段重跑 | **6 → 0** |

第三个设计没有参与这条配方的入库验证。它的天线违例由另一条配方处理。[查看配方匹配条件和复用记录](docs/examples/reuse.json)

<a id="data"></a>

## 04. 从电路设计到训练样本

以**布线拥塞预测**为例。我们希望在元件摆好、还没开始布线时，就知道芯片上哪些地方可能没有足够的空间走线。

[![论文图 1 下半部分。从 RTL 到版图，签核失败时修复并复检，通过后生成版图图像或电路图。点击查看大图。](assets/readme/figure1-workflow.png)](assets/readme/figure1-workflow.png)

对照[论文图 1](https://arxiv.org/pdf/2612.32188) 下半部分的第 4 步和第 6 步。**布局**确定了逻辑门 G3 和 G4 的位置，虚线表示它们需要相连。**布线**决定导线具体怎么走，图中用蓝色实线标出了这条路径。

当许多导线都要穿过同一区域时，可用的布线轨道就可能不够。为了让模型学会预测这种情况，R2GSkills 把版图划成小格，将每一格在两个阶段的信息配成一对。

- **输入来自布局。** 记录这一格中单元和引脚的密度等信息。
- **标签来自布线。** 分别计算水平和垂直方向的布线利用率。例如，某一格有 10 条水平轨道，用了 9 条，水平利用率就是 90%。

版图通过签核后，框架生成并校验这些训练样本。训练好的模型只需看到新设计的布局信息，就能估计每一格的布线利用率。

图右下角展示了两种数据表示。上面的例子用版图图像保留空间分布。研究元件之间的连接关系时，可以选择电路图。

| 数据表示 | 保留的信息 | 预测任务举例 |
|---|---|---|
| 版图图像（`image`） | 每个小格对应一个像素，记录单元和引脚的分布 | 哪些区域容易拥塞？ |
| 电路图（`graph`） | 用节点和边表示单元、引脚和线网之间的连接 | 一条线网布好后会有多长？ |

<details>
<summary><b>查看四个设计阶段、输出文件和工艺支持</b></summary>

**设计阶段。** 图中第 3 至 6 步依次是布图规划、布局、时钟树综合和布线。框架保留[四个阶段的设计快照](r2g-skills/def-graph/references/four-stage-dataset.md)。做布线前的预测时，只使用预测时点已经有的信息作为输入。

**输出方式。** 每次运行选择一种输出。选 [`image`](r2g-skills/def-graph/SKILL.md) 导出包含多通道图像和标签的 `.npz` 文件，选 [`graph`](r2g-skills/def-graph/references/graph-dataset.md) 导出五种电路图视图（B–F）和网表图，格式为 PyTorch Geometric。[图数据校验器](tools/verify_graph_dataset.py)会对照原始设计文件，检查连线和标签是否对应正确的电路元件。只需要最终版图和检查报告时，选 `signoff`，跳过数据集构建。

**工艺支持。** 标准安装支持 Nangate45、SKY130HD 和 GF180。ASAP7 需另行配置 [Calibre](r2g-skills/signoff-loop/references/calibre-signoff.md)。[查看各平台的工具与检查范围](docs/guide.zh-CN.md#platforms)

</details>

<a id="quick-start"></a>

## 05. 快速开始

在 Linux x86-64 上运行内置的 8 位计数器 `counter8`。这条命令只安装 Nangate45，并启动从 RTL 到数据集的自检，无需模型 API 密钥。

<details>
<summary><b>系统要求和磁盘空间</b></summary>

使用 glibc 2.35 或更新版本，准备 Git、curl、CA 证书和带 `venv` 的 Python 3.10+。安装时需要访问 GitHub、Conda 和 PyPI。完整安装三个开源平台并自检建议预留约 80 GB 空间。[安装选项](docs/guide.zh-CN.md#install)

</details>

```bash
git clone https://github.com/ShenShan123/r2g-skills.git
cd r2g-skills
bash install.sh --platforms nangate45 --no-config --selftest
export PATH="$HOME/.local/bin:$PATH"
r2g status
```

查看自检任务的结果。`passed` 和 `total` 均为 `1` 表示示例设计通过。`package` 给出数据包路径，默认位于 `~/.r2g/datasets/`。解压后可从 `index.json` 查看设计结果。

<details>
<summary><b>用自己的 RTL、批量工程或 MCP 客户端运行</b></summary>

将示例路径换成本机的设计目录。以下命令分别提交一个工程和一批工程。

```bash
r2g run ./my_rtl --platform nangate45 --output graph
r2g run --batch ./designs --platform nangate45 --output image
```

- **网页**　运行 `r2g ui`，在本机打开 `http://127.0.0.1:8770`。远程服务器请先[转发端口](docs/guide.zh-CN.md#usage)。
- **智能体**　配置模型后运行 `r2g chat`。外部客户端可将 `r2g mcp` 配置为标准输入输出服务。
- **独立 Skills**　运行 `bash r2g-skills/install.sh --codex --user` 将四个 Skills 安装到 Codex。EDA 工具仍需单独准备。

[命令行](agent/r2g_agent/cli.py) · [MCP 服务](agent/r2g_agent/mcp_server.py) · [完整使用指南](docs/guide.zh-CN.md)

</details>

<a id="results"></a>

## 06. 论文实验

### RTL 获取

[论文表 2](https://arxiv.org/pdf/2612.32188#page=5) 分别用 GPT 和 DeepSeek 测试了开源 RTL 获取能力。GPT 组对比 Codex 与 R2GSkills，DeepSeek 组对比 DeepSeek Harness 与 R2GSkills。在相同预算和规模要求下，四次任务都获得了 **200 个通过独立校验的 RTL 设计**。

在设计数量相同的情况下，使用 R2GSkills 的两组都比各自的对照组**多覆盖了 46 个代码仓库**。GPT 和 DeepSeek 的每轮 API 费用分别降低了 **99.6%** 和 **97.5%**。

![GPT 的来源仓库由 90 个增至 136 个，API 费用由 10.896 美元降至 0.041 美元。DeepSeek 的来源仓库由 86 个增至 132 个，费用由 1.312 美元降至 0.033 美元。](assets/readme/acquisition-zh.png)

R2GSkills 让大模型决定去哪里搜索，由程序负责下载源码、补齐依赖和运行综合。这些重复工作不再需要大模型逐步参与，因而节省了 API 费用。获取设计的总耗时有所增加，GPT 组从 2.62 小时增至 4.76 小时，DeepSeek 组从 4.98 小时增至 6.79 小时。

<details>
<summary><b>查看筛选条件和每轮资源用量</b></summary>

按 SKY130HD 综合后的单元数分为三档。每组需要 70 个小型设计（100–999 个单元）、90 个中型设计（1,000–9,999 个单元）和 40 个大型设计（10,000–99,999 个单元）。每个仓库最多提供 4 个设计。提交后，独立评估程序重新获取源码，检查许可证、依赖、综合结果、规模和有效输入输出，并排查完全相同的网表。

| 模型 | 智能体框架 | 来源仓库数 ↑ | Token 用量（百万）↓ | API 费用（美元）↓ | 耗时（小时）↓ |
|---|---|---:|---:|---:|---:|
| GPT | Codex | 90 | 85.5847 | 10.896 | 2.62 |
| GPT | R2GSkills | **136** | **0.0121** | **0.041** | 4.76 |
| DeepSeek | DeepSeek Harness | 86 | 92.7683 | 1.312 | 4.98 |
| DeepSeek | R2GSkills | **132** | **0.0473** | **0.033** | 6.79 |

每行对应一次获取任务。API 费用按记录的各类 token 用量和固定费率估算。耗时不含独立评估，6.79 小时也不含重新整理提交格式的时间。

</details>

**相关代码**　[获取流程](r2g-skills/rtl-acquire/scripts/run_expansion_round.py) · [筛选候选设计](r2g-skills/rtl-acquire/scripts/acquire/discover_download_candidates.py) · [综合与转换](r2g-skills/rtl-acquire/scripts/execute/expand_candidates.py) · [网表去重](r2g-skills/rtl-acquire/scripts/validate/check_mapped_netlist_duplicates.py)

### 物理设计修复

对 **1,198 个物理设计失败案例**，我们固定模型和 EDA 工具，对比两种修复方式。一种直接交给大模型，另一种先尝试修复知识库（RKB）里的配方，仍未解决时再调用大模型。已有配方直接修复了 **931 个案例**，剩下的 267 个案例由大模型接手。图中 API 费用按全部评估案例取平均。

![1,198 个案例中，DeepSeek 修复率从 47.8% 提升至 82.0%，每例费用从 0.178 美元降至 0.045 美元。GPT 修复率从 77.9% 提升至 88.7%，每例费用从 0.229 美元降至 0.088 美元。](assets/readme/results-zh.png)

<details>
<summary><b>查看逐项数据（每例 API 费用以美元计）</b></summary>

| 模型 | 仅大模型修复率 ↑ | 加入 RKB 后修复率 ↑ | 仅大模型费用 ↓ | 加入 RKB 后费用 ↓ |
|---|---:|---:|---:|---:|
| DeepSeek | 47.8% | **82.0%** | $0.178 | **$0.045** |
| GPT | 77.9% | **88.7%** | $0.229 | **$0.088** |

</details>

**相关代码**　[修复知识库](agent/r2g_agent/knowledge.py) · [诊断与配方选择](r2g-skills/signoff-loop/scripts/reports/diagnose_signoff_fix.py) · [执行修复与复检](r2g-skills/signoff-loop/scripts/flow/fix_signoff.sh)

### 数据集校验

版图通过检查后，还要确认导出的数据和原始电路一一对应。例如，即使拥塞值算对了，把它标在错误的单元上也会误导模型。

在四个工艺平台上各选 30 个设计，每个设计进行 8 项图像检查和 900 项电路图检查。R2GSkills 生成的图像和电路图在 **120 个设计上均通过全部检查**。[查看论文与完整附录](https://arxiv.org/pdf/2612.32188)

**相关代码**　[生成版图图像](r2g-skills/def-graph/scripts/flow/run_images.sh) · [校验图像](r2g-skills/def-graph/scripts/extract/images/verify_images.py) · [生成电路图](r2g-skills/def-graph/scripts/flow/run_graphs.sh) · [校验电路图](tools/verify_graph_dataset.py)

<a id="docs"></a>

## 07. 文档与代码

| 我想了解 | 入口 |
|---|---|
| 安装、远程访问与配置模型 | [使用指南](docs/guide.zh-CN.md) · [安装程序](install.sh) |
| 智能体如何调度多个工程 | [架构设计](docs/agent/AGENT_DESIGN.md) · [调度器](agent/r2g_agent/pipeline.py) |
| 如何获取和筛选 RTL | [获取说明](r2g-skills/rtl-acquire/SKILL.md) · [任务入口](r2g-skills/rtl-acquire/scripts/run_expansion_round.py) · [网表去重](r2g-skills/rtl-acquire/scripts/validate/check_mapped_netlist_duplicates.py) |
| 报错后如何选择修复方案 | [常见故障](r2g-skills/signoff-loop/references/failure-patterns.md) · [知识库](r2g-skills/signoff-loop/knowledge/README.md) |
| 如何核对生成的数据 | [图数据格式](r2g-skills/def-graph/references/graph-dataset.md) · [独立校验器](tools/verify_graph_dataset.py) |

<details>
<summary><b>仓库结构</b></summary>

```text
r2g-skills/
├── install.sh       安装工具链和智能体
├── agent/           任务调度、命令行、网页服务和 MCP
├── webui/           网页前端
├── r2g-skills/      四个可独立使用的 Skills
├── tools/           批量运行和数据校验
└── docs/            使用指南、架构说明和案例记录
```

</details>

<a id="citation"></a>

## 📝 引用

如果你在研究中使用了 R2GSkills，欢迎引用[我们的论文](https://arxiv.org/abs/2612.32188)。

```bibtex
@misc{shen2026r2gskills,
  title         = {{R2GSkills}: Circuit Dataset Construction Harness with Repair Knowledge},
  author        = {Shan Shen and Ao Yang and Zewei Zhou and Yue Yuan and Yule Sheng and
                   Ruichao He and Danyang Zhang and Daying Sun},
  year          = {2026},
  eprint        = {2612.32188},
  archivePrefix = {arXiv},
  primaryClass  = {cs.AI},
  url           = {https://arxiv.org/abs/2612.32188}
}
```

[MIT 许可证](LICENSE) · [更新记录](CHANGELOG.md) · [返回顶部 ↑](#top)
