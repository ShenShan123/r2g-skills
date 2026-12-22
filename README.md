<a id="top"></a>

<div align="center">

<img src="assets/readme/banner-en.png" width="100%" alt="R2GSkills · An agent harness for circuit datasets">

<p>
<a href="https://arxiv.org/abs/2612.32188"><img src="assets/readme/paper.svg" height="22" alt="arXiv 2612.32188"></a>
<a href="docs/guide.md"><img src="assets/readme/python.svg" height="22" alt="Python 3.10+"></a>
<a href="LICENSE"><img src="assets/readme/license.svg" height="22" alt="MIT"></a>
<a href="#quick-start"><img src="assets/readme/os.svg" height="22" alt="Linux x86_64"></a>
<a href="https://github.com/The-OpenROAD-Project/OpenROAD"><img src="assets/readme/flow.svg" height="22" alt="OpenROAD"></a>
<a href="agent/r2g_agent/mcp_server.py"><img src="assets/readme/mcp.svg" height="22" alt="MCP stdio"></a>
</p>

<b><a href="#architecture">Harness</a> &nbsp;·&nbsp; <a href="#quick-start">Quick&nbsp;start</a> &nbsp;·&nbsp; <a href="#demo">Demo</a> &nbsp;·&nbsp; <a href="#data">Datasets</a> &nbsp;·&nbsp; <a href="#results">Results</a> &nbsp;·&nbsp; <a href="#docs">Docs</a> &nbsp;·&nbsp; <a href="#citation">Citation</a> &nbsp;·&nbsp; <a href="README.zh-CN.md">中文</a></b>

</div>

**R2GSkills is an agent harness for building circuit datasets from RTL.** Submit your own Verilog or ask the agent to find open-source designs. The harness runs the physical design flow and reuses proven fixes across circuits.

## ✨ Highlights

<img src="assets/readme/stack.svg" width="20" height="20" alt="" align="absmiddle"> **RTL to data.** Go from source selection through synthesis and place-and-route to verified graphs or images.

