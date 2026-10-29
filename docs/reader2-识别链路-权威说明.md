# reader2 识别链路 · 权威说明

> ⚠ **2026-10-29 路径变更**：本文写的 `reader2/xxx.py` 已并入
> `booksync/core/infrastructure/recognizer/engine/xxx.py`。
> **文件名不变、行号不变**，只有 import 从 `from reader2 import ...` 改成了包内相对导入。
> 读本文时按这个映射换路径即可。引擎逻辑一行未改，并已验证基线一致
> （`1处理.jpg`：31 条 / 28 正确）。


> **本文的唯一依据是 `reader2/` 源码 + `reader2/out/` 实际产物 + `data/truth/` 真值文件。**
> 不引用任何其他文档，也不假设你读过任何其他文档 —— 每条"字段含义"都能在代码里指到行。
>
> 核对日期：2026-10-19　　核对方式：逐函数通读 + 产物交叉验证 + **在 GPU venv 上实跑对比实验**
> **做过什么**：`tools/probe_zoom.py` 三组缩放实测（见 P1）、源码定位 det/rec 的缩放与裁剪位置。
> **没做什么**：没有重跑完整管线（会覆盖 `reader2/out/` 的既有缓存）。

---

## 一、它到底做什么

**输入**：一张书架照片（整个画面只装 1~2 格，条码必须入画）。
**输出**：一个 JSON —— 这一格上有哪些书、每本的索书号、每本书名、以及"哪几条不可信"。

它**不做**分类、不做切书、不做整本书的识别。它只做一件事：**把书脊上的字读出来，并按横向位置配成"一本书一条记录"。**

判断逻辑（对错架、该归哪一格）完全不在这个模块里 —— 这个模块只负责"这一格有什么"。

---

## 二、四张图

### 图 1 · 架构：三段 + 两个数据结构

![架构图](diagrams/fig1-architecture.png)

整条链路只有**两个**跨模块的数据结构：`Bands`（两条带的 y 范围）和 `List[Hit]`（文本块）。
除此以外全靠文件交接（缓存 json / result.json）。**这意味着任何一段都可以单独替换。**

### 图 2 · 端到端：11 步、3 个出口

![流程图](diagrams/fig2-flow.png)

三个出口里有两个是硬中止（读不到图 / 定位不出带），一个软跳过（无真值 → `eval = null`）。
**没有降级路径**：定位失败不会退回"用默认 y 范围试试"，直接退出并提示手工 `--label/--spine`。

### 图 3 · 一条带内部：为什么转 90°，以及 x / y / h 从哪来

![坐标图](diagrams/fig3-band-coords.png)

### 图 4 · 输出字段地图

![字段图](diagrams/fig4-output.png)

---

## 三、数据契约

### 3.1 `Bands` —— 定位层的唯一产出（`locate.py:29-41`）

| 字段 | 含义 | 可信度说明 |
|---|---|---|
| `top` | 上层板 y | **可能静默为 0**（见 F2） |
| `bottom` | 下层板 y | 优先由条码锚定 |
| `height` | `bottom - top` | 派生值 |
| `label` | 书标带 `top+0.755h ~ top+0.945h` | 比例是全项目唯一人工标定值 |
| `spine` | 书脊带 `top ~ top+0.755h` | 同上 |
| `source` | `"barcode"` / `"score"` | **唯一的可信度信号** |

### 3.2 `Hit` —— 识别层的唯一结构（`scan.py:33-51`）

| 字段 | 含义 | 谁在用 |
|---|---|---|
| `x` | 该书在原图上的横向位置 | 聚类、配对、挂书名、画 overlay —— 全都靠它 |
| `y` | 文字块在带内的纵向位置 | **无人使用**（见 F4） |
| `text` | OCR 原样字符串（未 normalize） | 全部下游 |
| `score` | OCR 置信度 | 投票、排序 —— **不是正确率** |
| `h` | 旋转后行高 ÷ zoom ＝ 原文字号 | 书名结构（挑最大字） |
| `variant` | `orig` / `clahe` / `crop` | 投票时数"被几路读到" |
| `seg` | 段号 | **无人使用**，第三路恒为 -1 |

### 3.3 `records[i]` —— 交付物（`build.py:129-157`）

