# BookSync · 怎么跑起来

> 三步：装依赖 → 初始化 → 起服务。演示动线：手机拍 → 自动进详情页 → 逐本核查 → 看板看汇总与流水。

## 0. 环境

- Python ≥ 3.9。**本机（Windows + RTX 4060）用现成的 GPU venv**：
  `C:\Users\li119\.workbuddy\binaries\python\envs\paddle-gpu\Scripts\python.exe`
  （已装 paddlepaddle-gpu 3.3.1 / paddleocr 3.7.0 / fastapi / uvicorn / python-multipart / python-calamine / zxing-cpp）
- 识别引擎两种模式（环境变量 `BOOKSYNC_ENGINE=auto|real|mock`，默认 auto）：
  - **real**：装得上 `paddleocr` 就自动启用，真跑 reader2（本机实测 **单格 8~12 秒**）
  - **mock**：装不上时的退路。**识别结果由真值派生**，只保证链路可跑，不能当识别成绩

## 1. 装依赖（换机器时）

```bash
python -m venv .venv
.venv/Scripts/pip install fastapi "uvicorn[standard]" pillow python-multipart \
    python-calamine opencv-python-headless numpy pytest "zxing-cpp==2.1.0"
# 想用真引擎再加：paddlepaddle-gpu（或 CPU 版 paddlepaddle）+ paddleocr
```

## 2. 初始化（幂等，可重复跑）

```bash
PY="C:/Users/li119/.workbuddy/binaries/python/envs/paddle-gpu/Scripts/python.exe"
"$PY" server/seed.py                    # 48 格 + 48 条区间 + 异常台账 + 首轮巡查
"$PY" server/seed.py --catalog-truth    # 可选：导人工复核的 J 类真值当临时书目库（仅 34B-5-2 一格）
"$PY" server/seed.py --catalog          # 可选：导馆方 I 类 33547 行（不含 34 架，34B 的书查不到属正常）
```

只有 `cells / cell_ranges / cell_ranges_anomaly / rounds / catalog` 会被写；
**拍摄数据（captures / items / actions）不会被清**。

## 3. 起服务（一条命令）

```bash
"$PY" -m uvicorn server.main:app --host 0.0.0.0 --port 8000
```

> `--host 0.0.0.0` 手机才连得上；只想本机看用 `127.0.0.1`。

验证：

```bash
curl -F "image=@data/book/1处理.jpg" localhost:8000/api/v1/captures
# 应返回 status=ok、cell_id=34B-5-2、items 31 条、overlay_url
```

## 4. 三个页面

| 页面 | 地址 | 干什么 |
|---|---|---|
| 现场拍摄 | `/app/m.html` | 选图 → 拖框裁一格 → 上传。**上传成功自动跳到详情页** |
| 识别详情 | `/app/c.html?capture=<id>` | **可刷新、可收藏、可分享**。左标记图 / 右逐本列表：证据缩略图、黄色原因、四个按钮都在行内 |
| 看板 | `/app/pc.html` | 汇总卡 + 拍摄记录（可点回详情）+ 待确认清单 + 处置流水（可撤销） |

详情页键盘：`j/k` 移动、`1` 确认、`2` 改索书号、`3` 错架、`4` 读不出、`5` 归位、空格看大图。

**颜色 = 流程状态**（不是引擎判定）：
绿=已归档（引擎判正常 / 人工确认 / 人工修正）· 黄=待处理 · 红=错架待归位 · 灰=已归位。
四种人工动作：确认无误（归档）· 修正索书号（书在本格但机器读错，改值入库并归档）·
标记错架（系统回「应归哪一格」）· 读不出（仍待处理）。

## 5. 测试与回归

```bash
"$PY" -m pytest tests/                                  # sort_key 等 16 条
"$PY" reader2/run_all.py data/book/1处理.jpg             # 真引擎（走缓存约 8 秒）
"$PY" reader2/score.py 1处理                             # 对真值评分（需先 run_all）
```

## 6. 常见问题

- `No module named 'paddleocr'`：没装或没激活 venv；不装也能跑（mock 模式）。
- 打回不是报错：`status=rejected` + 原因（多码/码太小/没码），按提示重拍，或勾「强制继续」。
- 判定口径：**只报 ok / suspect，不判 misplaced**（第一版设计如此，红灯数量不是 KPI）。
- 想清空重测：删 `server/data/app.db` 后重跑 `seed.py`；`server/storage/` 下是拍摄图片，可整夹移走。
