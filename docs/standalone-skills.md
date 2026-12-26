# 单独下载和安装 R2G Skills

只想找 RTL 时，下载 **`r2g-rtl-acquire.zip`** 即可。用 Bash 和 Python 3.10+ 就能搜索 GitHub、筛选本地代码，无需克隆整个 R2G 仓库、启动 Agent 服务、配置模型密钥或安装 EDA 工具。

## 选哪个包

| 下载文件 | 单独使用时能做什么 | 完整流程还需要什么 |
| --- | --- | --- |
| `r2g-rtl-acquire.zip` | 自动搜索、关键词搜索、候选仓库清单、本地 RTL 行数和 testbench 等初筛 | 精确的 cell 和 macro 数量需要用 ORFS 和 `signoff-loop` 综合。生成图还需 `def-graph` 和图环境 |
| `r2g-eda-install.zip` | 检查环境、预览安装计划、准备平台检查脚本 | 执行安装还需对应的 Linux 环境、磁盘和下载权限。ZIP 不含 EDA 工具或完整 PDK |
| `r2g-signoff-loop.zip` | 读取签核报告、诊断违例、匹配修复配方 | 实际布局布线、重跑签核需要 ORFS、平台文件和相应的检查工具与许可 |
| `r2g-def-graph.zip` | 检查设计输入和签核状态，使用已有后端产物提取数据 | 完整提取需设计文件、OpenROAD 及 `SKILL.md` 列出的 Python 环境 |

## 从 ZIP 开始

- 使用带有此功能的 R2G Web UI 时，打开 **设置 → 单独下载技能**。每个按钮下载一个 ZIP。将鼠标停在按钮上可查看 SHA-256。
- 也可以在 [GitHub Releases](https://github.com/ShenShan123/r2g-skills/releases) 中选择带有独立附件的版本，下载目标 ZIP 和对应的 `.zip.sha256`。旧版本可能没有这些附件。
- 已有别人提供的 ZIP 时可直接解压。包内有使用说明、许可证和独立安装器。只想运行脚本时，可以跳过安装。

以下示例适用于 Linux，命令从下载目录开始执行。如果同时下载了校验文件，先运行 `sha256sum -c r2g-rtl-acquire.zip.sha256`，确认结果为 `OK`。

```bash
unzip r2g-rtl-acquire.zip
cd r2g-rtl-acquire
bash install.sh --codex --user
```

在 Claude Code 中使用时，最后一条命令换成 `bash install.sh --user`。仅在一个项目中使用时，把 `--user` 换成 `--project /path/to/project`。安装后新开一个会话。默认复制安装，可移走解压目录。选择 `--link` 时请保留解压目录。

升级时在新包里运行相同命令并加上 `--force`，它会替换所选技能的目录。请把自己的配置和数据保存在技能目录外。卸载时在解压目录运行相同命令并加上 `--uninstall`，单个 ZIP 的安装器只会处理包内这一项。

## 试一次 RTL 搜索

在解压出的 `r2g-rtl-acquire/` 目录运行下面的命令。搜索需要网络，GitHub 限流时可以设置环境变量 `GITHUB_TOKEN`。

```bash
export R2G_ACQUIRE_ROOT="$HOME/.r2g/rtl-acquire"
mkdir -p "$R2G_ACQUIRE_ROOT"
python3 rtl-acquire/scripts/acquire/discover_repo_manifest_candidates.py \
  --keyword uart --backend github --min-stars 1 --per-query-limit 5 \
  --out-csv "$R2G_ACQUIRE_ROOT/uart.csv" --out-md "$R2G_ACQUIRE_ROOT/uart.md"
```

不指定电路类型时，去掉 `--keyword uart`，脚本会合并 GitHub 上 Verilog 和 SystemVerilog 两类仓库的结果。也可以直接用 `--min-rtl-loc 100 --testbench required` 替换关键词参数，按文件清单预筛。需要自动批量下载和综合时，在 `search_and_expand_until_target.py` 中显式使用 `--auto-discover`。

先看 `uart.md` 中的 `backend_failures`。如果大于 0，先排查网络或限流。`uart.csv` 给出候选仓库，实际设计还要检查源码和依赖。搜索不会自动克隆仓库或执行综合。

完整 R2G 的「找设计」页面可以留空关键词，点击「自动搜索」。默认勾选「只显示可用设计」，每批依次下载并检查最多 3 个仓库，点「继续检查」可检查下一批。取消勾选可以先看候选仓库，按需查看设计。直接输入仓库地址会下载并检查该仓库。网页只列出通过源码检查的设计，综合结果和准确的 cell、macro 数量仍需后续验证。

没有匹配项的新副本会清理。换条件搜索不会清掉已保存的仓库。展开「已下载的仓库」可以重新查看或删除整份本地源码。删除不影响已有任务记录和生成的数据集，重新运行时可能需要再次下载。任务使用中或存在本地改动的仓库会保留。

已有本地代码时，把每个仓库放在同一个父目录下，将下面的路径换成该父目录。此例只保留至少 50 行 RTL 且检测到 testbench 的候选设计。testbench 检测依据源码特征，仍需仿真验证可用性。

```bash
python3 rtl-acquire/scripts/acquire/discover_download_candidates.py \
  --downloads-root /path/to/repositories --no-sync-upstream \
  --min-rtl-loc 50 --testbench required \
  --out-csv "$R2G_ACQUIRE_ROOT/designs.csv" \
  --scan-state-json "$R2G_ACQUIRE_ROOT/scan.json"
```

## 已有完整仓库

从仓库根目录运行。根目录的 `install.sh` 安装完整服务，子目录中的 `r2g-skills/install.sh` 负责技能安装。完整仓库中省略 `--skill` 默认处理全部四项，卸载时也一样。

```bash
bash r2g-skills/install.sh --list
bash r2g-skills/install.sh --codex --user --skill rtl-acquire
bash r2g-skills/install.sh --project /path/to/project --skill rtl-acquire,def-graph
bash r2g-skills/install.sh --codex --user --uninstall --skill rtl-acquire
```

多选也可重复写 `--skill`。用户级目录默认为 `~/.codex/skills` 或 `~/.claude/skills`，Codex 支持 `CODEX_HOME`。项目级目录分别为 `.agents/skills` 和 `.claude/skills`。

## 维护和发布

从 Git 工作区运行 `python3 tools/package_skills.py` 生成四个包。加上 `--skill rtl-acquire` 可只重建这一项。默认写到 `dist/skills/`，可通过 `--output-dir` 改变输出位置。预览包会读取当前已跟踪脚本和文档的修改，补充明确列出的平台支持文件。知识库种子来自 Git 快照，本地配置、实验目录和运行中的数据库不进入包。

Web 服务只从默认输出目录读取预构建包。通过 `GET /api/skills` 获取列表，使用 `GET /api/skills/rtl-acquire/download` 下载。缺少文件时先重建并刷新设置页。校验不匹配时下载会返回 HTTP 409。

对已包含这项功能的版本，使用 `python3 tools/package_skills.py --committed` 从 HEAD 构建。完整服务安装器在 Git 工作区中也会尝试这一步。手动运行 [Standalone R2G skills](../.github/workflows/skill-packages.yml) 只生成测试产物。发布带有该工作流的新 GitHub Release 后，工作流在测试通过后上传四个独立 ZIP 和校验文件，不覆盖已有同名附件。

```bash
python3 -m unittest discover -s tests -p 'test_skill*.py' -v
(cd dist/skills && sha256sum -c *.sha256)
```
