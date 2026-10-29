# YOLO 书脊分割实验 · 交接给训练的人

> 2026-10-29 建立。**目标不是"训一个 YOLO 玩"，是替换掉 `reader2/locate.py` 那一步。**
> 前情：现方案靠几何找层板 → 定书标带的 y 范围（`bands.label`）→ 沿 x 分段。
> 这一步实测不稳（找不到上层板会静默用 `y=0`；带范围偏一点读数就大变）。
> **用 YOLO 的 mask 直接给出每本书的 x 边界，就不用再猜带了。**

## 一、现在的结论（别重复踩）

| 问题 | 答案 | 证据 |
|---|---|---|
| YOLO 能不能把密集书脊分开？ | **能** | 学长权重（yolo11n-seg, 50e@640）在最挤的一段出 **12 个 mask，人眼数也是 12 本**，边界贴到书脊弧度 |
| 我的模型为什么不行？ | **参数错了** | 我用了 `imgsz=1024`，但数据 75% 是 640×640。等于放大再学，显存顶满、连续 OOM 两次，边界还更糊 |
| 分割对了读数就准吗？ | **不是** | 学长那套分割 12/12 完美，逐本 OCR 只有 **62.5%**（20/32）；reader2 根本不分割、整带读，**87.5%**（28/32） |
| 差在哪？ | **错误的独立性** | reader2 同一本书被 3 个不同分段覆盖 → 3 次独立读数；逐本方案三路只是换增强，裁剪框是同一份，切掉首字母就三路一起错 |

**当前最好的一版**：`imgsz=640 batch=8`，跑到 epoch 5 时 **Box mAP50 = 0.933**（同一份数据，1024 那版最高只有 0.919）。

## 二、你要做的事（按顺序）

1. 装环境、拿数据（见下）
2. **训完 50 轮**，拿到 `best.pt`
3. 在 `data/book/1处理.jpg` 上验证分割（目标：出 32±1 个 mask）
4. 跑逐本 OCR，看能不能超过 53.1%
5. 结果回报：mAP50、mask 数、一字不差的本数

## 三、环境

```bash
pip install ultralytics opencv-python numpy requests
# OCR 单独（跟 ultralytics 分开装，paddle 和 torch 混装会互相踩）
pip install paddleocr paddlepaddle-gpu   # CPU 版就写 paddlepaddle
```

实测：RTX 4060 Laptop 8GB + torch 2.6.0+cu124 + ultralytics 8.4.153。

## 四、数据（628 MB，别从 git 拉，拉不下来）

来源：**Roboflow Universe**，CC BY 4.0，7063 张原图，单类 `book-spine`，126221 个实例。

```
workspace : book-detection
project   : book-spine-detection-p2
version   : 1（原始 7063 张；version 2 是它加了 3 倍增强的 18052 张，不要，我们自己增强更可控）
format    : yolov11
```

**方式 A（推荐，队友自己下）**：去 `app.roboflow.com` 免费注册，Settings → API Keys 拿 **Private API Key**
（⚠ 是那个**不带 `rf_` 前缀**的 20 位串；`rf_xxx` 是 Publishable Key，下数据集会报 "does not exist"）。

```bash
python yolo/fetch_roboflow.py \
  --workspace book-detection --project book-spine-detection-p2 \
  --version 1 --format yolov11 --out _archive/datasets/rf_spine_v1 \
  --threads 12 --seg-mb 8
```

key 放在 `D:/Projects/BookSync/.workbuddy/roboflow_key.txt`（一行，纯 key）。
这个脚本会 302 跟到 `storage.googleapis.com` 的签名 URL，**直连 GCS 比走代理快一倍**，8MB 分段 12 线程约 450 KB/s，全程 20 分钟左右。

**方式 B**：找主人要压缩包（628 MB），解压到 `_archive/datasets/rf_spine_v1/`。

解压后结构应该是：
```
_archive/datasets/rf_spine_v1/
  data.yaml  train/{images,labels}  valid/{images,labels}  test/{images,labels}
```
**⚠ `data.yaml` 里 Roboflow 写的是 `../train/images`，解压后会指向不存在的目录，必须改成：**
```yaml
path: <绝对路径>/rf_spine_v1
train: train/images
val: valid/images
test: test/images
```

## 五、训练

```bash
# 8GB 显存（我这台的配置，已验证能跑）
python yolo/train.py --data _archive/datasets/rf_spine_v1/data.yaml \
  --model yolo11s-seg.pt --imgsz 640 --batch 8 --epochs 50 \
  --workers 4 --patience 15 --name rf_s640_e50

# 12GB+ 显存可以加大 batch / 换大模型，但 imgsz 别超 768
#   （数据 75% 是 640×640，再高就是纯上采样，白烧显存）
```

实测速度：640/batch8 约 **3.4 分钟/轮**，50 轮 ~2.8 小时。
`best.pt` 每轮更新，可以随时抽出来评估，不用等跑完。

**首次训练会卡 10 分钟**：ultralytics 要下 `Arial.ttf`（755KB）和 `yolo26n.pt`（5.3MB，AMP 检查用），都走 GitHub 原站。下过就缓存。

## 六、验证分割（这是第一道关）

```bash
# 只看检出数量和相邻框重叠，不跑 OCR，几秒出结果
python yolo/eval_on_ours.py \
  --weights runs/segment/rf_s640_e50/weights/best.pt \
  --imgsz 640 --conf 0.25 \
  --images "data/book/1处理.jpg" "data/book/3处理.jpg" --save-overlay
```

