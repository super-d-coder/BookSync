# -*- coding: utf-8 -*-
"""生成 reader2 识别链路的 4 张图（SVG），供无头浏览器渲染成 PNG。

为什么用手写 SVG 而不是 ASCII / mermaid：
  图标需要精确控制「框大小 / 中文换行 / 箭头落点」，mermaid 排出来不可控；
  SVG 是矢量，放大不糊，可直接嵌进文档，也能 2x 渲染成 PNG。

运行：
    python tools/gen_reader2_diagrams.py
"""
import html
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "diagrams"
OUT.mkdir(parents=True, exist_ok=True)

INK = "#16202c"
MUT = "#5a6b7d"
FAINT = "#8896a6"
EDGE = "#cbd5e1"
PANEL = "#f7f9fb"
FONT = "'Microsoft YaHei','PingFang SC','Segoe UI',sans-serif"
MONO = "'Cascadia Mono','Consolas','Menlo',monospace"

# key -> (主色, 浅底)
C = {
    "blue":   ("#2563eb", "#eef4ff"),
    "teal":   ("#0f766e", "#e9f8f5"),
    "violet": ("#6d28d9", "#f3eeff"),
    "amber":  ("#b45309", "#fff6e8"),
    "slate":  ("#475569", "#f2f5f8"),
    "rose":   ("#be123c", "#fff1f3"),
    "grey":   ("#94a3b8", "#f1f5f9"),
}


def e(s):
    return html.escape(str(s), quote=True)