<img src="assets/readme/reuse.svg" width="20" height="20" alt="" align="absmiddle"> **Reusable repairs.** Stored recipes resolved **931 of [1,198 failures](#results)** before the language model took over.

<img src="assets/readme/verified.svg" width="20" height="20" alt="" align="absmiddle"> **Independent checks.** Verify the final layout with DRC and LVS, then check the data against raw EDA files.

<img src="assets/readme/graph.svg" width="20" height="20" alt="" align="absmiddle"> **A dataset that grows.** We generated [**6,010 physical implementations**](https://arxiv.org/abs/2612.32188) from **1,795 RTL designs** across four platforms. The same implementation, repair and verification workflow lets us keep adding new designs.

<a id="architecture"></a>

## 01. Framework overview

![The harness schedules designs from the web, CLI or MCP, retries failed signoff with matching recipes and checks the exported data.](assets/readme/harness-en.png)

With a model configured, you can describe a batch job in plain language.

> Run the designs in `./designs` on Nangate45 with a 2 ns clock. Build graph datasets for designs that pass signoff. Group the failures by cause and link the reports.

The agent translates the request into tool calls. The harness schedules each design and keeps its reports. When hundreds of circuits violate the same rule, diagnosing each from scratch would repeat much of the work.

The **Repair Knowledge Base (RKB)** records when a fix applies, what it changes, where to restart the flow and which checks to repeat. The harness matches the platform and failure signature to a recipe. The new layout must still pass the original checks.

<a id="skills"></a>

## 02. How the four skills work together

The [scheduler](agent/r2g_agent/pipeline.py) calls the capabilities each job needs. If the tools are already installed and you have local RTL, start directly with physical design.

<table>
<tr>
<td valign="top" width="50%">
<img src="assets/readme/chip.svg" width="32" alt=""><br>
<b>Environment setup</b> &nbsp; <a href="r2g-skills/eda-install/SKILL.md"><code>eda-install</code></a><br>
Check the host and prepare the tools and process files for synthesis, place-and-route and signoff.
</td>
<td valign="top" width="50%">
<img src="assets/readme/find.svg" width="32" alt=""><br>
<b>RTL acquisition</b> &nbsp; <a href="r2g-skills/rtl-acquire/SKILL.md"><code>rtl-acquire</code></a><br>
Find open-source projects, resolve dependencies and use synthesis to filter designs by size.
</td>
</tr>
<tr>
<td valign="top" width="50%">
<img src="assets/readme/route.svg" width="32" alt=""><br>
<b>Physical design and repair</b> &nbsp; <a href="r2g-skills/signoff-loop/SKILL.md"><code>signoff-loop</code></a><br>
Run synthesis through routing. Match violations to recipes, apply fixes and check the new layout.
</td>
<td valign="top" width="50%">
<img src="assets/readme/db.svg" width="32" alt=""><br>
<b>Dataset construction</b> &nbsp; <a href="r2g-skills/def-graph/SKILL.md"><code>def-graph</code></a><br>
Convert design snapshots into graphs or grid images. Check features and labels, then package the data and reports.
</td>
</tr>
</table>

<details>
<summary><b>What can the agent decide? What counts as a pass?</b></summary>

The agent [calls tools](agent/r2g_agent/tools.py) to inspect the environment, submit jobs, check progress and diagnose failures. The scheduler runs the flow, applies retries and records the outcome. Direct submissions can use built-in repairs without a model API key.

Design rule checking (DRC) tests geometry such as wire spacing. Layout versus schematic (LVS) checks extracted connectivity against the reference netlist. Both reports must match the same final layout. A missing, skipped or timed-out check cannot establish a pass. Timing is reported separately.

[Agent design](docs/agent/AGENT_DESIGN.md) · [Signoff criteria](r2g-skills/signoff-loop/references/signoff-contract.md) · [Recipe selection](r2g-skills/signoff-loop/scripts/reports/diagnose_signoff_fix.py)

</details>

<a id="demo"></a>

## 03. Repair in action

### One design, two repair rounds

The first check on `blur`, an image filter on ASAP7, reported **22 violations**. The first repair cleared all 17 upper-metal spacing violations, but via spacing violations rose from five to six. That new report determined what the harness tried next.

| Initial route · 22 violations | First repair · 6 violations | Second repair · 0 violations |
|:---:|:---:|:---:|
| ![Initial route (22)](assets/readme/r0-markers.png) | ![First repair (6)](assets/readme/r1-markers.png) | ![Second repair (0)](assets/readme/r2-metal.png) |
| 17 metal · 5 via | 0 metal · 6 via | 0 metal · 0 via |

The first recipe increased upper-metal spacing by 1 nm. The second expanded the keepout around vias by 10 nm. Both changed the router inputs. All three checks used the same rule deck.

The final layout passed **all 334 DRC rules** and LVS. The harness exported five graph views and a netlist graph. **All 297 data checks passed.** The design still missed setup timing.

[Run records](docs/examples/blur.json) · [Violation coordinates](docs/examples/markers.csv) · [All 297 data checks](docs/examples/verify-checks.csv)

<details>
<summary><b>Watch the job replay and inspect the checks</b></summary>

![Recorded stages of the blur job, from synthesis and two repairs to graph verification](assets/readme/replay-en.gif)

Orange markers show upper-metal spacing violations and gold markers show via spacing violations. Nearby markers can overlap. Each of the first two checks ran 333 rules and skipped one slow rule after detecting violations. The final check ran all 334.

This run used [`blur.v`](https://github.com/bushbecky/image-processing/blob/792b012778b278b82225b372f1bff5a320316334/Blurring/Blurring.srcs/sources_1/new/blur.v) and two built-in recipes. ASAP7 signoff requires a Calibre license and the official rule decks. The open-source quick start below uses Nangate45.

</details>

### One recurring fault, three different designs

Two independent Nangate45 designs showed the same pattern of LVS mismatches. Both passed DRC and LVS after the synthesis setting changed to `ABC_AREA=0`. The harness recorded the common edit and its conditions as a recipe.

| Design | Role in the experiment | LVS mismatches |
|---|---|---:|
| [`sync_fifo`](https://github.com/Anbu-terminator/Sync-FIFO-Verilog/blob/2cb613006aa2fabf25c6af0239a2b8801337cb08/rtl/sync_fifo.v#L16) | First successful fix | 31 → 0 |
| [`uart_full_duplex_32bit`](https://github.com/124107157-KV/UART/blob/db2efaf84236e83508c1a0af2d03f33c900be1e3/Sources/uart_full_duplex_32bit.v#L23) | Independent confirmation | 33 → 0 |
| [`cxl_ucie_bridge`](https://github.com/markrthomas/ucie-cxl-bridge/blob/ecb4264aaff304f1defa4e4d3380bbebc4197f87/src/cxl_ucie_bridge.v#L12) | Reused the recipe and restarted synthesis | **6 → 0** |

The third design contributed no validation evidence for that recipe. A separate recipe handled its antenna violations. [Inspect the matching conditions and reuse record](docs/examples/reuse.json).

<a id="data"></a>

## 04. From a circuit design to a training example

The goal of **routing congestion prediction** is to spot areas that may run out of room for wires as soon as the cells are placed.

[![Lower half of Figure 1. The harness takes RTL through physical design, repairs failed checks, and turns verified layouts into images or circuit graphs. Click to enlarge.](assets/readme/figure1-workflow.png)](assets/readme/figure1-workflow.png)

The diagram above is the lower half of [Figure 1 in the paper](https://arxiv.org/pdf/2612.32188). Follow gates **G3 and G4**. At placement (step 4), the dashed line shows that they need to connect. At routing (step 6), the solid blue line shows the path the wire actually takes.

When many wires cross the same area, they compete for a limited number of routing tracks. To capture this local demand, R2GSkills divides the layout into a grid and pairs two observations for each grid cell.

- **Input from placement.** The input includes the density of circuit cells and pins in that grid cell.
- **Target from routing.** The target is the fraction of tracks used in each direction. For example, using 9 of 10 horizontal tracks gives 90% horizontal utilization.

After the layout passes signoff, the harness builds and checks these examples. A model trained on the pairs can estimate congestion in a new design from placement alone.

The bottom right of the diagram shows two ways to represent a design. Layout images preserve spatial patterns, as in the example above. Circuit graphs capture connections between components.

| Representation | What it captures | Example prediction |
|---|---|---|
| Layout image (`image`) | Each pixel records the distribution of cells and pins in one grid cell. | Where is congestion likely? |
| Circuit graph (`graph`) | Nodes and edges describe how cells, pins and nets connect. | How long will a net be after routing? |

<details>
<summary><b>Design stages, output files and supported platforms</b></summary>

**Design stages.** Steps 3–6 cover floorplanning, placement, clock tree synthesis and routing. The harness captures [snapshots at all four stages](r2g-skills/def-graph/references/four-stage-dataset.md). For predictions before routing, inputs include only information available at the chosen stage.

**Outputs.** Choose one output per run. [`image`](r2g-skills/def-graph/SKILL.md) writes multi-channel images and labels to `.npz` files. [`graph`](r2g-skills/def-graph/references/graph-dataset.md) exports five circuit views (B–F) and a netlist graph in PyTorch Geometric format. The [graph verifier](tools/verify_graph_dataset.py) uses the original design files to check connectivity and label assignments. Choose `signoff` to get the final layout and check reports without building a dataset.

**Platforms.** The standard installation supports Nangate45, SKY130HD and GF180. ASAP7 additionally requires [Calibre](r2g-skills/signoff-loop/references/calibre-signoff.md). [See platform support and check coverage](docs/guide.md#platforms).

</details>

<a id="quick-start"></a>

## 05. Quick start

Run the built-in 8-bit `counter8` design on x86-64 Linux. This installs just the Nangate45 platform and runs an RTL-to-dataset self-test without a model API key.

<details>
<summary><b>System requirements and disk space</b></summary>

Use glibc 2.35 or later, Git, curl, CA certificates and Python 3.10+ with `venv`. The installer needs access to GitHub, Conda and PyPI. Allow about 80 GB for a full installation with all three open platforms and the self-test. [Installer options](docs/guide.md#install).

</details>

```bash
git clone https://github.com/ShenShan123/r2g-skills.git
cd r2g-skills
bash install.sh --platforms nangate45 --no-config --selftest
export PATH="$HOME/.local/bin:$PATH"
r2g status
```

For a successful self-test, the job should report `passed` and `total` as `1`. The `package` field points to the archive, normally under `~/.r2g/datasets/`. Open `index.json` in the extracted archive to inspect the result for each design.

<details>
<summary><b>Run your own project, submit a batch or connect an MCP client</b></summary>

Substitute your local source directories. The first command runs a single design and the second submits a batch.

```bash
r2g run ./my_rtl --platform nangate45 --output graph
r2g run --batch ./designs --platform nangate45 --output image
```

- **Web app** — Run `r2g ui` and open `http://127.0.0.1:8770` locally. For a remote host, [forward the port](docs/guide.md#usage).
- **Agent** — Configure a model and run `r2g chat`. For an external client, use `r2g mcp` as a stdio server.
- **Standalone skills** — Run `bash r2g-skills/install.sh --codex --user` to install the four skills for Codex. Install the EDA tools separately.

[CLI](agent/r2g_agent/cli.py) · [MCP server](agent/r2g_agent/mcp_server.py) · [Full user guide](docs/guide.md)

</details>

<a id="results"></a>

## 06. Paper results

### RTL acquisition

[Table 2](https://arxiv.org/pdf/2612.32188#page=5) compares R2GSkills with Codex for GPT and with DeepSeek Harness for DeepSeek. All four runs used the same budget and design size quotas. Each produced **200 open-source RTL designs that passed independent checks**.

With the number of designs held fixed, R2GSkills drew from **46 more repositories** in each comparison. API cost per run fell by **99.6%** for GPT and **97.5%** for DeepSeek.

![With GPT, repository coverage rose from 90 to 136 and API cost fell from $10.896 to $0.041. With DeepSeek, coverage rose from 86 to 132 and cost fell from $1.312 to $0.033.](assets/readme/acquisition-en.png)

The model plans where to search. Scripts download the sources, resolve dependencies and run synthesis. This division of work cuts API spending, though acquisition took longer. Elapsed time rose from 2.62 to 4.76 hours for GPT and from 4.98 to 6.79 hours for DeepSeek.

<details>
<summary><b>View the selection criteria and resource use per run</b></summary>

Each run had to find 70 small designs (100–999 cells), 90 medium designs (1,000–9,999 cells) and 40 large designs (10,000–99,999 cells), measured after synthesis on SKY130HD. Each repository could contribute at most four designs. An independent evaluator fetched the sources again and checked licensing, dependencies, synthesis, size, functional inputs and outputs, and exact netlist duplicates.

| Model | Harness | Repositories ↑ | Tokens (M) ↓ | API cost (USD) ↓ | Time (h) ↓ |
|---|---|---:|---:|---:|---:|
| GPT | Codex | 90 | 85.5847 | 10.896 | 2.62 |
| GPT | R2GSkills | **136** | **0.0121** | **0.041** | 4.76 |
| DeepSeek | DeepSeek Harness | 86 | 92.7683 | 1.312 | 4.98 |
| DeepSeek | R2GSkills | **132** | **0.0473** | **0.033** | 6.79 |

Each row represents one acquisition run. API costs are estimates based on recorded token usage and fixed rates. Times exclude independent evaluation. The 6.79-hour run also excludes time spent reformatting the submission.

</details>

**Code**　[Acquisition workflow](r2g-skills/rtl-acquire/scripts/run_expansion_round.py) · [Candidate screening](r2g-skills/rtl-acquire/scripts/acquire/discover_download_candidates.py) · [Synthesis and conversion](r2g-skills/rtl-acquire/scripts/execute/expand_candidates.py) · [Netlist deduplication](r2g-skills/rtl-acquire/scripts/validate/check_mapped_netlist_duplicates.py)

### Physical design repair

On **1,198 baseline failures**, we compared LLM-only repair with a workflow that tries recipes from the Repair Knowledge Base (RKB) first. Each comparison used the same model and EDA tools. Stored recipes resolved **931 cases**. The harness called the model for the remaining 267. Mean API cost includes every evaluated case.

![DeepSeek repair rate rose from 47.8% to 82.0% while mean cost fell from $0.178 to $0.045. GPT rose from 77.9% to 88.7% as cost fell from $0.229 to $0.088.](assets/readme/results-en.png)

<details>
<summary><b>View the repair rates and mean API costs in USD</b></summary>

| Model | LLM repair rate ↑ | RKB + LLM repair rate ↑ | LLM cost/case ↓ | RKB + LLM cost/case ↓ |
|---|---:|---:|---:|---:|
| DeepSeek | 47.8% | **82.0%** | $0.178 | **$0.045** |
| GPT | 77.9% | **88.7%** | $0.229 | **$0.088** |

</details>

**Code**　[Knowledge store](agent/r2g_agent/knowledge.py) · [Diagnosis and recipe selection](r2g-skills/signoff-loop/scripts/reports/diagnose_signoff_fix.py) · [Repair and recheck](r2g-skills/signoff-loop/scripts/flow/fix_signoff.sh)

### Dataset verification

After signoff, the harness checks that the exported data still describes the original circuit. For example, a correct congestion value assigned to the wrong cell would give the model a misleading training example.

The test covered 30 designs per platform across four platforms. Each design underwent eight image checks and 900 graph checks. R2GSkills passed **every check on all 120 designs**. [Read the paper and appendix](https://arxiv.org/pdf/2612.32188).

**Code**　[Build images](r2g-skills/def-graph/scripts/flow/run_images.sh) · [Verify images](r2g-skills/def-graph/scripts/extract/images/verify_images.py) · [Build graphs](r2g-skills/def-graph/scripts/flow/run_graphs.sh) · [Verify graphs](tools/verify_graph_dataset.py)

<a id="docs"></a>

## 07. Documentation and code

| Topic | Start here |
|---|---|
| Installation, remote access and model settings | [User guide](docs/guide.md) · [Installer](install.sh) |
| Running multiple designs | [Agent architecture](docs/agent/AGENT_DESIGN.md) · [Scheduler](agent/r2g_agent/pipeline.py) |
| Acquiring and screening RTL | [Acquisition guide](r2g-skills/rtl-acquire/SKILL.md) · [Workflow](r2g-skills/rtl-acquire/scripts/run_expansion_round.py) · [Netlist deduplication](r2g-skills/rtl-acquire/scripts/validate/check_mapped_netlist_duplicates.py) |
| Diagnosing failures and choosing a repair | [Failure patterns](r2g-skills/signoff-loop/references/failure-patterns.md) · [Knowledge base](r2g-skills/signoff-loop/knowledge/README.md) |
| Checking generated datasets | [Graph format](r2g-skills/def-graph/references/graph-dataset.md) · [Independent verifier](tools/verify_graph_dataset.py) |

<details>
<summary><b>Repository layout</b></summary>

```text
r2g-skills/
├── install.sh       Agent and toolchain installer
├── agent/           Scheduler, CLI, web service and MCP server
├── webui/           Web frontend
├── r2g-skills/      Four standalone skills
├── tools/           Batch utilities and dataset verification
└── docs/            Guides, architecture and example records
```

</details>

<a id="citation"></a>

## 📝 Citation

If you use R2GSkills in your research, please cite [our paper](https://arxiv.org/abs/2612.32188).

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

[MIT License](LICENSE) · [Changelog](CHANGELOG.md) · [Back to top ↑](#top)
