# TEHM 课程实验 · 题目三

## 启动实验

安装 Bash 和 Python 3.10+，在仓库根目录运行。

```bash
bash run.sh t3 smoke
bash run.sh t3 baseline --out baseline.json
bash run.sh t3 compare --impl ./my_method.py --out compare.json
```

样例预期返回 `P01 → E01`、`APPLICABLE`。形式 C 的 Python 模块从标准输入读入一条 JSON（`target` 和 `experience`），在标准输出返回 `{"provide": true, "reason": "说明理由"}`。固定 Top-1 的标签由评分器读取，筛选预算为 250 ms/例。教师实跑结果在 [teacher/baseline.json](memory/evaluation/course_t3/teacher/baseline.json)。

形式 B 在 Linux x86-64 上另外需要 Git、curl、tar、pip 和 Rust/Cargo。

```bash
bash memory/evaluation/course_t3/paper/setup.sh "$PWD/paper-work"
source memory/evaluation/course_t3/paper/env.sh "$PWD/paper-work"
bash run.sh t3 paper --upstream "$PWD/paper-work/rtl-repair" --out paper-smoke --case P01
bash run.sh t3 paper --upstream "$PWD/paper-work/rtl-repair" --out paper-results --jobs 3
```

## 数据来源

评分用的固定案例和验证记录位于 [course_t3](memory/evaluation/course_t3)，取自 RTL-Repair ASPLOS 2024 复现材料的 `71e1afc` 提交。经验库有 11 条，公开目标有 11 例，另有 1 个信息不足样例。[RTL-Repair 作者材料](https://github.com/ekiwi/rtl-repair/tree/71e1afc0b9a2327d008b46acd415cf3f0343a938)

[20 个补充 RTL 设计](datasets/rtl-designs-20.tar.gz) 从课程本地 `RTL/RTL_testbench` 镜像中选取，来源包括 SkillSurf/systemverilog、libsv、libfpga、secworks/aes 和 secworks/chacha。发布包保留原始 RTL、必要依赖和许可证；[清单](datasets/rtl-designs-20.json) 列出各设计的上游提交、顶层模块及文件哈希。这批设计用于自选扩展实验，课程评分使用固定案例。

安装 Icarus Verilog 后，可核对并编译全部补充设计。

```bash
(cd datasets && sha256sum -c rtl-designs-20.tar.gz.sha256)
tar -xzf datasets/rtl-designs-20.tar.gz
python3 datasets/check_designs.py rtl-designs-20
```
