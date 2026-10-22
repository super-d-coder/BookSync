# BookSync · 怎么跑起来

> 三个命令：装依赖 → 初始化 → 起服务。demo 三步：手机页选图 → 上传看结果 → 管理端归位。

## 0. 环境

- Python ≥ 3.9（本仓库在 macOS / Python 3.9 上验证过；原开发机是 Windows + GPU venv，均可）
- 识别引擎两种模式（环境变量 `BOOKSYNC_ENGINE=auto|real|mock`，默认 auto）：
  - **real**：本机装得上 `paddleocr` 时自动启用，真跑 reader2（单格 8~16 秒 GPU / 约 1 分钟 CPU）
  - **mock**：装不上 PaddleOCR 时的退路（任务书 §四 授权）。识别结果为真值派生的固定数据，
    **条码解码/检验/判定/标记图/闭环仍是真实链路**，engine.version 会标 `mock-truth-34B-5-2`

## 1. 装依赖

```bash
python3 -m venv .venv
.venv/bin/pip install fastapi "uvicorn[standard]" pillow python-multipart \
    python-calamine opencv-python-headless numpy pytest "zxing-cpp==2.1.0"
# 想用真引擎再加（较大）：
.venv/bin/pip install paddlepaddle paddleocr
```

## 2. 初始化（幂等，可重复跑）

```bash
.venv/bin/python server/seed.py
# 输出：cells: 48 格（34B）· cell_ranges: 48 行 · anomaly 台账 · 首轮巡查 open
# 可选：--catalog 导入 I 类在馆清单 33547 行（注意：不含 34 架，34B 的书查不到是正常的）
```

## 3. 起服务（一条命令）

```bash
.venv/bin/python -m uvicorn server.main:app --host 0.0.0.0 --port 8000
```

验证：

```bash
curl -F "image=@data/book/1处理.jpg" localhost:8000/api/v1/captures
# 应返回 status=ok、cell_id=34B-5-2、items 32 条、overlay_url
```

## 4. demo 三步

1. **手机页** `http://<本机IP>:8000/app/m.html`（或 Chrome 手机模拟）：
   选一张单格照片 → 拖裁剪框framing一格 → 「上传识别」→ 看中文标记图 + 逐本列表；
2. **点某一本** → 看证据放大图 → 四个按钮（对 / 错 / 读不出 / 已归位）；
3. **管理端** `http://<本机IP>:8000/app/pc.html`：
   汇总卡片（已扫格/总格、覆盖率、错架、待确认）+ 处置清单 → 点一条 → 标「已归位」→ 数字减 1。

## 5. 测试与回归

```bash
.venv/bin/python -m pytest tests/           # sort_key 等
.venv/bin/python reader2/run_all.py data/book/1.jpg   # 真引擎（需 paddleocr）
.venv/bin/python reader2/score.py 1 1处理              # 对真值评分（需先 run_all）
```

## 6. 常见问题

- `No module named 'paddleocr'`：没装或没激活 venv；不装也能跑（mock 模式）。
- 打回不是报错：`status=rejected` + 原因（多码/码太小/没码），按提示重拍，或勾「强制继续」。
- 判定口径：**只报 ok / suspect，不判 misplaced**（第一版设计如此，红灯数量不是 KPI）。
