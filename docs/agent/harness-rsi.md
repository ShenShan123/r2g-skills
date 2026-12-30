# R2G Harness 运行与自进化

本版将任务执行、修复建议和版本管理分开。普通任务沿用固定策略。只有运行方显式启用开发模式并提供相应授权，系统才会为新方案申请额外计算。研究模块随 Agent 分发，实验结果、站点配置和版图保存在运行方的工作区。

## 从哪里读代码

| 环节 | 主要入口 | 职责 |
|---|---|---|
| RTL 获取 | [平台与宏筛选](../../r2g-skills/rtl-acquire/scripts/common/acquire_filters.py)、[前端](../../agent/r2g_agent/frontend.py) | 核对宏单元与工艺视图，区分只有抽象视图和具备物理签核条件的设计 |
| 执行与恢复 | [Pipeline](../../agent/r2g_agent/pipeline.py)、[任务存储](../../agent/r2g_agent/jobs.py)、[资源检查](../../agent/r2g_agent/process_memory.py) | 控制设计和阶段预算，记录中断，阻止重启后重复领取同一结构修复机会 |
| 诊断与调度 | [诊断上下文](../../agent/r2g_agent/rsi_context.py)、[子智能体](../../agent/r2g_agent/subagents.py)、[工具](../../agent/r2g_agent/tools.py) | 根据已有证据分配诊断任务，同一轮对话共享调用预算。联合诊断依赖同时提供时序与 DRC 指标 |
| 签核与回退 | [修复入口](../../r2g-skills/signoff-loop/scripts/flow/fix_signoff.sh)、[时序检查](../../r2g-skills/signoff-loop/scripts/reports/check_timing.py) | 绑定有效的运行目录，核对报告和单位，重跑失败时还原配置、时钟约束、报告与活动版图指针 |
| 自动试用与撤回 | [运行时](../../agent/r2g_agent/harness_runtime50.py)、[版本管理](../../agent/r2g_agent/harness_admin50.py)、[单项修改](../../agent/r2g_agent/harness_assets74.py) | 用已登记的设计家族验证受限修改，区分候选、已启用版本和撤回记录 |
| 结构修复 | [结构入口](../../agent/r2g_agent/harness_structural55.py)、[控制器](../../agent/r2g_agent/harness_control70.py) | 在相同约束下比较授权的结构实现，记录等价检查、实际动作和命令成本 |

文件名中的数字标记该模块引入时的开发轮次。同一条任务只调用适用的模块。

## 先检查现有状态

安装 Agent 后可通过以下命令查看帮助和本机版本。读取状态不会启动 EDA，也不会创建新的版本库。

```bash
r2g rsi --help
r2g rsi status
r2g rsi catalog --help
r2g rsi withdraw --help
```

`catalog` 从授权的本地 RTL 建立来源和家族清单。撤回时使用 `status` 返回的完整作用域、版本和代次，避免迟到的请求误撤其他版本。撤回保留历史证据及已经发生的费用。

## 运行开关

| 配置 | 默认行为 | 启用条件或影响 |
|---|---|---|
| `R2G_RSI_MODE` | `off` | `observe` 记录观察。使用 `auto` 需提供 `R2G_RSI_FAMILIES` 和正数的 `R2G_RSI_BUDGET_S`。开发任务应使用独立的 `R2G_RSI_HOME` |
| `R2G_STRUCTURAL_MODE` | `off` | 支持 `shadow`、`apply`。需显式指定动作和预算，控制器另需绑定配置摘要、状态路径和批次。与自动学习共用时需匹配授权范围 |
| `R2G_DIAG_TURN_LIMIT` | 未设置额外的整轮上限 | 非负整数。零表示本轮不再调用诊断子模型，仍可读取本地证据 |
| `R2G_PROCESS_RSS_MIB` | 关闭 | 设置单进程常驻内存的采样阈值。它不能当作整棵进程树的峰值内存 |
| `R2G_CTS_HOLD_RECOVERY`、`R2G_MACRO_ROUTE_RECOVERY` | 关闭 | 各自设为 `1` 才考虑相应的受限重试。仍需匹配失败原因、平台和剩余预算 |
| `R2G_CALIBRE_MAX_JOBS` | 由调用方安排并发 | 正整数可启用本机共享限制。未设置、空值和零不加进程上限，授权检查仍然生效 |

启用观察、试用或结构修复前应核对计算节点和工具链。现有物理验证主要针对 ASAP7 单时钟、无硬宏设计。ASAP7 抽象宏缺少 GDS 时只能保留实现结果。GF180 的宏绑定还要核对工艺角、电压、金属选项及库文件。

## 哪些结果可以算作收益

四类受控修改包括 `SKILL.md` 的诊断提示、`recipe.json` 的触发条件、`critical.tcl` 的受限脚本和 `schedule.json` 的专家次序。修改被加载、实际执行了不同动作、签核结果改善是三个独立事件。运行方应分别核对。

- `dual_clean` 只表示 DRC 和 LVS 均干净。完整收敛还需在同一版图上核验提取后 setup、hold 和其他保护条件。数据集发布另有自己的检查。
- 两侧执行了相同动作时，耗时波动不能归因于学习。取得部分改善、提前停止、执行失败和完整收敛应分别记录。费用包含已付的探索、失败、重试及验证。
- 回滚会保留修复日志和被拒分支。若看到 `.rv_rollback_pending` 并且快照不完整，先保留现场，核实原始报告和约束。旧版中断的回滚可能缺少新版的 `inventory.json`，此时程序会停止。

## 在干净检出上验证

在仓库根目录使用已安装项目依赖及 pytest 的 Python 运行。各 Skill 测试独立收集，图数据相关测试另需图处理环境。

```bash
python -m pytest -q agent/tests
python -m pytest -q r2g-skills/rtl-acquire/tests
python -m pytest -q r2g-skills/signoff-loop/tests
python -m pytest -q tests
```

下载的 Agent 安装包提供运行时和 CLI。仓库中的 `tools/rsi_*.py` 提供可选的开发辅助工具。本地模型适配器另需相应的 Python 版本、PyTorch、Transformers 和本地模型。早期物理实验依赖固定版本的站点执行器、开发归档或 `experiments/`，这些文件不随仓库发布。缺少它们时可以复核已有观察记录，不能据此启动对应的物理重跑。历史验证器会校验源码摘要，复核旧记录时应使用当时的版本。
