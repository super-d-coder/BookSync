# 纠错工具 fixkit 设计 v1（OCR 结果 → agent 可用的干净索书号清单）

> 2026-10-15 起草。定位：把 reader2 现有纠错链沉淀成**独立、可被 agent 调用的工具**，
> 并为「馆方库最近邻纠错」和「agent 语义裁决」预留接口。
> 本文档即本阶段（10 月上旬）的方案产出物，后续实现按 §5 的四天计划执行。

---

## 1. 输入是什么：一张图的 OCR 输出结构（现行管线，reader2/）

OCR 引擎（PaddleOCR PP-OCRv5）的**原始输出只有三样东西**：
每条文本行的 `text`（识别文字）、`score`（行级置信度 0~1）、`poly`（四边形框坐标）。
**引擎不输出任何"结构"**——哪本书、哪个是分类号、复本关系、排列顺序，
全部是 reader2 用几何规则 + 中图法先验装配出来的。分层如下：

```
图片 (4624×3468)
 ├─ 层板条码  zxing-cpp → cell_codes: ["34B-5-2"]        ← 确定性，无纠错需求
 ├─ 自动定位  locate.py → 书标带 y∈[1822,2250]，书脊带 y∈[122,1822]
 ├─ OCR 扫带  裁带→切段→逆时针转90°→PaddleOCR→坐标反推
 │            原始块 = Hit{x, y, text, score, seg, h(行高=字号), variant(orig/clahe/crop)}
 ├─ 多路投票  orig + CLAHE 两路合并，分歧处裁窗放大第三路仲裁（3选2）
 ├─ 装配      classify_hits → 分类号/种次号/其它 三类 token
 │            → DP 两列单调对齐配对（pair / cls_only / unmatched_cutter）
 └─ 纠错链    correct.py：单调性（唯一替换才动手）+ 复本对齐 + 种次号反推
              ↓
        out/<图名>_result.json
```

### result.json 的记录结构（纠错工具的标准输入）

```jsonc
{
  "cell_codes": ["34B-5-2"],          // 格位，馆方库交叉验证的钥匙
  "records": [                        // 每本书一条，按 x（从左到右）排序
    {
      "index": 1,
      "kind": "pair",                 // pair=完整索书号；cls_only=只读到分类号
      "x": 58.5,                      // 该书在原图上的横向位置
      "call_no": "J652/X506",         // 索书号 = 分类号/种次号
      "complete": true,
      "cls": "J652", "cutter": "X506",
      "cls_alts": [], "cutter_alts": [],   // 首字符歧义候选（如 0→ODQ）
      "cls_score": 0.98, "cutter_score": 1.0,
      "flags": ["DUP_ALIGNED"],       // 已做的纠错 / 可疑标记（MONO_AMBIG 等）
      "title_text": "让人怀念的日文歌曲",     // 书脊带结构化书名（弱关联）
      "title_raw": [[x, score, text, 行高], ...]
    }, ...
  ],
  "unmatched_cutter": [ ... ],        // 没配上台的种次号（缺口台账，纠错线索）
  "spine_only": [ ... ],              // 没挂上书的书脊文字
  "label_other": [ ... ]
}
```

失败形态（纠错的对象）：**形近误读**——`L→1`、`Z→2`、`R→服`、`8↔6`、`O→0`；
两路一致读错的（如 `J80/B571` 真值 `R571`）规则纠不动，是 L2/L3 的目标。
红线不变：**本地 OCR 的错是"可纠正的形近错"，VL 的错是"不可知是否编造"**——工具永远不许生成图中没有依据的字符。

## 2. 纠错的三层模型

| 层 | 谁来做 | 依据 | 动手条件 | 现状 |
|---|---|---|---|---|
| **L1 规则纠错** | 纯代码 | 单调性（架上面索书号递增）、复本成对、中图法字符位约束（种次号首字符必为字母）、形近混淆表 | 替换方案**唯一**才动手；否则仅标 `MONO_AMBIG` | ✅ correct.py 已实现，本工具直接复用 |
| **L2 馆方库最近邻** | 纯代码 | 馆方 Excel（题名↔索书号↔架位号↔条码号）。读错的索书号与库中真实条目编辑距离 ≤1 且**唯一**命中 | 唯一最近邻才替换；0 或 ≥2 命中转 suspect | 🚧 待 J 类库（现有库是 I 类，先打通接口） |
| **L3 agent 裁决** | LLM/agent | 拿到 suspect 清单 + 书名 + 馆方库查询结果 + 格位上下文，做最终判断 | 输出必须带 evidence；无证据只能维持"存疑" | 🚧 本设计的新增部分 |

