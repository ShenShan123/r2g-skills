# AI for IC 第2题 · 子题三 · 形式 C
刘颖铖。改动仅在 memory/evaluation/course_t3/submission 内。未修改检索器、评分器、冻结数据。从仓库根目录进入 memory/evaluation/course_t3，下述命令在该目录执行。Python 3.12.16 标准库，无需模型 API 和仿真器。

## 复跑
首先执行 python submission/replay.py，自动配置 PYTHONPATH、核对冻结摘要和来源隔离、跑测试、样例、基线、关闭策略、家族对照和完整策略，覆盖本目录下 submission 中的结果。只重算表格用 python submission/replay.py --summary 。audit.csv 按策略列出逐例结果，时间单位 ns。compare.json 的 comparison 是主验收结果。sources.json 给出 11 张来源卡及证据索引。queries.json 是公开目标诊断。异常及耗时均由课程评分器判定。

在 Linux 或 Git Bash 单独运行官方命令（确保 python3 可用）
    bash run.sh t3 smoke
    bash run.sh t3 baseline --out baseline.json
    T3_MODE=off bash run.sh t3 compare --impl ./submission/my_method.py --out off.json
    T3_MODE=family bash run.sh t3 compare --impl ./submission/my_method.py --out family.json
    T3_MODE=full bash run.sh t3 compare --impl ./submission/my_method.py --out compare.json
    python submission/test_filter.py
最小输入示例（人工构造）
    echo '{"target":{"diagnostic":{"check":"wrong_output_value","selector_tests":["a==1","a==1"]}},"experience":{"mechanism":"duplicate_selection_key"}}' | python submission/my_method.py
默认 full，输出 provide=true 及重复谓词。等值异写用例以 expectedFailure 记录已知限制。off 仍启动进程，官方直接提供基线不启动进程。方法只读取标准输入和策略开关。教师留出集使用默认 full 即可。请在独立副本运行，以保留原计时。
基准 https://github.com/ShenShan123/r2g-skills/tree/course/tehm-rtl-repair
公开集对照结果见 compare.json。11 个有标签配对中，误提供 9 → 0，正确提供保持 2。另有 1 个未知输入，筛选后拒绝。仅评估经验提供决策。训练和推理均无需外部服务。
