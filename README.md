# TEHM 课程实验 · 题目三

## 下载 20 个 RTL 设计

[直接下载 rtl-designs-20.tar.gz](https://raw.githubusercontent.com/ShenShan123/r2g-skills/course/tehm-rtl-repair/datasets/rtl-designs-20.tar.gz) · [SHA-256 校验文件](datasets/rtl-designs-20.tar.gz.sha256) · [设计清单](datasets/rtl-designs-20.json)

压缩包包含 20 个设计的 RTL 源码、必要依赖和许可证。直接下载后，在压缩包所在目录运行 `tar -xzf rtl-designs-20.tar.gz` 即可得到 `rtl-designs-20/`。

如需运行课程实验，克隆本分支。Git 会一并下载 `datasets/` 下的压缩包。

```bash
git clone --single-branch --branch course/tehm-rtl-repair https://github.com/ShenShan123/r2g-skills.git
cd r2g-skills
(cd datasets && sha256sum -c rtl-designs-20.tar.gz.sha256)
tar -xzf datasets/rtl-designs-20.tar.gz
```

安装 Icarus Verilog 后，运行 `python3 datasets/check_designs.py rtl-designs-20` 可逐个校验源文件并编译 20 个顶层模块。

## 启动实验

安装 Bash 和 Python 3.10+，在仓库根目录运行。

```bash
bash run.sh t3 smoke
bash run.sh t3 baseline --out baseline.json
bash run.sh t3 compare --impl ./my_method.py --out compare.json
```

样例预期返回 `P01 → E01`、`APPLICABLE`。形式 C 的 Python 模块从标准输入读入一条 JSON（`target` 和 `experience`），在标准输出返回 `{"provide": true, "reason": "说明理由"}`。固定 Top-1 的标签由评分器读取，筛选预算为 250 ms/例。

形式 B 在 Linux x86-64 上另外需要 Git、curl、tar、pip 和 Rust/Cargo。

```bash
bash memory/evaluation/course_t3/paper/setup.sh "$PWD/paper-work"
source memory/evaluation/course_t3/paper/env.sh "$PWD/paper-work"
bash run.sh t3 paper --upstream "$PWD/paper-work/rtl-repair" --out paper-smoke --case P01
bash run.sh t3 paper --upstream "$PWD/paper-work/rtl-repair" --out paper-results --jobs 3
```

## 教师实跑基线

TEHM 用来自 3 个来源设计的 11 条经验，向另 2 个独立设计的公开案例直接提供固定检索器返回的 Top-1。下表的分母是已有明确适用性标签的案例。

| 公开配对 | 有标签案例 | 正确提供 | 误提供 |
| --- | ---: | ---: | ---: |
| 同家族、跨设计 | 7 | 2/7 | 5/7 |
| 跨家族 | 4 | 0/4 | 4/4 |
| 合计 | 11 | **2/11** | **9/11** |

另有 1 个 `UNKNOWN` 边界案例，基线仍提供了经验，单列计数。12 个输入的 Top-1 检索实测合计 0.420 ms，测量范围为检索本身。可运行 `bash run.sh t3 baseline --out baseline.json`，再按案例 ID 核对本机结果。 [逐例基线结果 JSON](memory/evaluation/course_t3/teacher/baseline.json) · [教师功能验证记录](memory/evaluation/course_t3/teacher/verification_report.json)

形式 B 的 RTL-Repair 子集覆盖 3 个设计、15 个缺陷。教师实跑中，15/15 缺陷触发，11/15 的首补丁通过课程功能测试，4/15 无补丁，0 超时。 [RTL-Repair 逐例复现结果](memory/evaluation/course_t3/teacher/paper_subset.json)

## 数据来源

评分用的固定案例和验证记录位于 [course_t3](memory/evaluation/course_t3)，取自 RTL-Repair ASPLOS 2024 复现材料的 `71e1afc` 提交。经验库有 11 条，公开目标有 11 例，另有 1 个信息不足样例。[RTL-Repair 作者材料](https://github.com/ekiwi/rtl-repair/tree/71e1afc0b9a2327d008b46acd415cf3f0343a938)

20 个补充设计从课程本地 `RTL/RTL_testbench` 镜像中选取，来源包括 SkillSurf/systemverilog、libsv、libfpga、secworks/aes 和 secworks/chacha。[设计清单](datasets/rtl-designs-20.json) 列出上游提交、顶层模块及文件哈希。这批设计用于自选扩展实验，课程评分使用固定案例。
