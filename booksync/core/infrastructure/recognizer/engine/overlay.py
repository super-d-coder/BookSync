# -*- coding: utf-8 -*-
"""给馆员看的中文标记图（任务 B）。与 run_all.draw_overlay（调试图）是两回事。

- 用 PIL 渲染文字：cv2.putText 只支持 ASCII，中文全变 ???（坑 2，不要回去用）
- 三色框：绿 = 正确（细）、红 = 错架（粗）、黄 = 待确认（粗）
- 每本标「左起第 N 本」（seq 仅展示，不是 ID）
- 图眉：格位号 + 时间 + 正确/错架/待确认 计数
- 红黄条目另出局部放大图（crop_suspects）
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

GREEN = (46, 160, 67)
RED = (207, 34, 46)
YELLOW = (227, 160, 8)
INK = (36, 41, 47)

_FONT_CANDIDATES = [
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    # Windows
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    # Linux
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]


def _font(size):
    for p in _FONT_CANDIDATES:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _color(verdict):
    return {"ok": GREEN, "misplaced": RED}.get(verdict, YELLOW)


def _boxes(records, verdicts, width, band):
    """每本书的框：x 方向取与左右邻居的中点，y 方向盖住书脊+书标带。"""
    order = sorted(range(len(records)), key=lambda i: records[i].get("x") or 0)
    xs = [records[i].get("x") or 0 for i in order]
    y0, y1 = band
    out = []
    for j, i in enumerate(order):
        x = xs[j]
        lo = (xs[j - 1] + x) / 2 if j > 0 else max(0, x - 60)
        hi = (x + xs[j + 1]) / 2 if j + 1 < len(xs) else min(width, x + 60)
        out.append((i, int(lo) + 2, int(hi) - 2, int(y0), int(y1)))
    return out


def render(img_rgb: Image.Image, records, verdicts, cell_id, when,
           spine_top=None, label_bottom=None) -> Image.Image:
    """img_rgb: PIL RGB 原图。records/verdicts 一一对应。返回标记图（含图眉）。"""
    W, H = img_rgb.size
    y0 = int(spine_top if spine_top is not None else H * 0.04)
    y1 = int(label_bottom if label_bottom is not None else H * 0.99)

    header_h = max(90, H // 14)
    canvas = Image.new("RGB", (W, H + header_h), (250, 250, 248))
    canvas.paste(img_rgb, (0, header_h))
    d = ImageDraw.Draw(canvas)

    counts = {"ok": 0, "misplaced": 0, "suspect": 0}
    for v in verdicts:
        counts[v["verdict"]] += 1

    f_big = _font(int(header_h * 0.42))
    f_tag = _font(max(22, W // 90))
    d.text((16, header_h * 0.08), f"格位 {cell_id or '?'}　{when}", fill=INK, font=f_big)
    d.text((16, header_h * 0.55),
           f"正确 {counts['ok']} ／ 错架 {counts['misplaced']} ／ 待确认 {counts['suspect']}",
           fill=INK, font=f_big)

    for k, (i, lo, hi, by0, by1) in enumerate(_boxes(records, verdicts, W, (y0, y1))):
        v = verdicts[i]["verdict"]
        color = _color(v)
        thick = 3 if v == "ok" else 9
        d.rectangle([lo, by0 + header_h, hi, by1 + header_h],
                    outline=color, width=thick)
        seq = records[i].get("seq") or records[i].get("index") or (i + 1)
        # 密集排架下逐本写全称会糊成一条：绿框只标序号，红/黄标全称；上下两行错开
        tag = f"左起第 {seq} 本" if v != "ok" else str(seq)
        tw = d.textlength(tag, font=f_tag)
        tx = max(2, min(lo + 4, W - tw - 4))
        ty = by0 + header_h + 6 + (0 if k % 2 == 0 else f_tag.size + 12)
        if v != "ok":
            d.rectangle([tx - 3, ty - 2, tx + tw + 3, ty + f_tag.size + 4], fill=color)
            d.text((tx, ty), tag, fill=(255, 255, 255), font=f_tag)
        else:
            d.text((tx, ty), tag, fill=color, font=f_tag,
                   stroke_width=2, stroke_fill=(255, 255, 255))
    return canvas


def crop_suspects(img_rgb: Image.Image, records, verdicts,
                  spine_top=None, label_bottom=None, zoom=2.0):
    """红/黄条目的局部放大图。返回 [(record_idx, PIL.Image), ...]。"""
    W, H = img_rgb.size
    y0 = int(spine_top if spine_top is not None else H * 0.04)
    y1 = int(label_bottom if label_bottom is not None else H * 0.99)
    out = []
    for i, lo, hi, by0, by1 in _boxes(records, verdicts, W, (y0, y1)):
        if verdicts[i]["verdict"] == "ok":
            continue
        pad = (hi - lo) // 2 + 10
        box = (max(0, lo - pad), by0, min(W, hi + pad), by1)
        crop = img_rgb.crop(box)
        if zoom != 1.0:
            crop = crop.resize((int(crop.width * zoom), int(crop.height * zoom)),
                               Image.LANCZOS)
        out.append((i, crop))
    return out


def crop_item(img_rgb: Image.Image, records, idx,
              spine_top=None, label_bottom=None):
    """单条记录的证据图（所有条目都出，不只红黄）。"""
    W, H = img_rgb.size
    y0 = int(spine_top if spine_top is not None else H * 0.04)
    y1 = int(label_bottom if label_bottom is not None else H * 0.99)
    fake_verdicts = [{"verdict": "ok"}] * len(records)
    for i, lo, hi, by0, by1 in _boxes(records, fake_verdicts, W, (y0, y1)):
        if i == idx:
            pad = 20
            return img_rgb.crop((max(0, lo - pad), by0, min(W, hi + pad), by1))
    return None


if __name__ == "__main__":
    # 冒烟：python -m booksync.core.infrastructure.recognizer.engine.overlay data/book/1处理.jpg
    import json
    img_path = sys.argv[1] if len(sys.argv) > 1 else "data/book/1处理.jpg"
    truth = json.loads(Path("data/truth/34B-5-2.export.json").read_text(encoding="utf-8"))
    recs = [{"x": 100 + 95 * i, "seq": b["seq"], "call_no": b["call_no"]}
            for i, b in enumerate(truth["books"])]
    verd = [{"verdict": "ok"} for _ in recs]
    verd[28]["verdict"] = "suspect"
    verd[29]["verdict"] = "suspect"
    img = Image.open(img_path).convert("RGB")
    out = render(img, recs, verd, "34B-5-2", "2026-10-22 12:00")
    out.save("/tmp/overlay_smoke.jpg", quality=88)
    print("写出 /tmp/overlay_smoke.jpg", out.size)
