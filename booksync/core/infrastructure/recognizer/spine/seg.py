# -*- coding: utf-8 -*-
"""书脊分割 —— 把一张书架图切成一本本独立的书。

**只做一件事**：图 -> 每本书的 mask / 四边形 / 置信度。
不读字、不判断对错、不认识格位码。

为什么用 ONNX 而不是 ultralytics：
    服务跑在 paddle-gpu 环境（`main.py` 挑的那个），那里**没有 torch**
    （paddle 和 torch 混装会互相踩，历史上一直分两个环境）。导出成 ONNX 后
    运行时只依赖 onnxruntime，识别模块的基础依赖就只剩
    `onnxruntime + paddleocr + opencv` 三样，也不绑 ultralytics 的版本。

模型：`weights/spine_seg.onnx`（yolo11n-seg，单类 book，1024 输入）。
导出命令（在装 ultralytics 的环境里跑一次即可，产物入库）：
    YOLO('best_senior.pt').export(format='onnx', imgsz=1024, opset=12, simplify=False)
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

IMGSZ = 1024
PAD_VALUE = 114          # ultralytics 的 letterbox 灰边


@dataclass
class Spine:
    """一本书的分割结果。坐标全部在**原图**像素系。"""

    conf: float
    quad: np.ndarray
    """4x2，按「左上/右上/右下/左下」排好序的四边形（minAreaRect 的四个角）。

    **只给立正（rectify）用** —— 透视变换需要严格的 4 个角。"""

    outline: np.ndarray
    """Nx2，这本书的 **mask 轮廓**（原图像素，简化后的多边形，通常 4~20 个点）。

    给界面画"就是这一本"用的。和 `quad` 的区别：quad 是外接旋转矩形，
    遇到书脊有弧度/被挡会多包一点；outline 沿着 mask 的真实边。
    界面拿它画多边形，不是画矩形。
    """

    x: float
    """质心 x。业务的唯一锚点（排序、定位都靠它）。"""

    bbox: tuple[float, float, float, float]
    """x1, y1, x2, y2。"""

    long_px: float
    """长边像素。用来判断"这本是不是被挡住了/太窄"。"""

    mask: np.ndarray
    """bool (H, W)，原图分辨率。**这一个字段就是它比矩形框强的地方**：
    斜放的书是平行四边形，按框裁必然带进邻居的半本书。"""

    @property
    def width_px(self) -> float:
        return float(min(self.bbox[2] - self.bbox[0], self.bbox[3] - self.bbox[1]))


def letterbox(bgr: np.ndarray, imgsz: int = IMGSZ):
    """等比缩放到 imgsz 内 + 灰边补足。返回 (图, 缩放比 r, 左padding, 上padding)。"""
    h, w = bgr.shape[:2]
    r = min(imgsz / h, imgsz / w)
    nw, nh = int(round(w * r)), int(round(h * r))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    dw, dh = (imgsz - nw) / 2, (imgsz - nh) / 2
    top, bottom = int(round(dh - 0.1)), int(round(dh + 0.1))
    left, right = int(round(dw - 0.1)), int(round(dw + 0.1))
    out = cv2.copyMakeBorder(resized, top, bottom, left, right,
                             cv2.BORDER_CONSTANT, value=(PAD_VALUE,) * 3)
    return out, r, left, top


def _nms(boxes_xyxy: np.ndarray, scores: np.ndarray, iou_thr: float) -> list[int]:
    """标准贪心 NMS（按分数降序，压掉 IoU 超阈值的）。

    不用 `cv2.dnn.NMSBoxes`：同样的输入它给出 26 个框，ultralytics 给 33 个
    （1处理.jpg，conf 0.25 / iou 0.5）。密集书脊上少 7 本 = 直接丢 7 本书，
    所以这里自己算，行为和 torchvision.ops.nms 一致。
    """
    if len(boxes_xyxy) == 0:
        return []
    x1, y1, x2, y2 = boxes_xyxy.T
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(x1[i], x1[rest])
        yy1 = np.maximum(y1[i], y1[rest])
        xx2 = np.minimum(x2[i], x2[rest])
        yy2 = np.minimum(y2[i], y2[rest])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        union = areas[i] + areas[rest] - inter
        iou = inter / np.maximum(union, 1e-9)
        order = rest[iou <= iou_thr]
    return keep


class SpineSegmenter:
    """ONNX 推理 + 后处理。线程不安全（worker 是单线程，够用）。"""

    def __init__(self, onnx_path: Path | str, imgsz: int = IMGSZ,
                 conf: float = 0.25, iou: float = 0.5, max_det: int = 1000):
        """max_det 必须给足。**截断发生在 NMS 之前**：模型在密集书脊上会吐
        300+ 个候选（同一本书被多个栅格重复命中，分数都差不多），
        先截 200 再去 NMS，整本书会被挤掉 —— 实测 1处理.jpg 26 本 vs 33 本。"""
        import onnxruntime as ort

        self.path = Path(onnx_path)
        if not self.path.exists():
            raise FileNotFoundError(f"分割模型不存在：{self.path}（见 HANDOFF 导出命令）")
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = ort.InferenceSession(str(self.path), sess_options=opts,
                                         providers=["CPUExecutionProvider"])
        self.input_name = self.sess.get_inputs()[0].name
        self.imgsz = imgsz
        self.conf = conf
        self.iou = iou
        self.max_det = max_det

    # ── 主入口 ─────────────────────────────────────────────

    def __call__(self, bgr: np.ndarray) -> list[Spine]:
        H, W = bgr.shape[:2]
        lb, r, pl, pt = letterbox(bgr, self.imgsz)

        blob = lb[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        out0, out1 = self.sess.run(None, {self.input_name: blob})
        pred = out0[0].T                      # (21504, 4+1+32)
        protos = out1[0]                      # (32, 256, 256)

        scores = pred[:, 4]
        keep = np.where(scores >= self.conf)[0]
        if len(keep) == 0:
            return []
        keep = keep[np.argsort(-scores[keep])][: self.max_det]

        xyxy = self._to_xyxy(pred[keep, :4])
        picked = _nms(xyxy, scores[keep], self.iou)
        if not picked:
            return []
        keep = keep[picked]
        xyxy = xyxy[picked]
        coeff = pred[keep][:, 5:]             # (n, 32)

        # 掩码在 proto 分辨率上算，再放大到 letterbox 尺寸 —— 比先放大再乘便宜得多
        flat = protos.reshape(protos.shape[0], -1)          # (32, 65536)
        logits = coeff @ flat                               # (n, 65536)
        mh, mw = protos.shape[1], protos.shape[2]
        masks = 1.0 / (1.0 + np.exp(-logits.reshape(-1, mh, mw)))   # (n, 256, 256)

        # ★ 必须按检测框把 mask 裁掉。不裁的话每张 mask 都是"哪都有一点"的软概率场，
        # 阈值化之后会连成一片（实测：24 本书的轮廓糊成一个网，连层板都被包进去）。
        # ultralytics 的 crop_mask 做的就是这件事。
        boxes_proto = xyxy * (mh / self.imgsz)
        rr = np.arange(mw)[None, None, :]
        cc = np.arange(mh)[None, :, None]
        keep_x = (rr >= boxes_proto[:, 0:1, None]) & (rr < boxes_proto[:, 2:3, None])
        keep_y = (cc >= boxes_proto[:, 1:2, None]) & (cc < boxes_proto[:, 3:4, None])
        masks = masks * (keep_x & keep_y)

        # letterbox 里真实图像占的区域（去掉灰边）。**灰边是居中补的**，
        # 直接把 256x256 的 proto 缩到 (nw, nh) 会整体偏 dh 像素 —— 这一步错过一次：
        # 25A3-2 上表现为每本书只抓到下半截（long_px 762 而非 1100）。
        nw, nh = int(round(W * r)), int(round(H * r))

        spines: list[Spine] = []
        for i in range(len(keep)):
            m = cv2.resize(masks[i], (self.imgsz, self.imgsz), interpolation=cv2.INTER_LINEAR)
            m = m[pt:pt + nh, pl:pl + nw]
            if m.shape[:2] != (nh, nw):
                m = cv2.resize(m, (nw, nh), interpolation=cv2.INTER_LINEAR)
            full = np.zeros((H, W), np.uint8)
            full[:, :] = cv2.resize((m > 0.5).astype(np.uint8), (W, H),
                                    interpolation=cv2.INTER_NEAREST)
            if not full.any():
                continue
            # 只保留这一本自己的连通块（避免 mask 渗到邻居身上）
            comp = self._largest_component(full)
            cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not cnts:
                continue
            cnt = max(cnts, key=cv2.contourArea)
            if cv2.contourArea(cnt) < 400:
                continue
            rect = cv2.minAreaRect(cnt)
            (cx, cy), (rw, rh), ang = rect
            quad = cv2.boxPoints(((cx, cy), (rw, rh), ang)).astype(np.float32)

            # 轮廓（给界面画"这一本"）：沿 mask 的真实边，不是外接矩形。
            # 简化到 4~20 个点就够 —— 书脊本来就是竖条，点太多只是噪声。
            peri = cv2.arcLength(cnt, True)
            ap = cv2.approxPolyDP(cnt, max(1.5, 0.004 * peri), True)
            if len(ap) > 24:
                ap = cv2.approxPolyDP(cnt, max(3.0, 0.012 * peri), True)
            outline = ap.reshape(-1, 2).astype(np.float32)

            ys, xs = np.where(comp > 0)
            spines.append(Spine(
                conf=float(scores[keep[i]]),
                quad=quad,
                outline=outline,
                x=float(xs.mean()),
                bbox=(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())),
                long_px=float(max(rw, rh)),
                mask=comp.astype(bool),
            ))

        spines.sort(key=lambda s: s.x)
        return spines

    # ── 内部 ───────────────────────────────────────────────

    @staticmethod
    def _to_xyxy(cxcywh: np.ndarray) -> np.ndarray:
        cx, cy, w, h = cxcywh[:, 0], cxcywh[:, 1], cxcywh[:, 2], cxcywh[:, 3]
        return np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)

    @staticmethod
    def _largest_component(mask: np.ndarray) -> np.ndarray:
        n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        if n <= 1:
            return mask
        areas = stats[1:, cv2.CC_STAT_AREA]
        return (lab == (1 + int(np.argmax(areas)))).astype(np.uint8)