class Fig:
    def __init__(self, w, h, title, subtitle=""):
        self.w, self.h = w, h
        self.els = []
        self.title = title
        self.subtitle = subtitle
        self.markers = {}

    # ---------- 基础图元 ----------
    def raw(self, s):
        self.els.append(s)

    def _marker(self, color):
        if color not in self.markers:
            mid = f"a{len(self.markers)}"
            self.markers[color] = mid
        return self.markers[color]

    def rect(self, x, y, w, h, fill="#fff", stroke=EDGE, r=10, sw=1.4, dash=None, op=1):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.raw(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" '
                 f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d} opacity="{op}"/>')

    def text(self, x, y, s, size=14, weight="normal", fill=INK, anchor="start",
             family=FONT, op=1, mono=False):
        s = str(s).replace("**", "")
        self.raw(f'<text x="{x}" y="{y}" font-family="{MONO if mono else family}" '
                 f'font-size="{size}" font-weight="{weight}" fill="{fill}" '
                 f'text-anchor="{anchor}" opacity="{op}">{e(s)}</text>')

    def line(self, x1, y1, x2, y2, color=EDGE, sw=1.4, dash=None):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.raw(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" '
                 f'stroke-width="{sw}"{d} stroke-linecap="round"/>')

    def arrow(self, x1, y1, x2, y2, color="#94a3b8", sw=2.0, dash=None, label=None,
              lx=None, ly=None, lsize=12.5, lanchor="start", lfill=None):
        mid = self._marker(color)
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.raw(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" '
                 f'stroke-width="{sw}"{d} stroke-linecap="round" marker-end="url(#{mid})"/>')
        if label:
            self.text(lx if lx is not None else (x1 + x2) / 2,
                      ly if ly is not None else (y1 + y2) / 2 - 7,
                      label, size=lsize, fill=lfill or FAINT, anchor=lanchor)

    def elbow(self, pts, color="#94a3b8", sw=2.0, dash=None, r=12):
        mid = self._marker(color)
        d = f' stroke-dasharray="{dash}"' if dash else ""
        seg = []
        for i, (x, y) in enumerate(pts):
            if i == 0:
                seg.append(f"M{x},{y}")
                continue
            px, py = pts[i - 1]
            if i < len(pts) - 1:
                # 圆角拐弯
                if px == x:
                    seg.append(f"L{x},{y - (r if y > py else -r)}")
                    ny = pts[i + 1][1]
                    sx = 1 if pts[i + 1][0] > x else -1
                    seg.append(f"Q{x},{y} {x + sx * r},{y}")
                else:
                    seg.append(f"L{x - (r if x > px else -r)},{y}")
                    nx = pts[i + 1][0]
                    sy = 1 if pts[i + 1][1] > y else -1
                    seg.append(f"Q{x},{y} {x},{y + sy * r}")
            else:
                seg.append(f"L{x},{y}")
        self.raw(f'<path d="{" ".join(seg)}" fill="none" stroke="{color}" '
                 f'stroke-width="{sw}"{d} stroke-linecap="round" marker-end="url(#{mid})"/>')

    def chip(self, x, y, s, key="grey", size=11.5, padx=8, h=20, w=None):
        col, bg = C[key]
        tw = w or (len(s) * size * 0.86 + padx * 2)
        self.rect(x, y, tw, h, fill=bg, stroke=col, r=6, sw=1.0)
        self.text(x + tw / 2, y + h / 2 + size * 0.36, s, size=size, fill=col, anchor="middle")
        return tw

    def box(self, x, y, w, h, title, lines=(), key="slate", badge=None,
            ts=16, ls=13, lh=19, title_mono=False, dash=None, fill=None, sw=1.4):
        col, soft = C[key]
        self.rect(x, y, w, h, fill=fill or soft, stroke=col, r=12, sw=sw, dash=dash)
        self.raw(f'<rect x="{x}" y="{y}" width="4.5" height="{h}" rx="2.2" fill="{col}"/>')
        ty = y + 27
        self.text(x + 18, ty, title, size=ts, weight="700", fill=col,
                  family=MONO if title_mono else FONT)
        if badge:
            bw = len(badge) * 11.5 * 0.86 + 16
            self.chip(x + w - bw - 12, y + 11, badge, key=key, size=11.5)
        ly = ty + 21
        for ln in lines:
            self.text(x + 18, ly, ln, size=ls, fill=MUT)
            ly += lh

    def diamond(self, cx, cy, w, h, lines, key="rose"):
        col, soft = C[key]
        pts = f"{cx},{cy - h / 2} {cx + w / 2},{cy} {cx},{cy + h / 2} {cx - w / 2},{cy}"
        self.raw(f'<polygon points="{pts}" fill="{soft}" stroke="{col}" stroke-width="1.6"/>')
        n = len(lines)
        y0 = cy - (n - 1) * 17 / 2 + 5
        for i, ln in enumerate(lines):
            self.text(cx, y0 + i * 17, ln, size=13, fill=col, anchor="middle", weight="600")

    def badge_num(self, cx, cy, n, key="blue", r=15):
        col, _ = C[key]
        self.raw(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{col}"/>')
        self.text(cx, cy + 5.2, str(n), size=14.5, weight="700", fill="#fff", anchor="middle")

    def header(self, kicker=""):
        self.text(56, 56, kicker, size=12.5, fill=FAINT, weight="600")
        self.text(56, 92, self.title, size=27, weight="700", fill=INK)
        if self.subtitle:
            self.text(56, 120, self.subtitle, size=14, fill=MUT)

    def svg(self):
        defs = ["<defs>"]
        for color, mid in self.markers.items():
            defs.append(
                f'<marker id="{mid}" viewBox="0 0 10 10" refX="9.2" refY="5" '
                f'markerWidth="7.2" markerHeight="7.2" orient="auto-start-reverse">'
                f'<path d="M0.5,0.8 L9.6,5 L0.5,9.2 z" fill="{color}"/></marker>')
        defs.append("</defs>")
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
                f'viewBox="0 0 {self.w} {self.h}">'
                f'<rect width="{self.w}" height="{self.h}" fill="#ffffff"/>'
                + "".join(defs) + "".join(self.els) + '</svg>')

    def save(self, name):
        svg = self.svg()
        (OUT / f"{name}.svg").write_text(svg, encoding="utf-8")
        (OUT / f"{name}.html").write_text(
            '<!doctype html><html><head><meta charset="utf-8">'
            f'<style>html,body{{margin:0;padding:0;background:#fff}}'
            f'svg{{display:block}}</style></head><body>{svg}</body></html>',
            encoding="utf-8")
        print(f"  {name}.svg  {self.w}x{self.h}")


