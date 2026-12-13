#!/usr/bin/env python3
"""End-to-end prototype: flat-box detection + ordered-alignment + dictionary translation."""
import json, sys
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont
sys.path.insert(0, 'proto')
import dictionary as D
from flat_detect2 import detect  # loosen (flat_detect2) - best recall

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

def fit_font(draw, text, box_w, box_h, max_px=40):
    pad = 3
    aw, ah = box_w - 2*pad, box_h - 2*pad
    for size in range(min(ah, max_px), 7, -1):
        f = ImageFont.truetype(FONT_BOLD, size)
        bb = draw.textbbox((0, 0), text, font=f)
        if (bb[2]-bb[0]) <= aw and (bb[3]-bb[1]) <= ah:
            return f, bb
    f = ImageFont.truetype(FONT_BOLD, 8)
    return f, draw.textbbox((0, 0), text, font=f)

def text_color(rgb):
    lum = 0.299*rgb[0] + 0.587*rgb[1] + 0.114*rgb[2]
    return (15, 18, 25) if lum > 140 else (248, 248, 248)

def align_and_render(im: Image.Image, zh_list: list, bars: list):
    """Return (rendered_image, detailed_plan).

    Strategy: sort both by vertical position and match sequentially.
    Wholesale phrases are *skipped* (they were erased, need no English).
    """
    # Translate every Chinese phrase
    pairs = [(zh, D.translate(zh)) for zh in zh_list]
    translatable = [(zh, en) for zh, en in pairs if en]  # skip None (wholesale/unknown)
    # Map only translated ones to bars, in reading order
    bars_sorted = sorted(bars, key=lambda b: (b['y']//12, b['x']))  # bucket by row
    plan = []
    remaining = [en for _, en in translatable]
    unaccounted = []
    for i, bar in enumerate(bars_sorted):
        if i < len(remaining):
            plan.append((bar, remaining[i]))
        else:
            unaccounted.append(bar)
    # If more translations than bars, drop extra to unaccounted text list
    extra_texts = remaining[len(bars_sorted):]
    # Render
    out = im.copy()
    dr = ImageDraw.Draw(out)
    arr = np.asarray(im.convert('RGB'))
    results = []
    for bar, txt in plan:
        x,y,w,h = bar['x'], bar['y'], bar['w'], bar['h']
        crop = arr[max(0,y+2):y+h-2, max(0,x+2):x+w-2]
        if crop.size == 0: continue
        bg = tuple(int(v) for v in np.median(crop.reshape(-1,3), axis=0))
        f, bb = fit_font(dr, txt, w, h)
        tw = bb[2]-bb[0]; th = bb[3]-bb[1]
        tx = x + (w - tw)//2 - bb[0]
        ty = y + (h - th)//2 - bb[1]
        dr.text((tx, ty), txt, font=f, fill=text_color(bg))
        results.append({"bar": (x,y,w,h), "text": txt, "font": f.size})
    return out, results, {"total_zh":len(zh_list), "translations":len(translatable),
                         "bars":len(bars_sorted), "rendered":len(results),
                         "extra_texts":extra_texts}

if __name__ == '__main__':
    meta = json.load(open('proto/meta.json', encoding='utf-8'))
    Path('proto/out').mkdir(exist_ok=True)
    report = []
    for m in meta:
        im, bars = detect(m['local'])
        zh = [p.strip() for p in (m['text'] or '').split(' | ') if p.strip()]
        out, res, stats = align_and_render(im, zh, bars)
        dst = f"proto/out/{m['label']}.png"
        out.save(dst)
        report.append({"label":m['label'],"dst":dst,**stats})
        print(f"{m['label']:16s} zh={stats['total_zh']:2d}→en={stats['translations']:2d} bars={stats['bars']:2d} drawn={stats['rendered']:2d}")
    json.dump(report, open('proto/report.json','w',encoding='utf-8'), ensure_ascii=False, indent=2)
