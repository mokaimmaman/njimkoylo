#!/usr/bin/env python3
"""Detect 'erased text boxes' = flat uniform rectangles in cleaned images."""
from __future__ import annotations
import json, sys
from pathlib import Path
import numpy as np
from PIL import Image, ImageFilter

def flood_flat_boxes(im: Image.Image, max_size=120, min_w=18, min_h=10, tol=8):
    """Find flat colored rectangles via connected components of near-identical pixels."""
    a = np.asarray(im.convert('RGB'), dtype=np.int16)
    h, w = a.shape[:2]
    # quantize to reduce noise
    q = (a // 4) * 4
    seen = np.zeros((h, w), dtype=bool)
    boxes = []
    # simple scan-line union-find-lite via growing
    from collections import deque
    for y in range(0, h, 1):
        for x in range(0, w, 1):
            if seen[y, x]:
                continue
            col = q[y, x]
            dq = deque([(x, y)])
            seen[y, x] = True
            x0 = x1 = x; y0 = y1 = y; n = 0
            too_big = False
            while dq:
                cx, cy = dq.pop()
                n += 1
                if cx < x0: x0 = cx
                if cx > x1: x1 = cx
                if cy < y0: y0 = cy
                if cy > y1: y1 = cy
                if (x1-x0) > max_size or (y1-y0) > max_size or n > max_size*max_size:
                    too_big = True
                    break
                for dx, dy in ((1,0),(-1,0),(0,1),(0,-1)):
                    nx, ny = cx+dx, cy+dy
                    if 0 <= nx < w and 0 <= ny < h and not seen[ny, nx]:
                        if np.all(np.abs(q[ny, nx] - col) <= tol):
                            seen[ny, nx] = True
                            dq.append((nx, ny))
            if not too_big:
                bw, bh = x1-x0+1, y1-y0+1
                fill = n / (bw*bh)
                if min_w <= bw <= max_size and min_h <= bh <= max_size and fill >= 0.75:
                    boxes.append({"x": int(x0), "y": int(y0), "w": int(bw), "h": int(bh),
                                  "fill": round(float(fill),2),
                                  "color": tuple(int(c) for c in col)})
    return boxes

def main():
    meta = json.load(open('proto/meta.json', encoding='utf-8'))
    out = []
    for m in meta:
        p = Path(m['local'])
        im = Image.open(p).convert('RGB')
        boxes = flood_flat_boxes(im)
        # filter: aspect-ratio of text bar (w >= 1.4*h), reasonable size
        bars = [b for b in boxes if b['w'] >= 1.4*b['h'] and 20 <= b['h'] <= 90 and 30 <= b['w'] <= 420]
        bars.sort(key=lambda b: (b['y'], b['x']))
        out.append({"label": m['label'], "file": str(p), "n_bars": len(bars), "bars": bars[:40]})
        print(f"{m['label']:16s} {im.size} bars={len(bars):2d}  "
              + " | ".join(f"({b['x']},{b['y']},{b['w']}x{b['h']})" for b in bars[:4]))
    json.dump(out, open('proto/boxes_raw.json','w',encoding='utf-8'), ensure_ascii=False, indent=2)

if __name__ == '__main__':
    main()
