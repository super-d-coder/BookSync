# 进度 · Claude

> 每阶段三行：做了什么 / 跑了什么命令 / 下一步。

## 2026-10-22 · 任务 C：统一 sort_key（逐位比较）
- 做了：`rules.py` 新增唯一 `sort_key`（中图法逐位比较 + 符号序 + 种次号后缀 + 剥册次），`correct.py`/`report.py` 删掉各自的 int 版改为 import；新增 `tests/test_sort_key.py`（7 个指定断言 + 9 个回归 + 真值单调性）。
- 跑了：`.venv/bin/python -m pytest tests/test_sort_key.py` → 16 passed。真值序列违例恰 1 处（J80/R571 → J8/Y764，真实错架）。
- 下一步：任务 A 后端骨架 + seed。注：本机（macOS）无 paddle 环境、`reader2/out/` 缓存未入库，score.py 回归暂无法跑，见交付说明。

## 2026-10-22 · 任务 A+B+E：后端闭环 + 中文标记图 + 前端
- 做了：`server/`（FastAPI+SQLite 全套接口、检验判据、格内单调性判定、actions 追加式）、`seed.py`（34B 48 格 + 2 个 gap 异常格台账，幂等）、`reader2/overlay.py`（PIL 中文标记图）、`web/`（m.html 手机页 + pc.html 管理端 + 独立裁剪模块）、引擎 real/mock 双模式（本机装上了 CPU 版 paddleocr + zxing-cpp，条码检验是真实解码）。另修 F9 prefetch 缓存命名。
- 跑了：任务 A 的 4 条验收 curl 全过（1处理.jpg → ok / 34B-5-2 / 32 条 / 25绿7黄；重拍 current 取后一次；归位后 open 7→6；stats 1/48）；标记图肉眼核对中文与红黄位置正常。
- 下一步：CPU 真跑 reader2 验证 score ≥ 28/32（进行中），然后演示验收 + 交付说明；任务 D（识别重构）视回归基线情况决定做多少。