**判据看两个数**（不要看 mAP，它不代表边界准）：

| 指标 | 合格线 | 说明 |
|---|---|---|
| `n_boxes` | **32 ± 1** | `1处理.jpg` 真值 32 本 |
| 人眼看叠加图 | 每本书一个框，**没有框跨 2 本** | 这个最准，mAP 高但框跨本的模型不能用 |

参考基线：学长 `best_senior.pt` 在最挤的一段出 12 个 mask（人眼 12 本），边界贴合 = 合格。

## 七、验证读数（第二道关）

分两个进程跑，因为 YOLO 要 torch、OCR 要 paddle，两个装一起会打架：

```bash
# 第 1 步：YOLO 负责「每本书的边界在哪」，把每本裁出来存盘（default venv，几秒）
python yolo/yolo_pipeline.py --image "data/book/1处理.jpg" \
  --weights runs/segment/rf_s640_e50/weights/best.pt \
  --conf 0.25 --imgsz 640 --dedupe 0.7 --dump-dir _archive/yolo/dump

# 第 2 步：OCR 三路投票（paddle-gpu venv，32 本约 22 秒）
python yolo/ocr_vote.py --dir _archive/yolo/dump/1处理 --truth
```

**当前成绩：53.1%（17/32）**，比 reader2 的 87.5% 低。别以为这是终点，看下面「下一步」。

## 八、九个已经踩过的坑（每条都花过时间）

1. **Roboflow key 有两把**，都 `rf_` 开头：`rf_<workspaceId>` 是 Publishable（只能推理），Private 是**不带前缀的 20 位**。
2. **API 参数名是 `api_key`**，用 `?key=` 会报 "This method requires your API key"。
3. **下载链接 15 分钟过期**，过期后分段请求返回 **HTTP 400**（不是 403），必须重签。
4. **`export.size` 是 MiB 不是字节**，直接 `*1024*1024` 会多算 30MB，最后一段 Range 越界报 **416**。正解：`HEAD` 拿 `Content-Length`。
5. **别用 `urllib` 走代理**，本机 TLS 握手必超时（`_ssl.c:1015`）。用 `requests`。
6. **`imgsz` 必须 640**。1024 会 OOM（8GB 上 batch 3 都顶不住），而且更差。
7. **裁图纵向只取书脊底部 20%**。整条书脊裁下来，转 90° 后字高只有 **15px**（书脊才 127px 宽），OCR 读不出；底部 20% ≈ 486px，放大到宽 1600 后字高约 45px，才到 reader2 那一档。
8. **mask 去重用「x 区间重合度」> 0.7，不能用「中心距离」**。用中心距会把复本误合（《走进艺术》真值就是两本），正确率从 62.5% 掉到 37.5%。
9. **`dedupe` 的排序按置信度，但有时"半本书"的置信度比整本高** —— 如果发现某本只读到半截、或者重复，检查这里。

## 九、下一步（按收益排序）

### 1. 跨本单调性纠错（收益最大，未做）
现在的失分大头不是"分不清边界"，是"读错字"：
```
J652/X506 → J852/X506      (J 读成 8)
J705.1/H904 → J705.1/L904  (H 读成 L)
J722.8/L291-2 → J722.5/L291-2 (8 读成 5)
```
这些**三路一致地错**，靠投票救不回来。reader2 的 `correct.py` 用另一套信息救：索书号在架上是单调递增的
（"这本夹在 J722.4 和 J722.6 之间，它不可能是 J043"）。把那段逻辑搬过来，按 x 顺序做序列裁决。

规则源码在 `_archive/snapshots/reader2_improved_20260927/`（`rules.py` / `correct.py`），**是冻结参考实现，只读不改**。

### 2. 三路投票加「裁剪抖动」
现在的三路是「原样 / CLAHE / 放大」，**裁剪框是同一份**，所以"切掉首字母"三路同时发生 → 投了个寂寞。
应该让三路的横向/纵向余量各差 ±8%，让错误独立，投票才有意义。

### 3. 提高召回
`J657.32/M549` 这类是整本漏检。`conf` 从 0.25 降到 0.15 试试，漏检的代价比多检大。

### 4. （可选）用高分辨率子集重训
数据里约 15% 是 2048×1536 / 4K。如果 640 训完边界仍不够，可以只挑这批 @1024 再训一版对比。

## 十、文件说明

| 文件 | 作用 |
|---|---|
| `fetch_roboflow.py` | 下数据集（分片并发 + 自动续签 + 断点续传） |
| `convert.py` | LabelMe / COCO → YOLO-seg 格式（本次没用上，数据集已经是 YOLO 格式；以后换数据集要用） |
| `train.py` | 训练入口，参数按 8GB 调好，`--auto-fetch` 从 hf-mirror 拉权重 |
| `eval_on_ours.py` | 在 `data/book/*` 上评估：框数 / 2D 重叠 / x 交叠比 / IoU |
| `yolo_pipeline.py` | **YOLO 定边界 → 裁单本**（`--dump-dir` 只裁不读） |
| `ocr_vote.py` | 读裁图，三路投票出索书号，可对真值算分 |

数据/权重/产物都不进 git：`_archive/datasets/`（1.9G）、`_archive/yolo/runs/`（570M）、`_archive/yolo/dump/`。