| 字段 | 含义 | 使用时注意 |
|---|---|---|
| `index` | 1..n，按 x 排序 | 人看的，**别当 ID** |
| `kind` | `pair` / `cls_only` | `cls_only` = 缺种次号 |
| `x` | 该书中心 `(cls_at+cutter_at)/2` | 唯一定位锚点 |
| `call_no` | `"J652/X506"` | 缺一半时只有前半 |
| `complete` | bool | `false` ⇒ 一定不完整 |
| `cls` / `cutter` | 拆开两段 | 纠错会就地改这两个 |
| `cls_at` / `cutter_at` | 两段各自的原始 x | 画 overlay、查错位 |
| `cls_score` / `cutter_score` | 各自置信度 | **只能互比，不能当阈值** |
| `cls_alts` / `cutter_alts` | 候选读法 | 非空 ⇒ 有歧义 |
| `flags` | 健康状态列表 | 见 3.4 |
| `title_text` | 结构化书名（已剔出版社/作者） | 可能为空 |
| `title_raw` | `[[x, score, text, h], …]` | **证据链**：书名从哪几块拼的 |
| `title_concat` | 未筛选的整串 | 与 `title_text` 对照 |

### 3.4 `flags` 字典

| flag | 含义 | 该做什么 |
|---|---|---|
| `CLS_ONLY` | 只有分类号 | 不完整，需补 |
| `CUTTER_LEAD_GUESSED` | 种次号首字母是猜的 | 看 `cutter_alts` |
| `CLS_LEAD_ASSUMED` | 分类号首字母被切，按主类补 | 本面范围固定，通常可信 |
| `CLS_LETTER_ASSUMED` | 类号内数字被读成字母 | 有候选，等单调性裁决 |
| `MONO_FIXED` | 单调性纠错改过 | 唯一方案，较可信 |
| `MONO_AMBIG` | 破坏单调但多解 | **只标记没改**，需人工 |
| `DUP_ALIGNED` | 复本对齐改过 | 可信 |
| `DUP_CUTTER_ALIGNED` | 种次号按未配对读数反推 | 可信 |

### 3.5 `result.json` 顶层

| 字段 | 说明 |
|---|---|
| `image` / `bands` / `cell_codes` / `pairing` | 溯源与自证 |
| `records` | 唯一交付物 |
| `unmatched_cutter` | 落单种次号 —— **每一条都可能是漏检** |
| `spine_only` | 挂不上记录的书名文字 —— 书名侧漏检证据 |
| `label_other` | 认不出的书标块（≤8 字符）—— "整块被丢"的现场 |
| `eval` | 无真值时 `null` |

---

## 四、十二条实现事实

每条都是"代码就是这么写的"，不是"设计意图"。**常见误解**一栏写的是"如果按直觉理解会栽在哪"。

### 定位

**F1　"一张图只处理一格"是意图，代码不保证上下层板相邻。**
`locate.py:136`：`ups = [c for c in cands if 0.30*H <= bottom - c[0] <= 0.95*H]`，再取分数最高。
0.95H 的窗口足够跨过**两层**层板，代码里没有任何"必须相邻"的校验。
加上 `locate.py:123` 的 `barcode_ys()` 返回**全图所有条码**（含邻格），下层板锚点也是"离任一条码最近"。
→ 照片里出现 3 层时有概率把两格并成一格。
*常见误解*：以为"一格一张图"是硬约束，所以不用防。

**F2　上层板找不到时会静默变成 `top = 0`。**
`locate.py:137`：`top = max(ups, key=...)[0] if ups else 0`。
`top=0` 时 `top >= bottom` 不成立 → 照样返回一个"看起来正常"的 `Bands`，`source` 仍是 `score` 或 `barcode`。
`run_all.py:167-168` 只在**返回 None** 时中止 —— 上层板缺失永远返回不了 None。
→ 「自动定位层板失败」这条判定**在当前输出里完全不可见**。
*常见误解*：以为"没定位到就会报错"。

**F3　没有"本格编号"这个字段。**
`read_cell_codes()` 只返回**全部读到的码**（`scan.py:403-427`），不做取舍。
真正取"最后一个"的是 `report.py:100` 的 `cell_of()`：`codes[-1]`。
`run_all.py` 写进 result.json 的 `cell_codes` 是**裸列表**，实测 `["34B-5-1","34B-5-2"]`。
而且 `scan.py:412` 是"先原朝向、读不到再读旋转朝向"—— 走到旋转分支时，"从上往下扫"变成"从左往右扫"，
`codes[-1]` 的物理含义消失。
*常见误解*：以为 JSON 里已经有了可信的格号。