# ══════════════════════════════════════════════════════════════
# 图 1  架构图：模块 / 数据对象 / 产物
# ══════════════════════════════════════════════════════════════
def fig_arch():
    W, H = 1680, 1110
    f = Fig(W, H, "reader2 架构：一次识别由三段组成，段与段之间只靠两个数据结构交接",
            "左：输入与定位　中：识别（黑盒）　右：装配、纠错、产出")

    f.header("01 / ARCHITECTURE")

    cols = [
        dict(x=48, w=486, key="blue", name="段 A · 输入与定位",
             sub="两个问题：这是哪一格？这一格的上下边界在哪？", io=""),
        dict(x=594, w=486, key="teal", name="段 B · 识别（黑盒）",
             sub="一个问题：印着什么字、印在哪个横向位置？", io="← 收 Bands（两条 y 范围）"),
        dict(x=1140, w=492, key="violet", name="段 C · 装配与产出",
             sub="一个问题：哪些字属于同一本书？错的能纠吗？", io="← 收 List[Hit] × 2"),
    ]
    top = 150
    for c in cols:
        col, soft = C[c["key"]]
        f.rect(c["x"], top, c["w"], 86, fill=soft, stroke=col, r=12)
        f.text(c["x"] + 18, top + 26, c["name"], size=17, weight="700", fill=col)
        f.text(c["x"] + 18, top + 48, c["sub"], size=12.5, fill=MUT)
        if c["io"]:
            f.text(c["x"] + 18, top + 70, c["io"], size=12, fill=col, weight="600")

    # 头部之间的短箭头（只在最上方空白处，不压任何框）
    f.arrow(540, 193, 588, 193, color="#2563eb", sw=2.6)
    f.arrow(1086, 193, 1134, 193, color="#0f766e", sw=2.6)

    # ---- A 列 ----
    xa, wa = 48, 486
    y = 264
    f.box(xa, y, wa, 118, "run_all.main()", [
        "唯一入口。除了解析命令行，不含任何算法。",
        "参数：图片路径 / --label --spine / --fresh / --model / --nseg",
        "决定「用哪张图、要不要重跑 OCR」。",
    ], "blue", badge="入口", title_mono=True)
    y += 146
    f.box(xa, y, wa, 116, "scan.load_image()", [
        "读盘 + 朝向纠正。cv2 不认中文路径，失败走 imdecode。",
        "转正判据：旋转 90° 后「层板信号」是否 > 原图 × 1.15",
        "产出 img：numpy 数组，此时层板已水平。",
    ], "blue", title_mono=True)
    f.arrow(xa + wa / 2, y - 26, xa + wa / 2, y - 2)
    y += 144
    f.box(xa, y, wa, 132, "scan.read_cell_codes()", [
        "读贴在层板上的 Code128（如 34B-5-2）。整链最可靠的一环。",
        "做法：整图切 7 条横带 × 2 个朝向，逐带读；读不到才加 Otsu。",
        "产出 codes：字符串列表。可能同时含本格与邻格的码。",
    ], "blue", title_mono=True)
    f.arrow(xa + wa / 2, y - 26, xa + wa / 2, y - 2)
    y += 160
    f.box(xa, y, wa, 176, "locate.locate_bands()", [
        "用「层板信号 + 条码锚点」定位本格上下两条层板。",
        "下层板：离任一条码 ≤ 5% 图高者优先，否则取分数最高。",
        "上层板：在「下方 0.30H~0.95H」的候选里取分数最高。",
        "产出 Bands(top, bottom, height, label, spine, source)。",
        "source=barcode / score —— 「这次定位靠不靠谱」的唯一线索。",
    ], "blue", badge="关键", title_mono=True)

    # ---- B 列 ----
    xb, wb = 594, 486
    y = 264
    f.box(xb, y, wb, 104, "scan_cached()", [
        "一条带调用一次。三件事：查缓存 / 跑扫描 / 收尾仲裁。",
        "缓存按「段数 + 模型 + 变体」分文件存，改下游不用重跑 OCR。",
    ], "teal", title_mono=True)
    y += 134
    f.box(xb, y, wb, 100, "scan_band()", [
        "两层循环：先按 x 分段，再对每段跑每一路变体。",
        "当前 2 段 × 2 路 = 每带 4 次 OCR。",
    ], "teal", title_mono=True)
    f.arrow(xb + wb / 2, y - 26, xb + wb / 2, y - 2)
    y += 130
    f.box(xb, y, wb, 140, "scan_segment()", [
        "切带 → 切段 → 逆时针转 90° → 放大 → CLAHE → OCR → 坐标反推。",
        "「不切书」的全部秘密：转 90° 后一本书正好占一行。",
        "产出 Hit 列表（单段、单路）；OCR 引擎见底部全局单例。",
    ], "teal", badge="核心", title_mono=True)
    y += 170
    f.box(xb, y, wb, 112, "merge_variants_all()", [
        "把多路 Hit 按 x 聚成簇（容差 3px），簇内按文本投票。",
        "产出 (merged, disputes)：disputes = 同位置出现 ≥2 种文本。",
    ], "teal", title_mono=True)
    f.arrow(xb + wb / 2, y - 26, xb + wb / 2, y - 2)
    y += 142
    f.box(xb, y, wb, 126, "third_pass()", [
        "只对 disputes 动手：原图裁小窗、放大 3 倍再读一次。",
        "窗一次性批量提交；只保留争议点 ±8px 的读数。",
        "产出 Hit（variant=crop），再投一次票。",
    ], "teal", title_mono=True)
    f.arrow(xb + wb / 2, y - 26, xb + wb / 2, y - 2)

    # ---- C 列 ----
    xc, wc = 1140, 492
    y = 264
    f.box(xc, y, wc, 196, "build_records()", [
        "把「两条带的文本块」变成「一本书一条记录」。",
        "① classify_hits：书标带分成 分类号 / 种次号 / 其它",
        "② pair_tokens：两列按 x 单调对齐（允许落单），一行＝一本",
        "③ 书脊带文本按 x 就近挂到记录（≤ 70px）",
        "④ extract_title：剔出版社/作者行，拼出书名",
        "产出 records + 三本台账（unmatched / spine_only / other）",
    ], "violet", badge="关键", title_mono=True)
    y += 226
    f.box(xc, y, wc, 140, "correct.*（apply / dup_align / dup_cutter_fix）", [
        "纯规则纠错，就地改 records，不看真值。",
        "apply：逆序点尝试单字符形近替换（3↔8、R↔B…）",
        "红线：只有唯一方案能恢复单调才动手，否则只标 MONO_AMBIG。",
    ], "amber", title_mono=True)
    y += 170
    f.box(xc, y, wc, 110, "rules.counters()", [
        "只有存在真值文件时才跑；多重集交集，不看位置。",
        "产出 eval：matched / match_rate / missed / extra。",
    ], "slate", badge="可选", title_mono=True)
    y += 140
    f.box(xc, y, wc, 134, "落盘 reader2/out/", [
        "<图名>_result.json —— 最终记录（下游唯一该读的文件）",
        "<图名>_overlay.jpg —— 绿线分类号、橙线种次号、红字序号",
        "<图名>_<带>_..._<变体>_scan.json —— 分路 OCR 缓存",
    ], "slate", badge="产物")

    # ---- 底部：全局 ----
    by = 1012
    f.rect(48, by, 1584, 74, fill=PANEL, stroke=EDGE, r=12)
    f.text(74, by + 28, "全局单例：config.py + get_ocr()", size=14, weight="700", fill=INK, mono=True)
    f.text(74, by + 52, "所有参数集中在 config.py（改参数不改逻辑）；PaddleOCR 实例进程内只建一次，A/B 两段共用。",
           size=12.2, fill=MUT)
    f.line(760, by + 12, 760, by + 62)
    f.text(786, by + 28, "旁路：prefetch.py", size=14, weight="700", fill=INK, mono=True)
    f.text(786, by + 52, "多进程并行预扫描，只写缓存不装配；给批量跑图用。当前缓存命名与主链不一致（见权威说明 F9）。",
           size=12.2, fill=MUT)

    f.save("fig1-architecture")


