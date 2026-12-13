#!/usr/bin/env python3
"""Improved flat-patch detector tuned for erased text areas."""
import json
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw

def local_std(gray, r=2):
    h, w = gray.shape
    pad = np.pad(gray.astype(np.float64), r, mode='edge')
    c1 = np.zeros((h+2*r+1, w+2*r+1)); c2 = np.zeros_like(c1)
    np.cumsum(np.cumsum(pad, 0), 1, out=c1[1:,1:])
    np.cumsum(np.cumsum(pad*pad, 0), 1, out=c2[1:,1:])
    k = 2*r+1
    def box(c): return c[k:k+h, k:k+w]-c[0:h, k:k+w]-c[k:k+h, 0:w]+c[0:h, 0:w]
    n = k*k
    s1 = box(c1); s2 = box(c2)
    mean = s1/n
    return np.sqrt(np.maximum(s2/n - mean*mean, 0.0))

def components(mask, min_area=150, max_dim=None):
    from collections import deque
    h, w = mask.shape
    seen = np.zeros((h, w), bool); out=[]
    todo = np.argwhere(mask)
    for (y, x) in todo:
        if seen[y, x]: continue
        dq = deque([(x, y)]); seen[y, x]=True
        x0=x1=x; y0=y1=y; n=0
        while dq:
            cx, cy = dq.pop(); n+=1
            if cx<x0: x0=cx
            if cx>x1: x1=cx
            if cy<y0: y0=cy
            if cy>y1: y1=cy
            if max_dim and (x1-x0+1 > max_dim or y1-y0+1 > max_dim): n=-1; break
            for dx, dy in ((1,0),(-1,0),(0,1),(0,-1)):
                nx, ny = cx+dx, cy+dy
                if 0<=nx<w and 0<=ny<h and mask[ny,nx] and not seen[ny,nx]:
                    seen[ny,nx]=True; dq.append((nx,ny))
        if n >= min_area:
            out.append({'x':int(x0),'y':int(y0),'w':int(x1-x0+1),'h':int(y1-y0+1),
                        'area':n,'fill':round(n/((x1-x0+1)*(y1-y0+1)),2)})
    return out

def detect(path, std_thr=1.4, min_area=150, min_w=25, min_h=12, max_h=140):
    im = Image.open(path).convert('RGB')
    g = np.asarray(im.convert('L'), dtype=np.float64)
    sd = local_std(g, r=2)
    mask = sd < std_thr
    comps = components(mask, min_area=min_area, max_dim=520)
    keep=[]
    for c in comps:
        if not (min_w <= c['w'] <= 520 and min_h <= c['h'] <= max_h): continue
        if c['fill'] < 0.68: continue
        if c['w'] < 1.08*c['h']: continue
        keep.append(c)
    keep.sort(key=lambda c: (c['y'], c['x']))
    return im, keep

def annotate(im, boxes, dst):
    out = im.copy().convert('RGBA')
    overlay = Image.new('RGBA', out.size, (0,0,0,0))
    d = ImageDraw.Draw(overlay)
    for i, b in enumerate(boxes):
        d.rectangle([b['x'], b['y'], b['x']+b['w']-1, b['y']+b['h']-1],
                    outline=(255,0,0,255), width=3)
        d.text((b['x']+3, b['y']+2), str(i+1), fill=(255,0,0,255))
    Image.alpha_composite(out, overlay).convert('RGB').save(dst)

if __name__ == '__main__':
    import sys
    meta = json.load(open('proto/meta.json', encoding='utf-8'))
    res=[]
    Path('proto/dbg').mkdir(exist_ok=True)
    for m in meta:
        im, boxes = detect(m['local'])
        annotate(im, boxes, f"proto/dbg/{m['label']}.png")
        res.append({'label': m['label'], 'file': m['local'], 'size': im.size, 'boxes': boxes})
        print(f"{m['label']:16s} {im.size} boxes={len(boxes):2d}  " +
              " | ".join(f"({b['x']},{b['y']},{b['w']}x{b['h']})" for b in boxes[:5]))
    json.dump(res, open('proto/boxes_final.json','w',encoding='utf-8'), ensure_ascii=False, indent=2)
