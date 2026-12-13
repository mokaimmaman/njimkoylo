#!/usr/bin/env python3
"""Multi-strategy box detection; each strategy returns candidate rects."""
import json
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont

def strategy_white_blobs(im, min_w=60, min_h=18, max_h=90, thresh=235):
    """Detect near-white or near-uniform color blobs."""
    a = np.asarray(im.convert('RGB'), dtype=np.uint8)
    h, w = a.shape[:2]
    g = a.mean(axis=2)
    cands = []
    # white blobs
    white = g > thresh
    # also near-dark
    dark = g < 30
    for mask, tag in ((white, 'white'), (dark, 'dark')):
        # row-run approach
        for y in range(h):
            row = mask[y]
            if not row.any(): continue
            idx = np.where(row)[0]
            splits = np.where(np.diff(idx) > 3)[0]
            for gp in np.split(idx, splits+1):
                if len(gp) < min_w: continue
                cands.append((tag, int(gp[0]), y, int(gp[-1]-gp[0]+1), 1))
    # merge vertically
    cands.sort(key=lambda c: (c[0], c[2], c[1]))
    merged = []
    for tag, x, y, ww, hh in cands:
        placed = False
        for i, m in enumerate(merged):
            if m['tag'] == tag and m['y'] + m['h'] >= y and m['y'] <= y + hh:
                # overlap check
                if not (m['x'] + m['w'] < x - 4 or m['x'] > x + ww + 4):
                    nx0 = min(m['x'], x); ny0 = min(m['y'], y)
                    nx1 = max(m['x'] + m['w'], x + ww); ny1 = max(m['y'] + m['h'], y + hh)
                    merged[i] = {'tag': tag, 'x': nx0, 'y': ny0, 'w': nx1 - nx0, 'h': ny1 - ny0}
                    placed = True
                    break
        if not placed:
            merged.append({'tag': tag, 'x': x, 'y': y, 'w': ww, 'h': hh})
    return [m for m in merged if min_h <= m['h'] <= max_h and min_w <= m['w'] <= 460 and m['h'] >= min_h]

def strategy_edge_boxes(im, min_w=60, min_h=18, max_h=90):
    """Detect rectangular borders (thin lines) enclosing flat interior."""
    try:
        import cv2
    except ImportError:
        return []
    a = np.asarray(im.convert('RGB'), dtype=np.uint8)
    gray = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 50, 150)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if not (min_w <= w <= 460 and min_h <= h <= max_h): continue
        peri = cv2.arcLength(c, True)
        approx = cv2.approxPolyDP(c, 0.02*peri, True)
        if 4 <= len(approx) <= 8:
            out.append({'x': int(x), 'y': int(y), 'w': int(w), 'h': int(h)})
    return out

def main():
    meta = json.load(open('proto/meta.json', encoding='utf-8'))
    debug = meta[:3]
    for m in debug:
        p = Path(m['local'])
        im = Image.open(p).convert('RGB')
        b1 = strategy_white_blobs(im)
        b2 = strategy_edge_boxes(im)
        print(f"\n{m['label']} {im.size}")
        print(f"  white blobs: {len(b1)}")
        for b in b1[:8]:
            print(f"    {b['tag']} ({b['x']},{b['y']}) {b['w']}x{b['h']}")
        print(f"  edge boxes: {len(b2)}")
        for b in b2[:8]:
            print(f"    ({b['x']},{b['y']}) {b['w']}x{b['h']}")

if __name__ == '__main__':
    main()