# ══════════════════════════════════════════════════════════════
# 图 2  端到端流程
# ══════════════════════════════════════════════════════════════
def fig_flow():
    W = 1600
    f = Fig(W, 1800, "一张照片进 → 一个 JSON 出：11 步，3 个出口",
            "方块＝一步执行　红菱形＝判断　右侧＝这一步产出什么、拿不到会怎样")

    f.header("02 / END-TO-END FLOW")

    xm, wm = 330, 540
    xr = 920
    xl = 56
    y = 170
    step = 0
    last = y

    def node(h, title, lines, key, badge=None, mono=True):
        nonlocal y, step, last
        last = y
        step += 1
        f.box(xm, y, wm, h, title, lines, key, badge=badge, title_mono=mono)
        f.badge_num(xm - 28, y + 26, step, key)
        y += h

    def out(text, key="grey", dy=12):
        f.chip(xr, last + dy, text, key=key, size=12.2)

    def warn(text, dy=44):
        f.text(xr, last + dy, text, size=11.8, fill="#b45309")

    def note(text, dy=44):
        f.text(xr, last + dy, text, size=11.8, fill=MUT)

    def gap(g=30):
        nonlocal y
        f.arrow(xm + wm / 2, y + 2, xm + wm / 2, y + g - 2, color="#94a3b8")
        y += g

    node(92, "启动  python reader2/run_all.py <图片>", [
        "解析参数；用图片名 stem 决定缓存与产物的文件名前缀。",
    ], "blue")
    out("可选：--label / --spine 手工给两条带的 y 范围", "blue")

    gap()
    node(96, "后台预热  prewarm()", [
        "另起线程 import paddle + 构建 OCR（约 6s）。",
        "与 ③④⑤ 的纯 CPU 工作并行 —— 不预热总时长就多 6s。",
    ], "grey")
    out("产出：一个已建好的 PaddleOCR 单例（进程级）", "grey")

    gap()
    node(80, "读图  load_image()", [
        "imread → 失败走 imdecode（中文路径兜底）→ orient() 转正。",
    ], "blue")
    out("产出 img（numpy 数组，层板已水平）", "blue")

    # 判断 1
    cy = y + 60
    f.arrow(xm + wm / 2, y + 2, xm + wm / 2, cy - 40, color="#94a3b8")
    f.diamond(xm + wm / 2, cy, 240, 78, ["读到了吗？"], "rose")
    f.elbow([(xm + wm / 2 - 120, cy), (xl + 214, cy)], color="#be123c", sw=1.8, dash="5 4")
    f.rect(xl, cy - 26, 214, 52, fill="#fff1f3", stroke="#be123c", r=10)
    f.text(xl + 107, cy + 5, "中止：读不到图片", size=13, weight="700", fill="#be123c", anchor="middle")
    f.arrow(xm + wm / 2, cy + 39, xm + wm / 2, cy + 78, color="#94a3b8")
    y = cy + 106

    node(92, "读格位码  read_cell_codes()", [
        "7 条横带 × 2 朝向逐带读；某带读不到才追加 Otsu。",
    ], "blue")
    out('产出 codes = ["34B-5-1","34B-5-2"]', "blue")
    warn("⚠ 列表可能含邻格的码；「本格」靠「取最后一个」这条经验规则（不是硬保证）", 48)

    gap()
    node(104, "定位两条带  locate_bands()", [
        "找层板候选（亮、平、竖边少）→ 条码锚定下层板 → 取上方的上层板。",
        "再按 0.755 / 0.945 两个比例切出「书标带」与「书脊带」。",
    ], "blue")
    out("产出 Bands：top / bottom / height / label / spine / source", "blue")
    note("source=barcode：下层板被条码锚住；=score：只靠分数，可靠性低一档", 48)

    cy = y + 64
    f.arrow(xm + wm / 2, y + 2, xm + wm / 2, cy - 42, color="#94a3b8")
    f.diamond(xm + wm / 2, cy, 280, 84, ["定位出两条带了吗？"], "rose")
    f.elbow([(xm + wm / 2 - 140, cy), (xl + 214, cy)], color="#be123c", sw=1.8, dash="5 4")
    f.rect(xl, cy - 34, 214, 68, fill="#fff1f3", stroke="#be123c", r=10)
    f.text(xl + 107, cy - 8, "中止：需人工指定", size=13, weight="700", fill="#be123c", anchor="middle")
    f.text(xl + 107, cy + 14, "--label y0 y1 --spine y0 y1", size=10.5, fill="#be123c",
           anchor="middle", mono=True)
    f.arrow(xm + wm / 2, cy + 42, xm + wm / 2, cy + 84, color="#94a3b8")
    y = cy + 110

    node(80, "扫书标带（索书号）  zoom = 2.0", [
        "得到「分类号 / 种次号」两列文本块。",
    ], "teal", mono=False)
    out("产出 label: List[Hit]（已投票合并）", "teal")

    f.arrow(xm + wm / 2, y + 2, xm + wm / 2, y + 30, color="#94a3b8")
    y += 30
    node(80, "扫书脊带（书名）  zoom = 1.0", [
        "得到书名 / 作者 / 出版社的混排文本块。",
    ], "teal", mono=False)
    out("产出 spine: List[Hit]（已投票合并）", "teal")
    f.rect(xr, last + 44, 604, 46, fill="#e9f8f5", stroke="#0f766e", r=8)
    f.text(xr + 14, last + 72, "每条带内部：2 段 × 2 路 = 4 次 OCR；两条带共 8 次，另加最多 2 次批量仲裁",
           size=12.2, fill="#0f766e")

    gap()
    node(92, "装配  build_records()", [
        "两列单调配对 + 书脊挂载 + 书名结构化 → 一本书一条记录。",
    ], "violet")
    out("产出 records（每本一条）+ 三本台账", "violet")
    note("三本台账：unmatched_cutter（落单种次号）/ spine_only（吸不上的书名）/ label_other（认不出的块）", 48)

    gap()
    node(92, "纠错  correct.*（三步）", [
        "单调性 → 复本对齐 → 未配对种次号反推；只改 records，不改 Hit。",
    ], "amber")
    out("改过的记录会多一个 flag：MONO_FIXED / DUP_ALIGNED / DUP_CUTTER_ALIGNED", "amber")

    gap()
    node(80, "评估  rules.counters()（可选）", [
        "仅当 data/truth/<格号>.export.json 存在；没有真值就跳过。",
    ], "slate")
    out("产出 eval：matched / match_rate / matched_cls / missed / extra", "slate")

    cy = y + 58
    f.arrow(xm + wm / 2, y + 2, xm + wm / 2, cy - 38, color="#94a3b8")
    f.diamond(xm + wm / 2, cy, 240, 76, ["有真值文件吗？"], "rose")
    f.arrow(xm + wm / 2 - 120, cy, xl + 214, cy, color="#be123c", sw=1.8, dash="5 4")
    f.rect(xl, cy - 30, 214, 60, fill="#fff1f3", stroke="#be123c", r=10)
    f.text(xl + 107, cy - 6, "跳过评估", size=12.5, weight="700", fill="#be123c", anchor="middle")
    f.text(xl + 107, cy + 14, "eval = null", size=11.5, fill="#be123c", anchor="middle", mono=True)
    f.arrow(xm + wm / 2, cy + 38, xm + wm / 2, cy + 76, color="#94a3b8")
    y = cy + 100

    step += 1
    last = y
    f.box(xm, y, wm, 96, "落盘 reader2/out/", [
        "<stem>_result.json · <stem>_overlay.jpg",
    ], "slate", badge="终点")
    f.badge_num(xm - 28, y + 26, step, "slate")
    out("这是下游（后端 / 前端 / 馆员复核）唯一该读的文件", "slate")
    note("overlay 只用于肉眼核对 x 归因，不是给人看的成品报告", 48)

    f.h = int(y + 96) + 76
    f.save("fig2-flow")


