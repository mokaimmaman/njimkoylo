#!/usr/bin/env python3
"""Detect 'erased' patches: areas of *unnaturally* low local variance (synthetic fill)."""
import json
from pathlib import Path
import numpy as np
from PIL import Image

def local_std(gray: np.ndarray, r: int = 2) -> np.ndarray:
    """Box-filter std-dev over (2r+1)^2 window, via integral images."""
    h, w = gray.shape
    pad = np.pad(gray.astype(np.float64), r, mode='edge')
    c1 = np.zeros((h+2*r+1, w+2*r+1)); c2 = np.zeros_like(c1)
    np.cumsum(np.cumsum(pad, 0), 1, out=c1[1:,1:])
    np.cumsum(np.cumsum(pad*pad, 0), 1, out=c2[1:,1:])
    k = 2*r+1
    def box(c):
        return (c[k:k+h, k:k+w] - c[0:h, k:k+w] - c[k:k+h, 0:w] + c[0:h, 0:w])
    n = k*k
    s1 = box(c1); s2 = box(c2)
    mean = s1/n
    var = np.maximum(s2/n - mean*mean, 0.0)
    return np.sqrt(var)

def components(mask: np.ndarray, min_area: int = 200):
    """Simple BFS connected components."""
    from collections import deque
    h, w = mask.shape
    seen = np.zeros((h, w), bool)
    out = []
    for y in range(h):
        xs = np.where(mask[y] & ~seen[y])[0]
        for x in xs:
            if seen[y, x]: continue
            dq = deque([(x, y)]); seen[y, x] = True
            x0=x1=x; y0=y1=y; n=0
            while dq:
                cx, cy = dq.pop(); n += 1
                if cx<x0: x0=cx
                if cx>x1: x1=cx
                if cy<y0: y0=cy
                if cy>y1: y1=cy
                for dx, dy in ((1,0),(-1,0),(0,1),(0,-1)):
                    nx, ny = cx+dx, cy+dy
                    if 0<=nx<w and 0<=ny<h and mask[ny,nx] and not seen[ny,nx]:
                        seen[ny,nx]=True; dq.append((nx,ny))
            if n >= min_area:
                out.append({'x':int(x0),'y':int(y0),'w':int(x1-x0+1),'h':int(y1-y0+1),'area':n,
                            'fill':round(n/((x1-x0+1)*(y1-y0+1)),2)})
    return out

def detect(path, std_thr=1.2, min_area=250, min_w=25, min_h=10, max_h=120):
    im = Image.open(path).convert('RGB')
    g = np.asarray(im.convert('L'), dtype=np.float64)
    sd = local_std(g, r=2)
    mask = sd < std_thr
    comps = components(mask, min_area=min_area)
    keep = []
    for c in comps:
        if not (min_w <= c['w'] <= 500 and min_h <= c['h'] <= max_h): continue
        if c['fill'] < 0.72: continue
        if c['w'] < 1.15*c['h']: continue   # horizontal-ish (text bar)
        keep.append(c)
    keep.sort(key=lambda c: (c['y'], c['x']))
    return im.size, keep

if __name__ == '__main__':
    meta = json.load(open('proto/meta.json', encoding='utf-8'))
    res = []
    for m in meta:
        sz, boxes = detect(m['local'])
        res.append({'label': m['label'], 'file': m['local'], 'size': sz, 'boxes': boxes})
        print(f"{m['label']:16s} {sz} boxes={len(boxes):2d}  " +
              " | ".join(f"({b['x']},{b['y']},{b['w']}x{b['h']},f{b['fill']})" for b in boxes[:4]))
    json.dump(res, open('proto/flat_boxes.json','w',encoding='utf-8'), ensure_ascii=False, indent=2)
