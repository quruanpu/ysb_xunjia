#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""易盾滑块缺口识别：双边对算法。

思路：缺口是拼图形状，其左右两侧各有一条强边，两边间距约等于拼图宽度。
在所有列梯度强边中找间距 40~70px 的边对，取左边为缺口左沿；
边对内部的列梯度均值越低（内部越「空」）得分越高。

无合法边对时回退到最左强边，置信度低，调用方应据此跳过本轮拖动。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ysb import config                                        # noqa: E402

__all__ = ["detect_gap"]

# 采样带：避开图片上下边缘的 UI 装饰
SAMPLE_BAND = (0.15, 0.85)
SAMPLE_STEPS = 30          # 纵向采样行数（实际步长 = max(1, h // SAMPLE_STEPS)）
EDGE_MARGIN = 35           # 忽略左右各 35px 内的边（UI 边框）
PEAK_RATIO = 0.35          # 强边阈值 = 最大梯度 * 0.35
CLUSTER_GAP = 4            # 间距 <= 4px 的相邻峰值聚成一条边
PAIR_MIN = 40              # 拼图宽度下限（像素）
PAIR_MAX = 70              # 拼图宽度上限（像素）
FALLBACK_CONF_DIV = 300    # 回退分支的置信度归一化分母


def detect_gap(bg_path) -> dict:
    """识别背景图中的缺口位置。

    返回 {'gap_x', 'right', 'width', 'confidence', 'edges', 'method'}。
    识别失败时 gap_x 为 None、confidence 为 0。
    """
    from PIL import Image

    im = Image.open(bg_path).convert("RGB")
    w, h = im.size
    px = im.load()

    ys = list(range(int(h * SAMPLE_BAND[0]), int(h * SAMPLE_BAND[1]),
                    max(1, h // SAMPLE_STEPS)))
    if not ys:
        return {"gap_x": None, "confidence": 0, "edges": [], "method": "no-sample"}

    col_avg = []
    for x in range(w):
        rs = [px[x, y][0] for y in ys]
        gs = [px[x, y][1] for y in ys]
        bs = [px[x, y][2] for y in ys]
        n = len(ys)
        col_avg.append((sum(rs) / n, sum(gs) / n, sum(bs) / n))

    grad = []
    for x in range(1, w):
        a, b = col_avg[x - 1], col_avg[x]
        grad.append(abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2]))
    if not grad:
        return {"gap_x": None, "confidence": 0, "edges": [], "method": "no-grad"}

    mx = max(grad)
    peak_thr = mx * PEAK_RATIO
    peaks = [x + 1 for x, g in enumerate(grad)
             if g >= peak_thr and EDGE_MARGIN < x + 1 < w - EDGE_MARGIN]
    if not peaks:
        return {"gap_x": None, "confidence": 0, "edges": [], "method": "no-peaks"}

    edges: list[list[int]] = []
    for p in peaks:
        if not edges or p - edges[-1][-1] > CLUSTER_GAP:
            edges.append([p])
        else:
            edges[-1].append(p)
    centers = [sum(e) // len(e) for e in edges]

    best = None
    for i, a in enumerate(centers):
        for b in centers[i + 1:]:
            if not (PAIR_MIN <= b - a <= PAIR_MAX):
                continue
            inner = grad[a:b - 1] if b - 1 > a else []
            inner_avg = sum(inner) / len(inner) if inner else mx
            score = mx - inner_avg          # 内部纹理越低分越高
            if best is None or score > best[0]:
                best = (score, a, b)

    if best:
        score, a, b = best
        return {"gap_x": a, "right": b, "width": b - a,
                "confidence": round(min(1.0, score / max(1, mx)), 3),
                "edges": centers[:8], "method": "pair"}

    return {"gap_x": centers[0], "right": None, "width": None,
            "confidence": round(min(1.0, mx / FALLBACK_CONF_DIV), 3),
            "edges": centers[:8], "method": "fallback-left"}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="识别验证码背景图中的缺口位置")
    ap.add_argument("images", nargs="+", help="背景图路径")
    ap.add_argument("--min-conf", type=float, default=config.GAP_MIN_CONF,
                    help=f"低于此置信度视为不可用（默认 {config.GAP_MIN_CONF}）")
    a = ap.parse_args(argv)
    for f in a.images:
        r = detect_gap(f)
        usable = (r.get("method") == "pair"
                  and (r.get("confidence") or 0) >= a.min_conf)
        print(f"{f}\n  {r}\n  可用: {usable}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