def fig_band():
    W, H = 1640, 930
    f = Fig(W, H, "一条带内部：为什么要转 90°，以及 x / y / h 三个坐标到底从哪来",
            "这是整条链路唯一「有数学」的地方，也是所有字段的源头")

    f.header("03 / ONE BAND, INSIDE")

    f.text(56, 176, "① 原图上的一条带（以 1.jpg 的书标带为例，W = 4624 px）", size=15, weight="700", fill=INK)
    bx, by, bw, bh = 56, 194, 900, 92
    f.rect(bx, by, bw, bh, fill="#eef4ff", stroke="#2563eb", r=8)
    f.text(bx + 16, by + 26, "带高 h = 445 px", size=13, fill="#2563eb", weight="600")
    f.text(bx + 16, by + 48, "书脊上的竖排文字：沿 x 方向一本挨着一本", size=12.5, fill=MUT)
    for i in range(18):
        xx = bx + 40 + i * 47
        f.line(xx, by + 60, xx, by + 84, color="#93b4f5", sw=1.2)

    sy = by + bh + 46
    f.text(56, sy - 10, "② 按 x 切 2 段，相邻段重叠 180 px（NSEG = 2）", size=15, weight="700", fill=INK)
    segw = (900 - 20) / 2
    sx0 = sy + 12

    def seg(x, w, label, xx0, xx1, col):
        f.rect(x, sx0, w, 46, fill="#f1f5f9", stroke=col, r=6)
        f.text(x + 10, sx0 + 21, label, size=12.5, weight="700", fill=col, mono=True)
        f.text(x + 10, sx0 + 38, f"[{xx0}, {xx1})", size=11, fill=MUT, mono=True)

    seg(56, segw + 42, "段 0", 0, 2492, "#475569")
    seg(56 + segw - 42, segw + 42, "段 1", 2132, 4624, "#475569")

    ox0 = 56 + segw - 42
    f.rect(ox0, sx0 - 9, 84, 64, fill="#fde68a", stroke="#d97706", r=4, op=0.5)
    f.text(ox0 + 42, sx0 + 64, "重叠 360px", size=11, fill="#b45309", anchor="middle")
    f.text(ox0 + 42, sx0 + 78, "防切断", size=11, fill="#b45309", anchor="middle")

    ry = sx0 + 128
    f.text(56, ry - 8, "③ 每一段逆时针转 90° —— 这就是「不切书」的全部秘密", size=15, weight="700", fill=INK)
    f.arrow(170, sx0 + 52, 170, ry + 4, color="#0f766e", sw=2.4)
    f.text(184, sx0 + 72, "逆时针 90°", size=12, fill="#0f766e", weight="600")
    f.text(184, sx0 + 90, "cv2.ROTATE_90_COUNTERCLOCKWISE", size=10.5, fill="#0f766e", mono=True)

    rx, rw, rh = 90, 220, 292
    f.rect(rx, ry + 10, rw, rh, fill="#e9f8f5", stroke="#0f766e", r=8)
    f.text(rx + rw / 2, ry + 34, "旋转后", size=13, weight="700", fill="#0f766e", anchor="middle")
    f.text(rx + rw / 2, ry + 52, "445 宽 × 2492 高", size=11, fill=MUT, anchor="middle", mono=True)
    for i, t in enumerate(["第一本书", "第二本书", "第三本书"]):
        yy = ry + 76 + i * 52
        f.rect(rx + 18, yy, rw - 36, 34, fill="#ffffff", stroke="#5eead4", r=4)
        f.text(rx + rw / 2, yy + 23, t, size=13, fill="#0f766e", anchor="middle")
    f.text(rx + rw / 2, ry + rh - 6, "一本书 = 一行", size=11.5, fill="#0f766e", anchor="middle")

    f.text(rx + rw + 26, ry + 60, "竖排文字变成横排 ——", size=12.5, fill=MUT)
    f.text(rx + rw + 26, ry + 80, "这是 PaddleOCR 的原生场景。", size=12.5, fill=MUT)
    f.text(rx + rw + 26, ry + 112, "于是「按书切分」这个 2D 难题，", size=12.5, fill=MUT)
    f.text(rx + rw + 26, ry + 132, "被降维成「找文本行」。", size=12.5, fill=MUT)

    # ---- 右：坐标映射 ----
    px = 980
    f.line(px - 40, 176, px - 40, 900, color=EDGE, sw=1.2, dash="6 6")
    f.text(px, 176, "④ 坐标怎么反推回原图", size=15, weight="700", fill=INK)
    f.text(px, 200, "旋转后的 (x′, y′) 与原图 (x, y) 是「换轴 + 反向」的关系", size=12.5, fill=MUT)

    f.rect(px, 218, 604, 178, fill="#fffdf7", stroke="#d97706", r=10)
    f.text(px + 20, 246, "逆时针转 90° 时，原图的行与列这样交换：", size=12.5, fill="#b45309")
    f.text(px + 20, 282, "x′ = y ,   y′ = (w_seg − 1) − x", size=18.5, weight="700", fill=INK, mono=True)
    f.text(px + 20, 314, "反过来解出（scan.py 里就这三行）：", size=12.5, fill="#b45309")
    f.text(px + 20, 350, "x = x0 + (w_seg − 1 − y′)", size=18.5, weight="700", fill="#0f766e", mono=True)
    f.text(px + 20, 380, "y = y0 + x′        h = 框高 ÷ zoom", size=16.5, weight="700", fill="#0f766e", mono=True)

    fy = 432
    f.text(px, fy, "⑤ 于是 Hit 的三个坐标各有明确含义", size=15, weight="700", fill=INK)

    rows = [
        ("x", "这本书在架上的横向位置", "「是哪一本」—— 投票聚类、DP 配对、挂书名全靠它", "#2563eb"),
        ("y", "该文字块在带内的纵向位置", "「书脊上从上到下第几段字」；设计上留给书名排序，当前装配未使用", "#b45309"),
        ("h", "旋转后文本框的行高 ÷ zoom", "＝原竖排文字的字号；判断「哪段字最大」用它", "#0f766e"),
    ]
    ry2 = fy + 18
    for name, mean, use, col in rows:
        f.rect(px, ry2, 604, 88, fill="#f8fafc", stroke=EDGE, r=10)
        f.rect(px, ry2, 4.5, 88, fill=col, r=2)
        f.text(px + 22, ry2 + 34, name, size=19, weight="700", fill=col, mono=True)
        f.text(px + 58, ry2 + 30, mean, size=13, fill=INK, weight="600")
        f.text(px + 58, ry2 + 58, use, size=12, fill=MUT)
        ry2 += 100

    cy = 812
    f.rect(56, cy, 860, 74, fill="#eef4ff", stroke="#2563eb", r=10)
    f.text(76, cy + 30, "一句话记住：x 决定「哪一本」，h 决定「字多大」。", size=15.5, weight="700", fill="#2563eb")
    f.text(76, cy + 55, "y 只在缓存里留着，装配时并未参与排序 —— 排序实际按 x 走。", size=12.5, fill=MUT)

    f.save("fig3-band-coords")