L3 的关键约束：agent **不是**拿到原始 OCR 重新读（那会引入编造），而是拿到
"已被 L1/L2 处理过的存疑项 + 各候选读法 + 可查库的工具"，做**选择题而非填空题**。

## 3. 工具接口（打包为 agent 工具的契约）

```python
# reader2/fixkit.py —— 纯函数、无副作用、幂等，输入输出均为可 JSON 序列化的 dict

def fix_cell(ocr_result: dict,            # run_all.py 的 result.json（或其中 records）
             main_class: str = "J",       # 本面主类字母（面级先验）
             library = None,              # 馆方库句柄（可 None → 跳过 L2）
             ) -> dict:
    """返回：
    {
      "records":  [...],   # 修正后的记录（每条新增 fix_log 字段）
      "fixes":    [{index, field, old, new, rule, evidence, confidence}, ...],
      "suspect":  [{index, call_no, reason, options: [...], title_text}, ...],
      "stats":    {n_total, n_fixed_l1, n_fixed_l2, n_suspect}
    }
    """
```

agent 侧配套三个细粒度工具（供 L3 查证用，避免 agent 凭记忆回答）：

```python
def query_library(title: str = "", call_no: str = "") -> list      # 题名/索书号 双向查馆方库
def get_cell_context(cell_id: str) -> dict                          # 该格应有的索书号序列（库侧）
def compare_pair(a: str, b: str) -> dict                            # 两条读数是否形近/编辑距离
```

工程红线：
1. **审计**：每处修改必须留下 `fixes` 日志（旧值/新值/依据/规则名），可整体回滚；
2. **保守**：L1/L2 拿不准一律进 `suspect`，绝不猜；L3 无证据也只能标黄转人工；
3. **离线可测**：`reader2/out/*.json` 现成结果即测试夹具（fixture），开发全程**不依赖 GPU/OCR**，
   跑一遍测试秒级完成。

## 4. 打包形态（两条路，先 2 后 1）

1. **MCP server**（FastMCP，几十行）：暴露 `fix_cell / query_library / get_cell_context`，
   任何支持 MCP 的 agent（Claude、ZCode 等）直接挂载 —— 最终交付形态；
2. **Function-calling JSON Schema**：把上述函数签名转成 OpenAI/Anthropic tools 格式 +
   一段给 agent 的 system prompt 说明（何时调、如何解读 suspect）—— 先用它做 demo。

## 5. 实施计划（4 天，AI 辅助开发）

| 天 | 产出 | 验收 |
|---|---|---|
| D1 | `fixkit.py` 骨架：schema + 包装 correct.py 三段纠错 + 以 `out/*.json` 为夹具的回放测试 | 5 格回放，修正数与现行 run_all 一致 |
| D2 | `library.py`：I 类 Excel 加载 + 索书号最近邻查询（编辑距离≤1 唯一命中才替换）| 对比表：纠错前 → +L1 → +L2 的命中率 |
| D3 | MCP/function-tool 打包 + agent system prompt + 端到端 demo（agent 处理一张 result.json，输出干净清单+suspect 说明）| demo 可现场演示 |
| D4 | 汇报材料：架构图、对比数字、demo 录屏、下一步（J 类库接入、常驻服务化）| 周报/汇报页 |

## 6. 与主线的关系

- reader2/run_all.py 的纠错链**原样保留**，fixkit 是它的超集包装（先拆出、后增强）；
- HANDOVER §2 的方向 2（单调性 v2）与方向 3（馆方库）由本工具的 L2 直接承接；
- 向馆方索取 J 类导出是 L2 生效的前置条件 —— **需要尽早发函/发消息**。