### 识别

**F4　`y` 是零影响字段。**
`build.py:177` 写进 `title_raw` 的是 `(x, score, text, h)` —— **没有 y**。
`build.py:169` 与 `title.py:90` 都按 **x** 排序。
全仓 `h.y` 只出现在 `scan.py:217`（赋值）、`run_all.py:59`、`prefetch.py:50`（写缓存）。
*常见误解*：以为书名各段的顺序有 y 兜底 —— 没有。同一本书两块文字若 x 接近、OCR 给了相反顺序，拼接顺序就可能是反的，**没有机制能发现**。

**F5　第三路仲裁最多触发 2 次，不是 1 次。**
`scan_cached()` 是**一条带调一次**（`run_all.py:175` 书标带、`:179` 书脊带），`third_pass` 在它内部（`run_all.py:93`）。
两条带各自都可能产生 disputes → 单张图上限是 **8 次单图 predict + 最多 2 次批量**（每批 ≤12 窗）。
*常见误解*：以为第三路只跑一次，所以书脊带很便宜。

**F6　投票键是 `(被几路读到, 最高置信度)`，不是"三选二"。**
`scan.py:262-266`：`key = (n_var, max(h.score))`。
orig=A、clahe=B、crop=B 时 B 有 2 票 → 确实像三选二；
但三路给出三种不同文本时各 1 票 → 退化成"谁分高谁赢"。**第三路通常赢，但不是规则上必赢。**

### 装配

**F7　一条带合并两次；书脊带刻意保留双读。**
`scan.py:342` 即使只有一路也调 `merge_variants_all([per[v]])`（=按 x 聚类去重），`run_all.py:88` 再跨路合并一次。
而 `build.py:163-169` 的书脊 Hit 是**按 variant 分组、各自 dedup 后再并集** —— 故意的：
`腰故` / `腰鼓` 两种读法都留着，因为书名评估用"子串"口径，宁多勿漏。
*常见误解*：以为书脊文字去重过、不会出现同一位置两种读法。

### 配置与工具链

**F8　`config.BAND_LABEL / BAND_SPINE` 常规运行不生效。**
`run_all.py:162` 先取 config 默认，但**只要没给 `--label/--spine` 就必定被自动定位覆盖**（`:163-171`）；定位失败直接 `SystemExit`。
→ 这两个常数是死的。改了不起作用。

**F9　`prefetch.py` 写的缓存，`run_all` 一个也读不到。**
写：`{stem}_{带}_{y0}-{y1}_seg{N}_{model}_scan.json`（`prefetch.py:96/117`）
读：`{stem}_{带}_{y0}-{y1}_seg{N}_{model}_{variant}_scan.json`（`run_all.py:80`）
差一个 `_{variant}` 后缀。`reader2/out/` 里两种命名同时存在，可自查。
另外 prefetch 只跑 `orig`（不跑 CLAHE），也不写 `h` / `variant` → 就算读到了书名结构化也会退化。
**结论：批量预扫目前完全无效，`run_all` 仍重跑全部 OCR。**

**F10　`report.py` 的缓存回退路径也断了。**
`:66` 找 `{stem}_{带}_{y0}-{y1}_scan.json`（无 seg/model/variant）→ 只对早期旧缓存有效。
好在 `:76` 有 `result.json` 优先分支，跑过 `run_all` 之后仍可用。

### 纠错与产出

**F11　两个 `sort_key` 都用 `int` 比类号，方向会反。**
`correct.py:29`（含种次号）与 `report.py:41`（只含分类号）。
中图法是**层次十进制**：`J722` 属于 J7，`J80` 属于 J8，正确顺序是 `J722.5 < J80`；
但 `int("722") > int("80")` → 判成 `J722.5 > J80`，**方向完全反了**。
`correct.apply()` 拿它做"恢复单调"的裁决 → 会"越纠越错"，且不报错。
（真值序列上 `int` 比较报 3 处违例，逐位比较只剩 1 处 —— 2/3 是假违例。）

**F12　`overlay.jpg` 是调试图，不是给人看的报告图。**
`run_all.py:42-55`：只有绿线（分类号 x）、橙线（种次号 x）、红色序号；`cv2.putText` **不支持中文**。
要做"给馆员看的复核图"，这张得重画。