# ══════════════════════════════════════════════════════════════
# 图 4  输出字段地图
# ══════════════════════════════════════════════════════════════
def fig_output():
    W, H = 1660, 1330
    f = Fig(W, H, "<stem>_result.json 字段地图：下游只需要认识这一个文件",
            "左：层级与含义　右：records[i] 逐字段　下：flags 字典＝这条能不能直接采信")

    f.header("04 / OUTPUT SCHEMA")

    f.box(56, 168, 268, 72, "result.json", ["一次识别 = 一个文件"], "slate", title_mono=True)

    items = [
        ("image", "str", "输入图片路径", "只做溯源"),
        ("bands", "{label, spine}", "两条带的 y 范围（自动定位结果）", "复核「定位有没有跑偏」的第一现场"),
        ("cell_codes", "list[str]", "读到的所有条码", "裸列表，未判定「本格是哪个」"),
        ("pairing", "str", '固定值 "dp_align"', "流程自证用，无业务含义"),
        ("records", "list[obj]", "一本书一条 —— 真正的交付物", "可信度判定全在这一层，见右上"),
        ("unmatched_cutter", "list[obj]", "落单的种次号 {x, text}", "缺口台账：每条都可能是漏检"),
        ("spine_only", "list[obj]", "挂不上任何记录的书名文字", "书名侧的漏检证据"),
        ("label_other", "list[obj]", "认不出的书标块（≤8 字符）", "M549 这类「整块被丢」的现场"),
        ("eval", "obj | null", "对真值评估（无真值时 null）", "只在有真值的格子上非空"),
    ]
    keymap = ["grey", "blue", "blue", "grey", "violet", "amber", "amber", "amber", "slate"]

    y = 262
    x0, w0 = 56, 268
    f.line(x0 + w0, 212, x0 + w0, 262 + 9 * 68 - 6, color=EDGE, sw=1.2)
    for i, (name, typ, mean, judge) in enumerate(items):
        key = keymap[i]
        col, soft = C[key]
        f.line(x0 + w0, y + 22, x0 + w0 + 34, y + 22, color="#cbd5e1", sw=1.2)
        f.rect(x0 + w0 + 34, y, 250, 58, fill=soft, stroke=col, r=8)
        f.text(x0 + w0 + 48, y + 25, name, size=14.5, weight="700", fill=col, mono=True)
        f.text(x0 + w0 + 48, y + 44, typ, size=11, fill=FAINT, mono=True)
        f.text(x0 + w0 + 300, y + 25, mean, size=13, fill=INK)
        f.text(x0 + w0 + 300, y + 47, judge, size=11.8, fill=MUT)
        y += 68

    # ---- records 展开 ----
    rx = 1080
    f.rect(rx, 150, 524, 646, fill="#fbf9ff", stroke="#c4b5fd", r=12)
    f.text(rx + 20, 180, "records[i] —— 逐字段", size=15.5, weight="700", fill="#6d28d9", mono=True)

    rec = [
        ("index", "序号 1..n（按 x 排序）", "人看的，不要当 ID 用"),
        ("kind", "pair / cls_only", "cls_only = 只有分类号、缺种次号"),
        ("x", "该书中心 x（px）", "唯一的定位锚点"),
        ("call_no", '"J652/X506"', "对外展示就用它；缺一半时只剩前半"),
        ("complete", "bool", "false ⇒ 这条一定不完整"),
        ("cls / cutter", "拆开的两段", "分类号 / 种次号"),
        ("cls_at / cutter_at", "两段各自的原始 x", "画 overlay、查错位靠它"),
        ("cls_score / cutter_score", "OCR 置信度", "不是正确概率，只用于互比"),
        ("cls_alts / cutter_alts", "候选读法", "非空 ⇒ 这条有歧义"),
        ("flags", "list[str]", "这条的「健康状态」，见下方字典"),
        ("title_text", "结构化后的书名", "已剔除出版社/作者行的拼接结果"),
        ("title_raw", "[[x, score, text, h], …]", "证据：书名是从哪几块拼的"),
        ("title_concat", "未筛选的整串", "title_text 的原始对照"),
    ]
    yy = 208
    for i, (name, mean, judge) in enumerate(rec):
        f.text(rx + 20, yy + 13, name, size=12.2, weight="700", fill="#4c1d95", mono=True)
        f.text(rx + 236, yy + 13, mean, size=11.8, fill=INK)
        f.text(rx + 236, yy + 30, judge, size=11, fill=MUT)
        yy += 42
        if i != len(rec) - 1:
            f.line(rx + 20, yy - 8, rx + 504, yy - 8, color="#ede9fe", sw=1)

    # ---- flags ----
    fy = 916
    f.text(56, fy, "flags 字典 —— 判断「这条能不能直接采信」全靠它", size=16, weight="700", fill=INK)
    flags = [
        ("CLS_ONLY", "amber", "只有分类号，种次号没读到 → 记录不完整"),
        ("CUTTER_LEAD_GUESSED", "amber", "种次号首字母是猜的（1935→L935），候选见 cutter_alts"),
        ("CLS_LEAD_ASSUMED", "amber", "分类号首字母被切掉，按本面主类补齐（652.1→J652.1）"),
        ("CLS_LETTER_ASSUMED", "amber", "类号内数字位被读成字母（JO-43→J8-43）"),
        ("MONO_FIXED", "teal", "单调性纠错改过（唯一方案才改）"),
        ("MONO_AMBIG", "rose", "破坏单调但有多个修法 → 只标记、不动手"),
        ("DUP_ALIGNED", "teal", "复本对齐改过（相邻同种次号、类号差一个形近字）"),
        ("DUP_CUTTER_ALIGNED", "teal", "种次号按未配对读数反推改过"),
    ]
    yy = fy + 24
    for i, (name, key, mean) in enumerate(flags):
        row, colx = divmod(i, 2)
        cx = 56 + colx * 800
        cy2 = yy + row * 46
        wch = f.chip(cx, cy2, name, key=key, size=12, h=24)
        f.text(cx + wch + 16, cy2 + 17, mean, size=12, fill=MUT)

    f.rect(56, 1150, 1544, 120, fill=PANEL, stroke=EDGE, r=12)
    f.text(76, 1180, "读这份文件的正确姿势（下游判定只需要三步）", size=14, weight="700", fill=INK)
    f.text(76, 1208, "① 先看 bands 的 source：=score 说明定位没被条码锚住，整格结果降一档可信度。",
           size=12.5, fill=MUT)
    f.text(76, 1230, "② 再看 flags 里有没有 amber / rose。　③ 最后才看 call_no。",
           size=12.5, fill=MUT)
    f.text(76, 1254, "不要拿 cls_score 当阈值 —— 它是 OCR 对「字形」的自信，不是对「索书号正确」的自信。实测读不出字的裁图也能给 1.00。",
           size=12.5, fill="#b45309")

    f.save("fig4-output")


if __name__ == "__main__":
    fig_arch()
    fig_flow()
    fig_band()
    fig_output()
    print("done ->", OUT)
