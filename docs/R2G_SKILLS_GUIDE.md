# `r2g-skills` Architecture, Chip-Design Use Cases & Omarchy OS Setup Guide

> **What this repository is:** An autonomous open-source EDA agent and 4-skill pipeline (**RTL → OpenROAD Place & Route → DRC/LVS/RCX Signoff → Self-Repair → Verified ML Graph & Image Datasets**), exposed through a standalone `r2g` CLI, FastAPI/React WebUI, MCP server, and standard `SKILL.md` skills for Claude Code and OpenAI Codex.

---

## Navigation

- **Part 1 — Quick Start & System Prerequisites (ADHD-Friendly Checklists)**
  - [1.1 Windows 11 vs. Omarchy OS Reality Check](#11-windows-11-vs-omarchy-os-reality-check)
  - [1.2 Concrete Resource and Time Budget](#12-concrete-resource-and-time-budget)
  - [1.3 Step 1 Host Prerequisites on Omarchy OS](#13-step-1-host-prerequisites-on-omarchy-os)
  - [1.4 Complete Download Inventory](#14-complete-download-inventory)
  - [1.5 Step 2 Install and Verification Sequence](#15-step-2-install-and-verification-sequence)
- **Part 2 — How `r2g-skills` Actually Works (Codebase Architecture)**
  - [2.1 End-to-End Architecture](#21-end-to-end-architecture)
  - [2.2 Core Invariant: The Model Judges, Code Decides](#22-core-invariant-the-model-judges-code-decides)
  - [2.3 The Four Sub-Skills](#23-the-four-sub-skills)
  - [2.4 The Closed Self-Improving Learning Loop](#24-the-closed-self-improving-learning-loop)
  - [2.5 Standalone r2g Agent, WebUI, MCP Server, and Tools](#25-standalone-r2g-agent-webui-mcp-server-and-tools)
- **Part 3 — Chip-Design Use Cases & Platform Matrix**
  - [3.1 Use Case 1: Autonomous RTL-to-GDSII Implementation and Fmax Closure](#31-use-case-1-autonomous-rtl-to-gdsii-implementation-and-fmax-closure)
  - [3.2 Use Case 2: Self-Healing DRC, LVS, and Routing Congestion Repair](#32-use-case-2-self-healing-drc-lvs-and-routing-congestion-repair)
  - [3.3 Use Case 3: Hard Macro SRAMs and SoC-Scale Digital Flows](#33-use-case-3-hard-macro-srams-and-soc-scale-digital-flows)
  - [3.4 Use Case 4: Leakage-Free AI-for-EDA ML Dataset Engineering](#34-use-case-4-leakage-free-ai-for-eda-ml-dataset-engineering)
  - [3.5 Use Case 5: Corpus-Scale RTL Mining and Batch Campaigns](#35-use-case-5-corpus-scale-rtl-mining-and-batch-campaigns)
  - [3.6 Platform Support Matrix and Hard Rules](#36-platform-support-matrix-and-hard-rules)

---

# Part 1 — Quick Start & System Prerequisites (ADHD-Friendly Checklists)

## 1.1 Windows 11 vs. Omarchy OS Reality Check

**Do NOT run `install.sh` in Windows 11 PowerShell.** [`install.sh`](../install.sh#L66) checks `uname -s == Linux` and exits immediately on non-Linux hosts because OpenROAD, Yosys, Magic, and Netgen ship Linux `x86_64` ELF binaries only.

**Why your Omarchy OS dual-boot plan works cleanly:**
1. Omarchy OS is Arch Linux (`x86_64`, rolling `glibc >= 2.35`), which satisfies the binary bundle's `glibc_min: 2.35` floor natively.
2. **Important Omarchy/Arch quirk:** [`detect_env.sh`](../r2g-skills/eda-install/scripts/setup/detect_env.sh#L40-L46) only checks `apt-get`, `dnf`, `yum`, and `brew` (not `pacman`). Because `PKG_MGR` evaluates to `none`, [`bootstrap.sh`](../r2g-skills/eda-install/bootstrap.sh#L186-L200) **automatically routes you onto the safe no-sudo prebuilt bundle + Miniconda (`litex-hub`/`conda-forge`) path**.
3. **Display note (Hyprland Wayland):** Automated DRC/LVS runs KLayout headlessly (`klayout -b`) and needs no display server. If you launch KLayout GUI or `gtkwave` on Hyprland, set `QT_QPA_PLATFORM=xcb` if a Qt window refuses Wayland.

## 1.2 Concrete Resource and Time Budget

| Dimension | Minimum / Target Requirement | Source / Reason |
|---|---|---|
| **OS & Arch** | Linux `x86_64`, `glibc >= 2.35` (Omarchy OS qualifies) | [`toolchain_bundle.json`](../r2g-skills/eda-install/references/toolchain_bundle.json#L6) |
| **Free Disk Space** | **>= 80 GB** on `--prefix` volume + `$HOME` | 3-platform install (~10–15 GB unpacked) + **50 GB** `min_free_gb` runtime disk guard ([`install.sh`](../install.sh#L82), [`config.py`](../agent/r2g_agent/config.py#L84)) |
| **Host Python** | **Python >= 3.10** with `venv` and `ensurepip` | Checked in [`install.sh`](../install.sh#L74) |
| **Network Access** | GitHub, `repo.anaconda.com`, `anaconda.org/litex-hub`, `conda-forge`, PyPI, `download.pytorch.org` | [`README.md`](../README.md#L102), [`_setup_lib.sh`](../r2g-skills/eda-install/scripts/setup/_setup_lib.sh#L17-L21) |
| **Install Time** | **~15–35 minutes** (network-dependent; no OpenROAD compile) | Prebuilt binaries vs ~30–60 min source build |
| **Self-Test Time** | **~3–5 minutes** per platform (`counter8` RTL → verified graph) | [`cli.py`](../agent/r2g_agent/cli.py#L154) |

## 1.3 Step 1 Host Prerequisites on Omarchy OS

Install these minimal OS packages on Omarchy OS **before** cloning or running `install.sh`:

1. `sudo pacman -Syu --needed git curl ca-certificates python tar base-devel which`
2. Verify `python3 -c "import sys, venv, ensurepip; print(sys.version)"` prints Python `>= 3.10` with no errors.
3. Verify your target partition has **>= 80 GB free** (`df -h`), and pick a dedicated directory on your largest writable volume for `--prefix` (never fill a small `$HOME` with the ~8 GB SKY130 PDK + Miniconda + PyTorch venv).
4. **Optional (only if editing the React frontend):** Node.js + npm (`webui/package.json`). Normal users do **not** need Node.js because the built UI already ships in `agent/r2g_agent/web/dist/`.
5. **Optional (only if you want a local LLM with zero cloud API fees):** Install `ollama` and pull a tool-calling model (default configured preset in [`config.py`](../agent/r2g_agent/config.py#L42-L43): `qwen2.5:14b` on `http://localhost:11434/v1`).

## 1.4 Complete Download Inventory

When you run `bash install.sh --platforms nangate45,sky130hd,gf180`, `eda-install` and `install.sh` download and verify the exact artifacts below into `--prefix` and `~/.r2g`:

| Component | Exact Artifact / Version | Channel / Source | Purpose |
|---|---|---|---|
| **Core PnR + Synth + DRC/LVS Engine** | `r2g-toolchain-openroad-26Q3-318-g6b9d7fb806-yosys-0.64-klayout-0.30.7.tar.gz` (~220 MB, sha256-checked) | GitHub Release `toolchain-2026.10.2` ([`toolchain_bundle.json`](../r2g-skills/eda-install/references/toolchain_bundle.json)) | OpenROAD `26Q3-318-g6b9d7fb806`, Yosys `0.64`, OpenSTA, KLayout `0.30.7` |
| **ORFS Flow & Nangate45 Collateral** | `OpenROAD-flow-scripts` shallow checkout at `a5ff7ef7dac4338e6e5fad7710b85fc6c8f3503c` + bundled DRC/LVS/antenna decks & `sky130hs.lyt` patch | GitHub (`The-OpenROAD-Project/OpenROAD-flow-scripts`) + [`tools/`](../tools) | Place-and-route Tcl flow, `nangate45` PDK, strict signoff decks |
| **SystemVerilog Slang Frontend** | OSS CAD Suite `2025-03-29` (`yosys 0.51+101`, `slang.so`, sha256-checked) | GitHub Release (`YosysHQ/oss-cad-suite-build`) ([`slang_bundle.json`](../r2g-skills/eda-install/references/slang_bundle.json)) | Isolated experimental SV elaboration (`R2G_SLANG_YOSYS`) |
| **Miniconda3 + `eda` Env** | `Miniconda3-latest-Linux-x86_64.sh` + `iverilog`, `verilator`, `make`, `gawk`, `time`, `magic`, `netgen` | `repo.anaconda.com` + `--override-channels -c litex-hub -c conda-forge` ([`_setup_lib.sh`](../r2g-skills/eda-install/scripts/setup/_setup_lib.sh)) | Lint, simulation, SKY130/GF180 DRC/LVS extraction & comparison |
| **Open Foundry PDKs** | `open_pdks.sky130a` (`1.0.471_0_g97d0844`, ~8 GB) + `open_pdks.gf180mcuc` (`1.0.471_1_gd8bfd6f`), sha256-checked | Conda `litex-hub` ([`pdk_packages.json`](../r2g-skills/eda-install/references/pdk_packages.json)) | SKY130A and GF180MCU C foundry tech/Magic/Netgen collateral |
| **Python Environments (3)** | **1.** Agent venv (`~/.r2g/venv`): `fastapi`, `uvicorn[standard]`, `httpx[socks]`, `pyyaml`, `mcp`, `python-multipart` ([`pyproject.toml`](../agent/pyproject.toml))<br>**2.** Graph venv (`pyenvs/r2g-graph`): CPU `torch`, `torch_geometric`, `pandas` ([`install_graph.sh`](../r2g-skills/eda-install/scripts/setup/install_graph.sh))<br>**3.** Tiny `orfs-python` (`pyyaml`) if system Python lacks `yaml` ([`install_frontend.sh`](../r2g-skills/eda-install/scripts/setup/install_frontend.sh#L35-L40)) | PyPI + `download.pytorch.org/whl/cpu` | Agent/WebUI/MCP server, PyG dataset assembly, ORFS Python helpers |

> **What is NOT downloaded automatically:**
> 1. **LLM API Keys** (optional if you only use the WebUI/CLI deterministic runs via `--no-config`; required for `r2g chat` / LLM assistant — supports DeepSeek, Qwen, Kimi, GLM, Doubao, OpenAI, Gemini, Anthropic, Ollama, or custom OpenAI-compatible).
> 2. **ASAP7 Commercial Signoff Stack** (only if targeting 7nm `asap7`: requires your own Siemens Calibre `CALIBRE_EXE`, reachable `MGLS_LICENSE_FILE`, and official encrypted ASAP7 r1p7 DRC/LVS decks).
> 3. **Dev/Test Extras** (only if running repo pytest suites): `pytest>=8`, `jsonschema` (and optional `pyg-lib`/`torch-sparse` for 4 `gnn-node` NeighborSampler tests noted in [`CLAUDE.md`](../CLAUDE.md#L130-L132)).

## 1.5 Step 2 Install and Verification Sequence

Run these exact commands inside your Omarchy OS terminal:

1. **Clone and preview the toolchain plan (installs nothing):**
   ```bash
   git clone https://github.com/ShenShan123/r2g-skills.git
   cd r2g-skills
   bash r2g-skills/bootstrap.sh --dry-run --prefix "$HOME/r2g_toolchain"
   ```
2. **Run the full 3-platform installer (`nangate45`, `sky130hd`, `gf180`):**
   ```bash
   bash install.sh --yes --prefix "$HOME/r2g_toolchain" --platforms nangate45,sky130hd,gf180 --no-config
   ```
   *(Replace `--no-config` with `--provider deepseek --key-env DEEPSEEK_API_KEY` or configure later with `r2g config --provider ollama --model qwen2.5:14b`.)*
3. **Verify strict platform readiness (`STRICT-READY` on all 3 platforms):**
   ```bash
   R2G_STRICT_PLATFORMS="nangate45 sky130hd gf180" \
     bash r2g-skills/signoff-loop/scripts/flow/check_env.sh
   ```
4. **Run the built-in end-to-end self-test (`counter8`: RTL → GDS → DRC/LVS → PyG graph → verified):**
   ```bash
   r2g selftest --platform nangate45
   ```
5. **Launch the WebUI or link the 4 skills into Claude Code / Codex:**
   ```bash
   r2g ui                                            # Open http://127.0.0.1:8770
   bash r2g-skills/install.sh --project . --link     # Symlink all 4 skills into ./.claude/skills/ (add --codex for Codex)
   ```
   *(Always pass `--link`, never plain copy, so skill edits stay live; see [`r2g-skills/install.sh`](../r2g-skills/install.sh#L13-L14).)*

---

# Part 2 — How `r2g-skills` Actually Works (Codebase Architecture)

## 2.1 End-to-End Architecture

```mermaid
flowchart TB
    subgraph Entrypoints["1. User & Agent Entrypoints"]
        WEB["React WebUI (webui/ -> web/dist/)"]
        CLI["r2g CLI (agent/r2g_agent/cli.py)"]
        MCP["MCP Server (r2g mcp -> stdio)"]
        SK["Claude Code / Codex SKILL.md Symlinks"]
    end

    subgraph Orchestrator["2. Standalone Agent Runtime (agent/r2g_agent/)"]
        SRV["FastAPI Server + SessionStore (server.py)"]
        LOOP["Model-Agnostic Agent Loop (agent_loop.py + llm/)"]
        TOOLS["21 JSON Tools (tools.REGISTRY)"]
        PIPE["Pipeline Worker Pool (pipeline.py + fcntl slots)"]
    end

    subgraph Skills["3. Four Modular Sub-Skills (r2g-skills/)"]
        S0["eda-install<br/>(detect -> plan -> install -> env.local.sh -> check_env)"]
        S1["rtl-acquire<br/>(acquire -> ORFS synth -> netlist_graph -> promote)"]
        S2["signoff-loop<br/>(RTL -> ORFS PnR -> DRC/LVS/RCX -> fix_signoff)"]
        S3["def-graph<br/>(Labels Y + Features X -> PyG b..f / R2G2.0 / GCell Images)"]
    end

    subgraph MemoryAndGates["4. Honesty Gates and Closed Learning Loop"]
        GATE["Deterministic Checkers<br/>(platform_capability, signoff_gate, r2g_bounded_run)"]
        VER["Independent Dataset Verifiers<br/>(verify_graph_dataset.py, verify_images.py, validate_four_stage.py)"]
        KDB[("knowledge.sqlite + heuristics.json<br/>(tracked experience, symptom-indexed)")]
        JDB[("journal.sqlite<br/>(gitignored local action ledger)")]
        EL["engineer_loop.py<br/>(shadow -> candidate -> A/B arms -> promoted)"]
    end

    WEB --> SRV
    CLI --> SRV
    SRV --> LOOP --> TOOLS --> PIPE
    MCP --> TOOLS
    SK --> S0
    SK --> S1
    SK --> S2
    SK --> S3
    PIPE --> S1
    PIPE --> S2
    PIPE --> S3
    S0 -. "pins _env.sh / env.local.sh" .-> S1
    S0 -. "pins _env.sh / env.local.sh" .-> S2
    S0 -. "pins _env.sh / env.local.sh" .-> S3
    S1 -- "promote_candidates.py" --> S2
    S2 -- "6_final.def/.odb/.spef" --> S3
    S2 --> GATE
    S3 --> GATE --> VER
    S1 -- "ingest_run.py (synth_only)" --> KDB
    S2 -- "ingest_run.py (every run)" --> KDB
    S2 -- "journal actions" --> JDB
    KDB --> EL --> S2
```

## 2.2 Core Invariant: The Model Judges, Code Decides

Across [`docs/agent/AGENT_DESIGN.md`](../docs/agent/AGENT_DESIGN.md#L14-L23), [`agent/r2g_agent/prompts/system.md`](../agent/r2g_agent/prompts/system.md#L48-L69), and [`agent/r2g_agent/tools.py`](../agent/r2g_agent/tools.py#L7-L9), the system enforces a strict boundary between **LLM judgment** and **deterministic code truth**:

| Responsibility | Owned by LLM (`agent_loop.py` / Claude / Codex) | Owned by Deterministic Code |
|---|---|---|
| **Intent & Triage** | Parse user specs, search/pick RTL repos, read failure logs, choose next repair hypothesis | Never edits user RTL directly ([`system.md`](../agent/r2g_agent/prompts/system.md#L66-L67)) |
| **Execution** | Call `start_job`, `diagnose`, `fmax_search`, `fix_signoff` | Execute `run_orfs.sh`, bounded signoff checkers (`_bounded_run.sh`), `extract_*.py` |
| **Pass/Fail Verdicts** | **Forbidden from declaring a pass** (`tools.py` exposes no pass-marking tool) | `check_timing.py`, `run_{drc,lvs,netgen_lvs,calibre_*}.sh`, `signoff_gate.py`, `verify_graph_dataset.py` |
| **Safety & Accounting** | Read `knowledge_lookup`, `flow_params` | Enforce `PLACE_DENSITY_LB_ADDON >= 0.10`, `min_free_gb`, digest lineage, `result_vector.py` rollback |

A crashed, killed, or timed-out checker **never** evaluates to clean (`no verdict != pass`).

## 2.3 The Four Sub-Skills

All four skills share a **byte-identical** environment resolver [`scripts/flow/_env.sh`](../r2g-skills/eda-install/scripts/flow/_env.sh) (verified across skills by `tools/run_v1_validation_registry.py` gate `GC-ENV-02`). Resolution precedence per variable is:
1. Caller shell environment (`ORFS_ROOT=...`)
2. `$R2G_ENV_FILE`
3. Per-skill `<skill>/references/env.local.sh` (generated by `eda-install`)
4. `$ORFS_ROOT/env.sh`
5. `/opt/openroad_tools_env.sh`
6. Autodetection (`command -v` and known Conda/`$HOME` prefixes, while restoring pinned overrides so system scripts cannot silently downgrade `YOSYS_EXE` or `OPENROAD_EXE`).

### 1. `eda-install` — Toolchain Detection, Provisioning & Pinning
- **Orchestrator:** [`bootstrap.sh`](../r2g-skills/eda-install/bootstrap.sh) (`detect → plan → install → pin → verify`).
- **Conflict Guard:** [`resolve_pins.sh`](../r2g-skills/eda-install/scripts/setup/resolve_pins.sh) runs before planning and fails closed (`exit 4`) if two consumer skill `env.local.sh` files disagree on `ORFS_ROOT`/`PDK_ROOT`.
- **Tiered Installers (`scripts/setup/install_*.sh`):**
  - `core`: Verifies `glibc >= 2.35`, downloads & sha256-verifies the prebuilt toolchain bundle, shallow-fetches ORFS at the validated commit (`tarball` fallback if `git fetch` stalls).
  - `frontend`: Provisions `iverilog`, `verilator`, `make`, `gawk`, `time` into Conda `eda`, sets up `orfs-python` if `yaml` is missing, and installs the separate sha256-verified Yosys+Slang bundle (`R2G_SLANG_YOSYS`).
  - `sky130` & `pdk`: Installs `magic`, `netgen`, and pinned `open_pdks.sky130a` / `open_pdks.gf180mcuc` into `eda` on the big volume, validating package sha256 against `conda-meta`.
  - `platform_rules`: Installs bundled `nangate45` DRC/LVS/antenna collateral and runs [`patch_sky130hs_lyt.py`](../tools/patch_sky130hs_lyt.py) + [`sky130hs_gds_canary.py`](../tools/sky130hs_gds_canary.py) (fail-closed geometry verification for `sky130hs` DEF→GDS layer mapping), writing [`install_manifest.json`](../r2g-skills/eda-install/scripts/setup/install_platform_rules.sh#L148-L190).
  - `graph`: Creates `pyenvs/r2g-graph` with CPU `torch`, `torch_geometric`, and `pandas`.
- **Pin & Verify:** [`write_env_local.sh`](../r2g-skills/eda-install/scripts/setup/write_env_local.sh) writes `env.local.sh` into `signoff-loop`, `def-graph`, and `rtl-acquire`; [`check_env.sh`](../r2g-skills/eda-install/scripts/flow/check_env.sh) runs executable, PyYAML, PyG import, and `platform_capability.py --strict` checks.

### 2. `rtl-acquire` — Corpus-Scale RTL Discovery & Synthesis-Only Graphs
- **Position:** Strictly **upstream** of `signoff-loop` (`acquire → expand (synth-only) → repair → validate → publish → snapshot → promote`). Never runs place-and-route or signoff.
- **Scoped-Reuse Contract ([`rtl-acquire/SKILL.md`](../r2g-skills/rtl-acquire/SKILL.md#L25-L106)):**
  - **Owns:** Candidate discovery (local `_downloads`, repo manifests, or certified snapshots from the embedded `vendor/rtl-expander/` engine via `import_expander_snapshot.py`), tokenized risk flagging (`rtl_risk.py` — RAM/macro names flag risk without prematurely rejecting designs like `picorv32`), deterministic frontend repair (missing includes, template stubs, `SYNTH_MEMORY_MAX_BITS`, GHDL/`vhd2vl`/`sv2v` fallbacks + LEC-lite), mapped-netlist deduplication, quality scoring, and publish eligibility gating.
  - **Borrows:** `_env.sh`, ORFS synthesis (`run_orfs.sh` with `ORFS_STAGES=synth`), `def-graph`'s `netlist_graph.py` (`netlist_graph.pt`), and `signoff-loop`'s `knowledge.sqlite` (ingested with `R2G_FLOW_SCOPE=synth_only`, emitting `synth-frontend-*` failure events).
- **Bridge to Full Flow:** [`promote_candidates.py`](../r2g-skills/rtl-acquire/scripts/promote/promote_candidates.py) converts `status == success` candidates into self-contained `design_cases/<name>/` projects with vendored RTL, proven synth knobs, inferred clocks in `constraint.sdc`, and `validate_config.py` readiness checks.

### 3. `signoff-loop` — RTL → GDSII Implementation, Signoff & Self-Repair
- **Strict Stage Order ([`signoff-loop/SKILL.md`](../r2g-skills/signoff-loop/SKILL.md#L106-L300)):**
  1. **Spec & Project Init:** `normalize_spec.py` → `init_project.py` creates `input/`, `rtl/`, `tb/`, `constraints/`, `lint/`, `sim/`, `synth/`, `backend/`, `drc/`, `lvs/`, `rcx/`, `reports/`.
  2. **Frontend Gates:** `validate_config.py` → `run_lint.sh` → `run_sim.sh` → `run_synth.sh` (never skip a failing frontend stage).
  3. **ORFS Physical Flow (`run_orfs.sh`):** Isolates workspace by `FLOW_VARIANT` (derived from project dirname), locks the ORFS workspace (`_workspace_lock.sh`), heals stale `*_TCL` hook paths, runs the 6 stages (`synth → floorplan → place → cts → route → finish`) wrapped in process-group `timeout` (`ORFS_TIMEOUT`, default `7200` s), and archives `backend/RUN_<ts>_<pid>_<rand>/` with SHA256 stage artifact manifests.
  4. **Timing Gate & Fmax Search:** `extract_ppa.py` + `check_timing.py` classify **both** WNS and TNS (taking the worse of the two):
     - `clean` (`WNS >= 0, TNS >= 0`) → proceed to signoff.
     - `minor` (`WNS >= -2.0` AND `TNS >= -10.0`) → auto-relax `clk_period` to `suggested_clock_period` and re-run.
     - `moderate` / `severe` / `unconstrained` (`WNS > 1e+30`) → stop and present options.
     - [`fmax_search.py`](../r2g-skills/signoff-loop/scripts/reports/fmax_search.py): Loose-first search using cheap placement probes (`ORFS_STAGES="synth floorplan place"`), corrected by a learned per-family deterioration model, with lazy ±2% confirm grid (default ON, −29% ORFS wall time), optional `--verify` full-flow confirmation, and `--ecp-refine` (+20.6% median verified Fmax on `nangate45`, +7.6% on `sky130hd`).
  5. **Bounded Signoff & Evidence Bundle:** Every checker runs under [`_bounded_run.sh`](../r2g-skills/signoff-loop/scripts/flow/_bounded_run.sh) (`r2g_bounded_run`: isolated session, direct log, `TERM→grace→KILL` tree reap):
     - DRC (`run_drc.sh` checker-only KLayout, `run_magic_drc.sh` for SKY130, `run_calibre_drc.sh` for ASAP7)
     - LVS (`run_lvs.sh` KLayout, `run_netgen_lvs.sh` Magic+Netgen production path for SKY130/GF180, `run_calibre_lvs.sh` for ASAP7)
     - RCX (`run_rcx.sh` OpenRCX → `6_final.spef`)
     - Binding manifest (`build_signoff_manifest.py`): ties `ppa.json`, `route.json`, `timing_check.json`, `drc.json`, `lvs.json`, `rcx.json`, SDC period, and GDS/DEF SHA256 digests into `strict_clean`.
  6. **Automated Signoff Repair (`fix_signoff.sh`):**
     - `diagnose_signoff_fix.py` ranks strategies empirically and writes accepted edits inside `# >>> r2g signoff-fix (auto) >>>` blocks in `config.mk`.
     - Stage-scoped reflow (`FROM_STAGE=<rerun_from>`) cleans only from the affected stage onward so `config.mk` changes take effect without wiping earlier clean stages.
     - **Global Non-Regression Guard ([`result_vector.py`](../r2g-skills/signoff-loop/knowledge/result_vector.py)):** Snapshots full cross-check vector before every reflow; if a DRC fix damages routing/LVS (e.g., DRC drops while route errors appear), it marks `regression`, **reverts** `config.mk`, and excludes the false win from positive learning.

### 4. `def-graph` — Verified ML Dataset Construction (3 Products)
Consumes only signed-off physical artifacts (`6_final.def`, `6_final.odb`, stage `.odb`s, `6_final.spef`, platform Liberty/LEF) via the shared [`scripts/extract/techlib/`](../r2g-skills/def-graph/scripts/extract/techlib/) parser (`profile.py`, `resolve.py`, `def_parse.py`, `lef.py`, `liberty.py`, `cell_types.py`).

- **Fail-Closed Signoff Gate ([`signoff_gate.py`](../r2g-skills/def-graph/scripts/flow/signoff_gate.py)):** `run_graphs.sh` and `run_images.sh` enforce signoff by default (drc ∈ `{clean, clean_beol}`, lvs ∈ `{clean, skipped}`, route residuals 0, and digest-verified 6-stage lineage via `effective_stages.py`). Tags output `dataset_tier: strict_clean` vs `research`.
- **Product 1 — Five PyG Graph Views `b`–`f` ([`run_graphs.sh`](../r2g-skills/def-graph/scripts/flow/run_graphs.sh)):**
  - `run_labels.sh` (Y: congestion, wirelength, path timing delay, IR drop, SPEF RC parasitics) + `run_features.sh` (X: `nodes_{gate,net,iopin,pin}.csv`, `edges_*.csv`, `metadata.csv`), both keyed to the exact same `6_final.def`.
  - Progressive graph folding (`b`: full 4-type bipartite; `c`: pins folded into gate-net edges; `d`: nets folded into pin-cliques; `e`: gates+nets folded into pin-cliques; `f`: nets folded into gate-cliques), plus pre-layout `netlist_graph.pt` sharing the per-platform `cell_type_id` vocabulary.
  - Emits **`HeteroData` by default** (value-preserving re-view of the verified block-positional homogeneous `Data`), carrying both normalized targets (`y`) and raw physical targets (`y_raw` twins), plus a separate `rc_edge_*` parasitic edge set (coupling cap + equiv resistance).
- **Product 2 — R2G2.0 Four-Stage Causal `HeteroData` ([`run_stage_dataset.sh`](../r2g-skills/def-graph/scripts/flow/run_stage_dataset.sh)):**
  - Builds `floorplan`, `placement`, `cts`, and `route` graphs sharing one canonical post-Yosys topology (`1_2_yosys.v`, so resizer-deleted cells stay as `placement_valid=0`) and one shared post-route label set.
  - Enforces strict causal cutoffs: subprocess-isolated Stage 02 + `feature_source_sha256` bound to ORFS `stage_artifact_manifest.jsonl`, preventing `5_route.def`/SPEF leakage into earlier stages. Certified by **both** `validate_four_stage.py` and `summarize_four_stage_graph_data.py` (`structural_issues=0`).
- **Product 3 — CircuitNet-Style GCell Raster Images ([`run_images.sh`](../r2g-skills/def-graph/scripts/flow/run_images.sh), [`run_stage_images.sh`](../r2g-skills/def-graph/scripts/flow/run_stage_images.sh)):**
  - Computes 5 pre-route `[x][y]` input channels (`cell_density`, `macro_region`, `rudy`, `pin_rudy`, `pin_density`) aligned pixel-for-pixel to `labels/congestion_grid.json`, paired with post-route `congestion`, `congestion_raw`, and `ir_drop` label maps (`.npz` + PNG previews). Refuses routed feature DEFs.
  - `run_stage_images.sh` creates the 4-stage raster twin (`floorplan` all-zero baseline, `placement` from `2_floorplan`, `cts` from `3_place`, `route` from `4_cts`), verified by the 17-check [`verify_images.py`](../r2g-skills/def-graph/scripts/extract/images/verify_images.py).

## 2.4 The Closed Self-Improving Learning Loop

`signoff-loop` maintains two strictly separated SQLite databases ([`knowledge/README.md`](../r2g-skills/signoff-loop/knowledge/README.md)):

1. **`knowledge.sqlite` (Tracked, Shipped Pre-Trained):** Stores `runs`, `failure_events`, `run_violations`, `fix_events` (Tier-1), `fix_trajectories` (Tier-2, preserved even if raw events archive), `symptoms` & `lessons`, `config_lineage`, `ab_trials`, and `recipe_status`.
2. **`journal.sqlite` (Gitignored, Local Forensics):** Tier-0 ledger of `actions` (`config_knob_delta`, `sdc_edit`, `stage_rerun`, `ab_launch`, `promote`/`demote`), `log_summaries`, and `tool_bugs`.

**Firewall & Per-User Isolation:**
- Learners (`learn_heuristics.py`, `mine_rules.py`) and runtime predictors (`suggest_config.py`, `diagnose_signoff_fix.py`) **never read `journal.sqlite` directly**. Hypotheses from the journal enter `knowledge` tables only when validated against outcomes at ingest time.
- The shipped `knowledge.sqlite` in git opens read-only by default. On startup, [`agent/r2g_agent/knowledge.py`](../agent/r2g_agent/knowledge.py) copies it to `~/.r2g/knowledge/knowledge.sqlite` (and merges upstream `git pull` updates additively via `knowledge_sync.py` under [`honesty.py`](../r2g-skills/signoff-loop/knowledge/honesty.py)).
- **Symptom-Keyed Cross-Platform Transfer:** Recipes are indexed by `{check, class, predicates}` (`symptom_id` via [`symptom.py`](../r2g-skills/signoff-loop/knowledge/symptom.py)), not by design family, allowing a repair proven on `nangate45` to seed priors on `sky130hd` or `gf180`.
- **Autonomous A/B Lifecycle (`engineer_loop.py`):** New/changed recipes enter as `candidate`, are tested head-to-head against a clean control arm (`ab-drain`), and only move `candidate → promoted` on a variance-aware Lower Confidence Bound (LCB) win (`inconclusive` never demotes). Unknown failures open `escalations` without blocking the campaign.

## 2.5 Standalone r2g Agent, WebUI, MCP Server, and Tools

- **CLI (`r2g` via [`cli.py`](../agent/r2g_agent/cli.py)):** `config`, `check-model`, `selftest`, `run` (single or `--batch`), `platforms`, `params`, `status`, `ui`, `chat`, `mcp`, `clean`.
- **Multi-Provider LLM Adapters ([`config.py`](../agent/r2g_agent/config.py), [`llm/`](../agent/r2g_agent/llm/__init__.py)):** Supports `deepseek`, `qwen`, `kimi`, `glm`, `doubao`, `openai`, `gemini`, `anthropic`, `ollama`, and `custom` across OpenAI Chat Completions, OpenAI Responses, and Anthropic native protocols, with block-wise context compaction ([`context.py`](../agent/r2g_agent/context.py)) and API keys isolated in `~/.r2g/credentials.yaml` (`0600`).
- **FastAPI Server & React WebUI ([`server.py`](../agent/r2g_agent/server.py), [`webui/src/App.tsx`](../webui/src/App.tsx)):** Serves 5 routes (`/`, `/chat`, `/jobs`, `/jobs/:id`, `/settings`) bound to `127.0.0.1:8770`, supporting chunked folder uploads (up to 400 files / 48 MB batches), live SSE tool cards, job retry/cancel, and process-group crash recovery across restarts (`Pipeline.recover()`).
- **MCP Server ([`mcp_server.py`](../agent/r2g_agent/mcp_server.py)):** Exposes the exact 21-tool `tools.REGISTRY` (`start_job`, `start_batch`, `wait_for_job`, `diagnose_failures`, `search_rtl`, `fetch_rtl`, `flow_params`, `dataset_info`, `check_environment`, etc.) over stdio so Claude Code, Cursor, or Cherry Studio drive the same deterministic pipeline.
- **Machine-Wide Concurrency & Housekeeping ([`pipeline.py`](../agent/r2g_agent/pipeline.py), `housekeeping.py`):** Enforces `workers` slots across CLI, WebUI, and MCP simultaneously via `fcntl` locks under `$R2G_HOME/slots/`, pauses new designs if free disk drops below `min_free_gb` (50 GB default), and prunes redundant ORFS/intermediate binaries on passed designs unless `keep_intermediate` is enabled.
- **Independent Verification & Validation (`tools/`):**
  - [`tools/verify_graph_dataset.py`](../tools/verify_graph_dataset.py): Zero-shared-code verifier that independently re-parses DEF/LEF/Liberty/SPEF and recomputes congestion with a radius-4 Gaussian kernel, checking topology, X feature derivation, Y/Y_raw parity, `graph_schema_version == 1`, and corpus-wide `graph_id` uniqueness.
  - [`tools/fix_orfs_failures.py`](../tools/fix_orfs_failures.py): Batch failure remediator handling memory inference (`SYNTH_MEMORY_MAX_BITS=131072`), IO-pin perimeter overflow, place-density overflow, PDN strap errors, missing includes, and timeouts, with a structural gate that rejects RTL edits hollowing out logic.
  - [`tools/run_v1_validation_registry.py`](../tools/run_v1_validation_registry.py): Executes 37 machine-bound `GC-*` gates across all four skills (`python3 tools/run_v1_validation_registry.py gates`).

---

# Part 3 — Chip-Design Use Cases & Platform Matrix

## 3.1 Use Case 1: Autonomous RTL-to-GDSII Implementation and Fmax Closure

- **Who uses it:** RTL / ASIC engineers turning a Verilog/SystemVerilog block (`uart_tx`, `alu8`, `counter8`, `picorv32`, SPI, AES) or natural-language hardware spec into tapeout-ready physical layouts.
- **How `r2g` handles it:**
  - Automatically sizes die geometry and clock targets using frozen per-platform empirical baselines ([`platforms.py`](../agent/r2g_agent/platforms.py#L53-L79)):
    - `nangate45` (45 nm): period tiers `0.5 / 1.0 / 1.6 / 3.0 ns`, `50%` utilization, `32 µm` PDN floor.
    - `sky130hd` (130 nm): period tiers `1.8 / 3.6 / 6.5 / 16.0 ns`, `50%` utilization, `32 µm` PDN floor.
    - `gf180` (180 nm): period tiers `2.2 / 5.0 / 9.0 / 16.0 ns`, `50%` utilization, `110 µm` PDN floor.
    - `asap7` (7 nm FinFET, conditional): period tiers `0.3 / 0.5 / 1.0 / 2.0 ns` (written in `ps`), `10 µm` PDN floor.
  - Enforces **both setup and hold timing closure** ([`signoff-contract.md`](../r2g-skills/signoff-loop/references/signoff-contract.md#L50-L66)) because hold violations break silicon at *every* clock frequency.
  - Finds peak achievable frequency automatically via `fmax_search.py --verify --ecp-refine` without manually sweeping dozens of full PnR runs.

## 3.2 Use Case 2: Self-Healing DRC, LVS, and Routing Congestion Repair

- **Real silicon bottlenecks solved automatically:**
  - **Antenna DRC Violations (`nangate45` / `sky130hd`):** Stock ORFS `nangate45` ships no antenna model; `eda-install` installs a matched `300:1` ratio model (`install_nangate45_antenna.sh`), and `fix_signoff.sh` walks a 3-rung repair ladder (`deck_driven_antenna_diode` → accumulated net diodes → `antenna_ratio_overconstrain` `10:1` router tech LEF from `1_synth.odb`), reaching dual-clean on 122 designs in the `nangate45` arm ([`signoff-fixing.md`](../r2g-skills/signoff-loop/references/signoff-fixing.md#L20-L29)).
  - **Routing Congestion Aborts (DRT Timeout / Exit 124):** `fix_signoff.sh --check route` applies `route_relief` (steps `CORE_UTILIZATION` down cleanly), which cleared 18 of 25 route-congestion failures in the `sky130hd` campaign ([`README.md`](../README.md#L510-L512)).
  - **SKY130 Port-to-Port Feedthrough LVS Failures:** `assign out = in` breaks SPICE top-level pin matching in Netgen LVS. Enabling `POST_GLOBAL_PLACE_TCL=.../buffer_port_feedthroughs.tcl` inserts real buffers transparently; `run_netgen_lvs.sh` also normalizes Magic's `X`-subcircuit antenna diodes to `D` devices (`pj=`).
  - **Frontend RTL Compatibility:** Automatically keeps `` `include ``d files as headers rather than compiling them twice, rewrites relative `$readmem` data paths, repairs async-load flops (`$_ALDFF*`) / `altera_attribute` (`STA-0171`), and elaborates SystemVerilog via `Yosys + Slang`.

## 3.3 Use Case 3: Hard Macro SRAMs and SoC-Scale Digital Flows

For larger CPUs and accelerators (`riscv32i`, `tinyRocket`, `swerv`, `bp_multi_top`, `Faraday RISC`, `BOOM`):
- **Hard SRAM Macro Flow (`fakeram45`):** Supports `ADDITIONAL_LEFS` / `ADDITIONAL_LIBS`, `GDS_ALLOW_EMPTY = fakeram.*`, `MACRO_PLACEMENT_TCL` (`find_macros` + `global_placement` + `macro_placement -halo {10 10}`), mandatory `override export CDL_FILE` (preventing ORFS platform config from overwriting macro subcircuits), and OpenROAD crash guards (`SKIP_CTS_REPAIR_TIMING=1`, `SKIP_LAST_GASP=1`, `LVS_TIMEOUT=7200`).
- **Behavioral SRAM Fallback:** When RTL references unmapped foundry SRAMs (e.g., `freepdk45_sram_*` `1w1r` dual-port memories), [`tools/gen_openram_behavioral_stubs.py`](../tools/gen_openram_behavioral_stubs.py) generates behavioral flop arrays; enabling `SYNTH_HIERARCHICAL=1` runs ABC per module so 87K-bit multi-SRAM SoCs synthesize in ~213 s instead of timing out ([`signoff-loop/SKILL.md`](../r2g-skills/signoff-loop/SKILL.md#L708-L758)).
- **>1M-Net Convergence Knobs:** `PLACE_FAST=1` prevents global-placement timing loops from spinning for hours; `ROUTE_FAST=1` caps global/detailed route iterations to produce a routable ODB cleanly.

## 3.4 Use Case 4: Leakage-Free AI-for-EDA ML Dataset Engineering

`r2g-skills` solves the biggest pain point in ML-for-chip-design: **obtaining physically signed-off, label-verified training data at scale without data leakage or silent parser corruption.**

- **Pre-Layout ML (GNNs on RTL/Netlists):** `rtl-acquire` produces `netlist_graph.pt` across thousands of deduplicated designs with aligned per-platform `cell_type_id` vocabularies.
- **Post-Layout Multi-Topology GNNs (`b`–`f`):** Predict **routing congestion**, **wirelength**, **per-cell path timing delay**, **PDNSim IR drop**, and **SPEF RC parasitics** (ground cap + net-pair coupling cap + intra-net pin-pair resistance) in `HeteroData` format with both normalized (`y`) and raw physical (`y_raw`) tensors.
- **Causal Stage Prediction (R2G2.0):** Train models to predict post-route timing, wirelength, congestion, and RC at `floorplan`, `placement`, `cts`, or `route` cutoffs using fixed canonical nodes and cryptographically checked non-leakage inputs.
- **Spatial CNN / Vision Transformers (GCell Rasters):** Train CircuitNet-style models on `cell_density`, `macro_region`, `rudy`, `pin_rudy`, and `pin_density` (from pre-route layouts only) to predict routed `congestion` and `ir_drop`.
- **Guarded Against Silent-Value Bugs:** Independent verifiers eliminate historical bugs caught in real runs (transposed `(y,x)` congestion grids, `RECT` patch metal inflating wirelength 100–400×, quoted `"pf"` units in SKY130 Liberty shrinking caps 1000×, gzipped `.lib.gz` failing silently on GF180, SPEF backslash-escaping drops, and DBU float rounding on GCell boundaries).

## 3.5 Use Case 5: Corpus-Scale RTL Mining and Batch Campaigns

- **Autonomous Sourcing:** `search_rtl` / `fetch_rtl` (in agent chat) or `rtl-acquire` (`run_expansion_round.py`) discovers open-source Verilog repositories, checks self-containment and `LICENSE`, screens out broken/incomplete cores, and lets you promote verified designs into full PnR batches.
- **Parallel Batch Execution:** Supports thousands of designs per job (`start_batch` / `r2g run --batch DIR` / `engineer_loop.py`), throttling `workers × cores_per_design` to match host threads, resuming interrupted runs automatically, and outputting downloadable `strict_clean` dataset packages.

## 3.6 Platform Support Matrix and Hard Rules

Verified against [`signoff-loop/SKILL.md`](../r2g-skills/signoff-loop/SKILL.md#L380-L415) and [`platform_capability.py`](../r2g-skills/signoff-loop/scripts/flow/platform_capability.py):

| Platform | Readiness Tier | KLayout DRC | KLayout LVS | Magic DRC | Netgen LVS | OpenRCX | Notes |
|---|---|---|---|---|---|---|---|
| **`nangate45`** | `strict_signoff_ready` | Yes | Yes | No | No | Yes | Requires `platform_rules` (`tools/install_nangate45_*`) |
| **`sky130hd`** | `strict_signoff_ready` | Yes | Yes | Yes | Yes | Yes | Default ORFS platform; Netgen is production LVS path |
| **`sky130hs`** | `strict_signoff_ready` | Yes (uses `sky130hd.lydrc`) | Yes | Yes | Yes | Yes | Requires `patch_sky130hs_lyt.py` + GDS canary |
| **`gf180`** | `strict_signoff_ready` | Yes (FEOL/BEOL/ant; excl. density) | No | No | Yes | Yes | Requires `gf180mcuC` PDK; unique top match required |
| **`ihp-sg13g2`** | `research_ready` | Yes | No | No | No | Yes | Ships no KLayout `.lylvs` deck |
| **`asap7`** | `conditional` | No | No | No | No | Yes | Refused (`exit 65`) unless Calibre + licence + official r1p7 DRC/LVS decks are present |

**Non-Negotiable Operating Rules ([`CLAUDE.md`](../CLAUDE.md#L152-L201), [`signoff-loop/SKILL.md`](../r2g-skills/signoff-loop/SKILL.md#L499-L514)):**
1. **Unique `DESIGN_NAME + FLOW_VARIANT`:** Never run two concurrent configs sharing the same project basename / `FLOW_VARIANT` within one `DESIGN_NAME` (container/workspace collisions).
2. **Minimum Placer Density Addon:** Never set `PLACE_DENSITY_LB_ADDON < 0.10` (irrecoverable Nesterov placement divergence).
3. **One Campaign at a Time & Core Budgeting:** Set `workers × cores_per_design ≈ nproc` (and never run multiple >100K-cell LVS jobs simultaneously).
4. **Never Skip or Fake a Stage:** Every completed, failed, or partial flow must be ingested (`ingest_run.py`) so `knowledge.sqlite` stays truthful; CDC, multi-clock, and DFT designs require manual escalation beyond the single-clock MVP flow.
5. **Filter Training Corpora on `dataset_tier`:** Only train production ML benchmarks on manifests reporting `status == "ok"`, `label_health` clean, and `dataset_tier == "strict_clean"` verified by `verify_graph_dataset.py` / `verify_images.py` / `validate_four_stage.py`.
