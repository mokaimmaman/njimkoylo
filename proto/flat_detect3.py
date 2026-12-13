#!/usr/bin/env python3
"""Final: flat detection + strict uniformity + exclude photo-like regions."""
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

def components(mask, min_area=150, max_dim=520):
    from collections import deque
    h, w = mask.shape
    seen = np.zeros((h, w), bool); out=[]
    for (y, x) in np.argwhere(mask):
        if seen[y, x]: continue
        dq=deque([(x,y)]); seen[y,x]=True
        x0=x1=x; y0=y1=y; n=0
        while dq:
            cx,cy=dq.pop(); n+=1
            if cx<x0: x0=cx
            if cx>x1: x1=cx
            if cy<y0: y0=cy
            if cy>y1: y1=cy
            if (x1-x0+1)>max_dim or (y1-y0+1)>max_dim:
                n = -1; break
            for dx, dy in ((1,0),(-1,0),(0,1),(0,-1)):
                nx,ny=cx+dx,cy+dy
                if 0<=nx<w and 0<=ny<h and mask[ny,nx] and not seen[ny,nx]:
                    seen[ny,nx]=True; dq.append((nx,ny))
        if n>=min_area:
            out.append({'x':int(x0),'y':int(y0),'w':int(x1-x0+1),'h':int(y1-y0+1),
                        'area':n,'fill':round(n/((x1-x0+1)*(y1-y0+1)),2)})
    return out

def is_photo_like(img, box):
    """Reject boxes whose crop is *not* truly uniform (photo/anti-aliased text)."""
    a = np.asarray(img.convert('RGB'), dtype=np.float32)
    x,y,w,h = box['x'], box['y'], box['w'], box['h']
    crop = a[max(0,y):y+h, max(0,x):x+w]
    if crop.size == 0: return True
    # uniform: std per-channel < 3, median-based flatness
    s = crop.reshape(-1, 3).std(axis=0)
    if s.max() > 4.0: return True
    # reject if too tiny in height (likely line edge)
    if h < 13: return True
    return False

def detect(path, std_thr=1.4, min_area=180, min_w=30, min_h=13, max_h=150):
    im = Image.open(path).convert('RGB')
    g = np.asarray(im.convert('L'), dtype=np.float64)
    sd = local_std(g, r=2)
    comps = components(sd < std_thr, min_area=min_area, max_dim=520)
    keep=[]
    for c in comps:
        if not (min_w <= c['w'] <= 520 and min_h <= c['h'] <= max_h): continue
        if c['fill'] < 0.70: continue
        if c['w'] < 1.15*c['h']: continue
        if is_photo_like(im, c): continue
        # must not span >85% of image width (whole-area fill)
        if c['w'] > 0.88*im.size[0]: continue
        keep.append(c)
    keep.sort(key=lambda c: (c['y'], c['x']))
    return im, keep

def annotate(im, boxes, dst):
    out = im.copy().convert('RGBA')
    ov = Image.new('RGBA', out.size, (0,0,0,0))
    d = ImageDraw.Draw(ov)
    for i, b in enumerate(boxes):
        d.rectangle([b['x'], b['y'], b['x']+b['w']-1, b['y']+b['h']-1],
                    outline=(255,0,0,255), width=3)
        d.rectangle([b['x'], b['y']-14, b['x']+22, b['y']], fill=(255,0,0,180))
        d.text((b['x']+3, b['y']-13), str(i+1), fill=(255,255,255,255))
    Image.alpha_composite(out, ov).convert('RGB').save(dst)

if __name__ == '__main__':
    meta = json.load(open('proto/meta.json', encoding='utf-8'))
    Path('proto/dbg').mkdir(exist_ok=True)
    res=[]
    for m in meta:
        im, boxes = detect(m['local'])
        annotate(im, boxes, f"proto/dbg/v3_{m['label']}.png")
        res.append({'label':m['label'],'file':m['local'],'size':im.size,'boxes':boxes})
        print(f"{m['label']:16s} {im.size} boxes={len(boxes):2d}  " +
              " | ".join(f"({b['x']},{b['y']},{b['w']}x{b['h']})" for b in boxes[:5]))
    json.dump(res, open('proto/boxes_v3.json','w',encoding='utf-8'), ensure_ascii=False, indent=2)