---

## 五、环境与参数

### P0　怎么跑（环境已在本机，不要重装）

| | 路径 |
|---|---|
| GPU venv | `C:\Users\li119\.workbuddy\binaries\python\envs\paddle-gpu\Scripts\python.exe` |
| CPU venv | `C:\Users\li119\.workbuddy\binaries\python\envs\default\Scripts\python.exe` |
| 模型缓存 | `C:\Users\li119\.paddlex\official_models\`（PP-OCRv6_medium_det / _rec、PP-LCNet_x1_0_textline_ori） |

```
<paddle-gpu>/python.exe reader2/run_all.py data/book/1.jpg
```

装了什么：paddleocr 3.7.0 + paddlepaddle 3.3.1（GPU 版）/ zxing-cpp / opencv。
**两个 venv 分开装是刻意的**（GPU 版绝不与 torch 环境混装）。

> 用默认的 `python` 或 `versions/3.13.12` 会报 `No module named 'paddleocr'` —— 那是因为没激活 venv，
> 不代表机器上没装。

### P1　`LABEL_ZOOM=2.0`：det 被压回 4000，rec 仍是 2×（已实测 + 源码确认）

送进 OCR 的是旋转后按 zoom 放大的图（书标带段宽 2492，zoom=2 → 长边 4984）。
PaddleOCR 内部是两段，结果**一半被抵消、一半生效**：

| 阶段 | 实际发生 | 依据 |
|---|---|---|
| det（找框） | 长边 > 4000 → 压回 4000，即真正只在 **1.605×** 上做 | `paddlex/.../text_detection/processors.py: resize_image_type0`，`limit_type="max"` |
| rec（认字） | 从**原始输入图**按框裁剪 → 拿到的**是 2× 的裁图** | `paddlex/inference/pipelines/ocr/pipeline.py:411` `CropByPolys(doc_preprocessor_images[idx], …)` |

实测（`tools/probe_zoom.py`，medium 模型，同一段三种送入方式）：

| 段 | 1.0× | 1.605× | 2.0× |
|---|---|---|---|
| 1.jpg label seg0 | 57 块 | 53 | 53 |
| 1.jpg label seg1 | 68 | 67 | 69 |
| 1处理.jpg label seg0 | 47 | 45 | 45 |

**2.0× 相对 1.0× 是"换了一批"，不是单向变差**：少 7~11 块、多 3~10 块。
少掉的基本是 `G` / `中` / `A` / `3` / `20` 这类碎片；多出来的是 `中国文` / `H90` / `1-101-425` 这类更完整的串
—— 也就是**细碎块被合并了**。

结论（三条，直接影响实验设计）：

1. **不能说"zoom 被抵消"**。准确说法是：**det 分辨率封顶在 4000，rec 分辨率随 zoom 线性上升。**
2. 所以"再放大"不会让 det 更准，只会让 rec 更清楚；**而 det 的检出块数在 1.0× 时反而最多**。
3. 要做"单个书标放大 5.5×"的实验，**必须先把 `DET_LIMIT` 提到 6000+**，否则放大只在 rec 侧生效，
   det 依旧在 4000 上做 —— 那时测出来的不是"5.5× 的效果"。

### P2　参数与当前取值

| 参数 | 值 | 作用 | 改了会怎样 |
|---|---|---|---|
| `NSEG` | 2 | 水平分段数 | ↑ 段多 → OCR 次数线性增加，但长边变短、有效放大更足 |
| `OVERLAP` | 180 | 段间重叠 | 太小会把书切断（吃掉首字） |
| `DET_LIMIT` | 4000 | 检测长边上限 | 小于旋转后长边就会内部缩放，**悄悄抵消 zoom** |
| `LABEL_ZOOM` | 2.0 | 书标带放大 | 见 P1 |
| `SPINE_ZOOM` | 1.0 | 书脊带放大 | 旋转后长边 2492 < 4000，不缩放 |
| `VOTES` | `["orig","clahe"]` | 跑几路 | 每加一路 = 每条带多 2 次 OCR |
| `VOTE_X` | 3.0 | 跨路认同一行的容差 | 必须 < 书内相邻块间距（实测 4~5px） |
| `DEDUP_X` | 4 | 去重容差 | 大于 VOTE_X，所以合并后还会再去一次重 |
| `ATTACH_MAX` | 70 | 书名挂到记录的最大 x 距离 | 太小 → 书名大量进 `spine_only` |

---

## 六、下游该怎么用这份输出

**判定只需要三步：**

1. 看 `bands.source`：`=score` 说明下层板没被条码锚住 → 整格结果降一档可信度。
2. 看 `flags` 里有没有 `amber`（不完整/猜的）或 `MONO_AMBIG`（多解未改）。
3. 最后才看 `call_no`。

**三条禁令：**

- **不要**拿 `cls_score` 当阈值。它是 OCR 对"字形"的自信，不是对"索书号正确"的自信 —— 实测读不出字的裁图也能给 1.00。
- **不要**把 `index` 当书籍 ID。它只是"按 x 排的第几个"，重扫一次就会变。
- **不要**假设 `records` 的条数 = 这一格的书数。漏检的书**既不在 `records`、也不在 `unmatched_cutter`**，它直接消失 —— 只能靠 `label_other` / `spine_only` 间接发现。

---

## 七、下一步（按证据强度排序，不含工期）

1. **补"本格编号"字段**（F3）。它是全部判定（红/黄/绿、needs_review）的入口，现在靠 `codes[-1]` 猜。
   改法：让 `locate_bands` 顺带返回"锚住下层板的那个码"。
2. **给 `Bands` 加 `confident` / `why`**（F2）。`top=0` 的静默降级必须变成显式失败。
3. **修缓存命名**（F9）。不修，700 格批量的计划会在第一步被 OCR 时间卡死。
4. **把 `sort_key` 收敛成一份、改成逐位比较**（F11）。这是唯一一处"越修越错"的风险。
5. **放大实验要先改 `DET_LIMIT`**（P1）。当前 det 封顶 4000，任何 >1.6× 的放大只在 rec 侧生效。
   实验顺序：先 `--det-limit 6000` 跑一遍真值格，确认 det 侧有没有收益，再决定 zoom 要不要加大。
6. **单独估书脊带的第三路成本**（F5）。书脊带分歧最多，它才是第三路的主要开销。
7. **用真值而不是块数来评 zoom**（P1）。块数少不等于更差（碎片被合并了），
   唯一有效的口径是 `score.py` 的"索书号完全正确数"。目前只有 1.jpg 一格有真值。

前三条都是一行级改动。

---

## 附录：代码索引

| 环节 | 文件:行 | 函数 | 一句话 |
|---|---|---|---|
| 编排 | `run_all.py:122` | `main()` | 全流程 |
| 读图 | `scan.py:54` | `load_image()` | 中文路径兜底 + 转正 |
| 转正 | `locate.py:95` | `orient()` | 层板信号强的一侧 |
| 读码 | `scan.py:380` | `read_cell_codes()` | 7 横带 × 2 朝向 |
| 定位 | `locate.py:114` | `locate_bands()` | 层板 + 条码锚点 |
| 分段 | `scan.py:167` | `segment_bounds()` | x 方向切段 |
| 增强 | `scan.py:180` | `enhance_clahe()` | LAB 的 L 通道 |
| 单段识别 | `scan.py:193` | `scan_segment()` | 切→转 90°→缩放→CLAHE→OCR→反推 |
| 投票 | `scan.py:223` | `merge_variants_all()` | 锚点聚类 + 按票数 |
| 仲裁 | `scan.py:293` | `third_pass()` | 裁窗 ×3 重读 |
| 扫带 | `scan.py:328` | `scan_band()` | 段 × 路 两层循环 |
| 带缓存 | `run_all.py:70` | `scan_cached()` | 分路落盘 + 仲裁 |
| 去重 | `scan.py:347` | `dedup()` | 按 x 相邻保留高分 |
| 装配 | `build.py:115` | `build_records()` | 配对 + 挂载 + 书名 |
| 配对 | `build.py:65` | `pair_tokens()` | 两列 DP 单调对齐 |
| 书名 | `title.py:50` | `extract_title()` | 剔出版社/作者行 |
| 纠错 | `correct.py:70` | `apply()` | 单调性（唯一方案才动手） |
| 评估 | `rules.py:193` | `counters()` | 多重集交集 |

*图由 `tools/gen_reader2_diagrams.py` 生成（SVG 源 + 2× PNG）。改图请改脚本重跑，不要手改 PNG。*
