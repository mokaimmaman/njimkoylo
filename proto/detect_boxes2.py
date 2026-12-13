#!/usr/bin/env python3
"""Detect candidate erased-text regions via sliding-window low-variance + edge-based merge."""
import json
from pathlib import Path
import numpy as np
from PIL import Image, ImageFilter, ImageDraw

def variance_map(gray: np.ndarray, win: int = 15) -> np.ndarray:
    """Local std-dev via box filter (fast)."""
    from numpy.lib.stride_tricks import sliding_window_view
    if gray.shape[0] < win or gray.shape[1] < win:
        return np.zeros_like(gray, dtype=np.float32)
    sw = sliding_window_view(gray, (win, win))
    return sw.std(axis=(-2, -1))

def find_flat_bands(im: Image.Image, min_std=5.0, min_h=14, max_h=80, min_w=40):
    """Rows where a horizontal band is nearly uniform => candidate text-strip area."""
    g = np.asarray(im.convert('L'), dtype=np.float32)
    h, w = g.shape
    vm = variance_map(g, 15)
    flat = vm < min_std
    boxes = []
    # merge flat pixels row-wise into runs, then stack into bands
    active = np.zeros((h, w), dtype=np.uint8)
    active[:flat.shape[0], :flat.shape[1]] = flat.astype(np.uint8)
    # close small gaps horizontally
    from scipy import ndimage  # may not exist
    return boxes

def find_flat_bands_np(im, min_std=6.0, min_h=16, max_h=90, min_w=50, tol=10):
    g = np.asarray(im.convert('L'), dtype=np.float32)
    h, w = g.shape
    # horizontal run of near-constant brightness at each row
    boxes = []
    # downsample for speed by 2
    im2 = im.resize((w//2, h//2), Image.NEAREST)
    a = np.asarray(im2.convert('RGB'), dtype=np.int16)
    H, W = a.shape[:2]
    # per-pixel: is this pixel part of a flat horizontal run >= min_w//2?
    flat_mask = np.ones((H, W), dtype=bool)
    # compute local variance with 9x9 box using cumulative sums
    r = 4
    pad = np.pad(a.mean(axis=2), r, mode='edge')
    csum = pad.cumsum(0).cumsum(1)
    csum2 = (pad**2).cumsum(0).cumsum(1)
    def boxsum(c, y0, y1, x0, x1):
        return c[y1, x1] - c[y0-1, x1] - c[y1, x0-1] + c[y0-1, x0-1]
    ys = np.arange(H); xs = np.arange(W)
    y0 = np.clip(ys, 0, H-1) + 0; x0 = np.clip(xs, 0, W-1) + 0
    # vectorised via slicing
    s1 = csum[r+1:r+1+H, r+1:r+1+W] - csum[0:H, r+1:r+1+W] - csum[r+1:r+1+H, 0:W] + csum[0:H, 0:W]
    s2 = csum2[r+1:r+1+H, r+1:r+1+W] - csum2[0:H, r+1:r+1+W] - csum2[r+1:r+1+H, 0:W] + csum2[0:H, 0:W]
    n = (2*r+1)**2
    mean = s1 / n
    var = np.maximum(s2 / n - mean**2, 0)
    std = np.sqrt(var)
    flat_mask = std < min_std
    # For each row, find maximal horizontal runs of flat
    for y in range(H):
        row = flat_mask[y]
        if not row.any(): continue
        # run-length
        idx = np.where(row)[0]
        splits = np.where(np.diff(idx) > 1)[0]
        groups = np.split(idx, splits+1)
        for gp in groups:
            if len(gp) < min_w: continue
            x0p, x1p = int(gp[0])*2, (int(gp[-1])+1)*2
            boxes.append((x0p, y*2, x1p-x0p, 2))
    # merge vertically overlapping boxes into bands
    boxes.sort(key=lambda b: (b[1], b[0]))
    merged = []
    used = [False]*len(boxes)
    for i, b in enumerate(boxes):
        if used[i]: continue
        x0, y0, ww, hh = b
        used[i] = True
        changed = True
        while changed:
            changed = False
            for j, c in enumerate(boxes):
                if used[j]: continue
                cx, cy, cw, ch = c
                if cy <= y0+hh and cy+ch >= y0 and not (cx+cw < x0-8 or cx > x0+ww+8):
                    nx0 = min(x0, cx); ny0 = min(y0, cy)
                    nx1 = max(x0+ww, cx+cw); ny1 = max(y0+hh, cy+ch)
                    if (nx1-nx0) <= 480 and (ny1-ny0) <= max_h:
                        x0, y0, ww, hh = nx0, ny0, nx1-nx0, ny1-ny0
                        used[j] = True
                        changed = True
        if min_h <= hh <= max_h and min_w <= ww <= 480:
            merged.append((x0, y0, ww, hh))
    return merged

def main():
    meta = json.load(open('proto/meta.json', encoding='utf-8'))
    out = []
    for m in meta:
        p = Path(m['local'])
        im = Image.open(p).convert('RGB')
        bars = find_flat_bands_np(im)
        bars.sort(key=lambda b: (b[1], b[0]))
        out.append({"label": m['label'], "file": str(p), "size": im.size, "bars": bars})
        print(f"{m['label']:16s} {im.size} bars={len(bars):2d}  " + " | ".join(f"({x},{y},{w}x{h})" for x,y,w,h in bars[:5]))
    json.dump(out, open('proto/boxes_raw2.json','w',encoding='utf-8'), ensure_ascii=False, indent=2)

if __name__ == '__main__':
    main()
