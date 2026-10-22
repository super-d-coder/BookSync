# 进度 · Claude

> 每阶段三行：做了什么 / 跑了什么命令 / 下一步。

## 2026-10-22 · 任务 C：统一 sort_key（逐位比较）
- 做了：`rules.py` 新增唯一 `sort_key`（中图法逐位比较 + 符号序 + 种次号后缀 + 剥册次），`correct.py`/`report.py` 删掉各自的 int 版改为 import；新增 `tests/test_sort_key.py`（7 个指定断言 + 9 个回归 + 真值单调性）。
- 跑了：`.venv/bin/python -m pytest tests/test_sort_key.py` → 16 passed。真值序列违例恰 1 处（J80/R571 → J8/Y764，真实错架）。
- 下一步：任务 A 后端骨架 + seed。注：本机（macOS）无 paddle 环境、`reader2/out/` 缓存未入库，score.py 回归暂无法跑，见交付说明。
