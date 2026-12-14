#!/usr/bin/env python3
"""
translate_images.py — চীনা লেখার জায়গায় ইংরেজি বসাও (OCR-বাক্স ভিত্তিক, নিখুঁত)
================================================================================

কীভাবে কাজ করে
---------------
``remove_chinese_text.py --save-boxes`` যে ``text_boxes.json`` বানায়, তাতে **প্রতিটি
ছবির প্রতিটি চীনা লেখার** সঠিক পলিগন/বাক্স/লেখা থাকে। এই স্ক্রিপ্ট সেই ডেটা
ব্যবহার করে:

1. প্রতিটি লেখা **অভিধানে** খোঁজে (`dictionary.py`)
2. **wholesale/promo** হলে (``None``) → কিছু আঁকে না (জায়গা ফাঁকা থাকে) ✅
3. **পণ্যের বৈশিষ্ট্য** হলে ইংরেজি আঁকে:
   - বাক্সের মাপ অনুযায়ী **ফন্ট অটো-ফিট** (DejaVuSans-Bold)
   - ব্যাকগ্রাউন্ডের উজ্জ্বলতা দেখে **কালো/সাদা** লেখা
   - বাক্সের ভেতরে **কেন্দ্রে** বসায়
4. নতুন WebP সেভ করে: ``translated-images/img_<sha>.webp``

ব্যবহার
-------
::

    python3 translate_images.py \\
        --boxes output/text_boxes.json \\
        --image-dir cleaned-images \\
        --out-dir translated-images

    # শুধু ১০টি ছবি টেস্ট করতে
    python3 translate_images.py --boxes output/text_boxes.json --limit 10

    # কেবল সাদৃশ্য যাচাই — আঁকা ছবি না, প্রতিটি সিদ্ধান্ত দেখাও
    python3 translate_images.py --boxes output/text_boxes.json --dry-run
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import pathlib
import sys
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# অভিধান একই ফোল্ডারে
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
try:
    import audit_translate_dict as D  # type: ignore
except ImportError:
    import dictionary as D  # type: ignore

FONT_SEARCH = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def find_font() -> str:
    for p in FONT_SEARCH:
        if pathlib.Path(p).is_file():
            return p
    raise FileNotFoundError("কোনো বোল্ড sans-serif ফন্ট পাওয়া যায়নি — apt install fonts-dejavu")


def _wrap(text: str, lines_wanted: int) -> List[str]:
    """Split an English string into `lines_wanted` roughly equal word groups."""
    words = text.split()
    if lines_wanted <= 1 or len(words) <= 1:
        return [text]
    per = max(1, (len(words) + lines_wanted - 1) // lines_wanted)
    out = [" ".join(words[i:i + per]) for i in range(0, len(words), per)]
    return out


def layout_font(
    draw: ImageDraw.ImageDraw, text: str, max_w: int, max_h: int, max_px: int = 48
) -> Tuple[ImageFont.FreeTypeFont, List[str], int, int]:
    """Largest readable font for the box, wrapping onto 1-3 lines when that helps.

    A long English label in a short OCR box (e.g. 'Waterproof rating' in 83x20 px)
    cannot fit on one line and used to shrink to 7 px - unreadable. Wrapping lets the
    glyphs stay large. Returns (font, lines, text_w, text_h).
    """
    font_path = find_font()
    pad = max(2, int(0.06 * min(max_w, max_h)))
    aw, ah = max(1, max_w - 2 * pad), max(1, max_h - 2 * pad)
    words = text.split()

    best = None  # (size, font, lines, w, h)
    for n_lines in (1, 2, 3):
        if n_lines > len(words):
            break
        lines = _wrap(text, n_lines)
        gap = 1
        for size in range(min(int(ah / max(1, n_lines)) + 4, max_px), 6, -1):
            f = ImageFont.truetype(font_path, size)
            widths, height = [], 0
            for ln in lines:
                bb = draw.textbbox((0, 0), ln, font=f)
                widths.append(bb[2] - bb[0])
                height += bb[3] - bb[1] + gap
            height -= gap
            if max(widths) <= aw and height <= ah:
                if best is None or size > best[0]:
                    best = (size, f, lines, max(widths), height)
                break
        # a one-line fit is only beaten by a wrap if the wrap is meaningfully bigger
        if best and n_lines == 1 and best[0] >= 10:
            break

    if best:
        return best[1], best[2], best[3], best[4]

    f = ImageFont.truetype(font_path, 7)
    bb = draw.textbbox((0, 0), text, font=f)
    return f, [text], bb[2] - bb[0], bb[3] - bb[1]


def contrasting_ink(bg_rgb: Tuple[int, int, int]) -> Tuple[int, int, int]:
    """উজ্জ্বল বাক্সে কালো, অন্ধকারে সাদা।"""
    lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
    return (16, 18, 24) if lum > 135 else (246, 247, 250)


def _median_rgb(arr: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> Optional[Tuple[int, int, int]]:
    crop = arr[max(0, y0):max(0, y1), max(0, x0):max(0, x1)].reshape(-1, 3)
    if crop.size == 0:
        return None
    med = np.median(crop, axis=0)
    return (int(med[0]), int(med[1]), int(med[2]))


def median_bg(arr: np.ndarray, box: List[float]) -> Tuple[int, int, int]:
    """Background colour behind a text box.

    Take the median of the OUTER RING around the box (the panel colour the text sat on)
    rather than the interior: the interior has just been inpainted and may still hold
    remnants of the original Latin banner (that made black-on-black text in the toy
    prototype). Falls back to the interior when the ring is unavailable.
    """
    x, y, w, h = [int(round(v)) for v in box]
    H, W = arr.shape[:2]
    ring = max(3, int(round(min(w, h) * 0.28)))

    # Build a picture of the panel around the box: a ring OUTSIDE the box only, so neither
    # the (inpainted) interior nor the original glyphs inside can bias the colour.
    yy, xx = np.mgrid[0:H, 0:W]
    outside = ((xx >= x - ring) & (xx < x + w + ring) &
               (yy >= y - ring) & (yy < y + h + ring))
    inside = (xx >= x) & (xx < x + w) & (yy >= y) & (yy < y + h)
    mask = outside & ~inside
    ring_px = arr[mask]
    if ring_px.size:
        # dominant colour (mode after 24-level quantisation) - a leftover black banner
        # beside the box must not drag the answer to black
        q = (ring_px // 24 * 24).astype(np.int16)
        keys, counts = np.unique(q, axis=0, return_counts=True)
        dom = keys[int(np.argmax(counts))]
        sel = ring_px[np.all(np.abs(q - dom) <= 12, axis=1)]
        if sel.size:
            med = np.median(sel, axis=0)
            return (int(med[0]), int(med[1]), int(med[2]))
        return (int(dom[0]), int(dom[1]), int(dom[2]))

    inner = _median_rgb(arr, x + 2, y + 2, x + w - 2, y + h - 2)
    if inner is not None:
        return inner
    return (255, 255, 255)


def local_contrast(arr: np.ndarray, box: List[float]) -> float:
    """Std-dev of luminance around the box: high on busy photos, low on flat panels."""
    x, y, w, h = [int(round(v)) for v in box]
    H, W = arr.shape[:2]
    pad = max(4, int(round(min(w, h) * 0.4)))
    crop = arr[max(0, y - pad):min(H, y + h + pad), max(0, x - pad):min(W, x + w + pad)]
    if crop.size == 0:
        return 0.0
    lum = 0.299 * crop[..., 0] + 0.587 * crop[..., 1] + 0.114 * crop[..., 2]
    return float(lum.std())


def _overlap_ratio(a: List[float], b: List[float]) -> float:
    """Intersection over the smaller box area (0 = disjoint, 1 = fully covered)."""
    ax0, ay0 = a[0], a[1]
    ax1, ay1 = a[0] + max(1.0, a[2]), a[1] + max(1.0, a[3])
    bx0, by0 = b[0], b[1]
    bx1, by1 = b[0] + max(1.0, b[2]), b[1] + max(1.0, b[3])
    ix = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    iy = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = ix * iy
    small = min(max(1.0, a[2]) * max(1.0, a[3]), max(1.0, b[2]) * max(1.0, b[3]))
    return inter / small


def _drop_overlapping(regions: List[Dict[str, Any]], threshold: float = 0.45) -> List[Dict[str, Any]]:
    """Keep only one box where OCR produced duplicates on the same spot.

    Two glyphs drawn into the same area collide and become unreadable, so the smaller
    (lower-information) box of an overlapping pair is discarded.
    """
    kept: List[Dict[str, Any]] = []
    for reg in sorted(regions, key=lambda r: -(float(r["bbox"][2]) * float(r["bbox"][3]))):
        box = reg.get("bbox") or [0, 0, 0, 0]
        if any(_overlap_ratio(box, k["bbox"]) > threshold for k in kept):
            continue
        kept.append(reg)
    return kept


def render_image(
    src: pathlib.Path,
    record: Dict[str, Any],
    dst: pathlib.Path,
    quality: int = 82,
    min_conf: float = 0.55,
    dry_run: bool = False,
    max_bytes: int = 60000,
) -> Dict[str, Any]:
    """একটি ছবিতে সব অনুবাদ বসাও; বিস্তারিত লগ ফেরত দাও।"""
    stat = {
        "src": str(src),
        "dst": str(dst),
        "regions": len(record.get("regions", [])),
        "translated": 0,
        "skipped_wholesale": 0,
        "skipped_unknown": 0,
        "drawn": 0,
        "too_small": 0,
        "items": [],
    }
    if not src.is_file():
        stat["error"] = "src_missing"
        return stat

    im = Image.open(src).convert("RGB")
    arr = np.asarray(im)

    # Safety net: boxes are stored with the size of the image they were measured on.
    # If the WebP on disk differs (older runs, or a byte-cap resize), rescale so the
    # translations never land in the wrong place.
    rec_size = record.get("size") or [im.width, im.height]
    try:
        rw, rh = float(rec_size[0]), float(rec_size[1])
    except (TypeError, IndexError, ValueError):
        rw, rh = float(im.width), float(im.height)
    if rw > 0 and rh > 0 and (abs(rw - im.width) > 1 or abs(rh - im.height) > 1):
        kx, ky = im.width / rw, im.height / rh
        scaled: List[Dict[str, Any]] = []
        for reg in record.get("regions", []):
            b = list(reg.get("bbox") or [0, 0, 0, 0])
            nreg = dict(reg)
            nreg["bbox"] = [b[0] * kx, b[1] * ky, b[2] * kx, b[3] * ky]
            if reg.get("poly"):
                nreg["poly"] = [[pt[0] * kx, pt[1] * ky] for pt in reg["poly"]]
            scaled.append(nreg)
        record = dict(record)
        record["regions"] = scaled
        record["size"] = [im.width, im.height]
        stat["rescaled"] = [round(kx, 3), round(ky, 3)]
    dr = ImageDraw.Draw(im)
    drew = False

    regions = _drop_overlapping(record.get("regions", []))
    stat["regions_raw"] = len(record.get("regions", []))
    stat["regions_overlap_dropped"] = stat["regions"] - len(regions)
    stat["regions"] = len(regions)

    for reg in regions:
        zh = (reg.get("text") or "").strip()
        if not zh:
            continue
        en = D.translate(zh)
        box = reg.get("bbox") or [0, 0, 0, 0]
        item = {"zh": zh, "en": en, "box": box}

        if en is None:
            if D.is_wholesale(zh):
                stat["skipped_wholesale"] += 1
                item["why"] = "wholesale (erase only)"
            else:
                stat["skipped_unknown"] += 1
                item["why"] = "unknown (erase only)"
            stat["items"].append(item)
            continue

        stat["translated"] += 1
        w, h = int(round(box[2])), int(round(box[3]))
        # খুব ছোট বাক্সে লেখা আঁকলে অপাঠ্য — বাদ দিই
        if w < 22 or h < 10:
            stat["too_small"] += 1
            item["why"] = "box too small"
            stat["items"].append(item)
            continue
        # a legibility floor: below 9 px the label is noise, and leaving the area blank
        # looks far better than a smudge
        if layout_font(ImageDraw.Draw(Image.new("RGB", (8, 8))), en, w, h)[0].size < 9:
            stat["too_small"] += 1
            item["why"] = "would be <9px (left blank)"
            stat["items"].append(item)
            continue

        font, lines, tw, th = layout_font(dr, en, w, h)
        bg = median_bg(arr, box)
        ink = contrasting_ink(bg)

        # centre the whole block (1-3 lines) inside the original OCR box
        gap = max(1, font.size // 8)
        block_h = th + gap * (len(lines) - 1)
        cursor_y = box[1] + (h - block_h) / 2.0
        text_w = max(dr.textbbox((0, 0), ln, font=font)[2] for ln in lines)

        # Busy photo background (busy = high luminance variance around the box): a plain
        # fill can vanish, so outline the glyphs in the opposite colour.
        busy = local_contrast(arr, box) > 38
        outline = (246, 247, 250) if ink == (16, 18, 24) else (16, 18, 24)
        item.update({"font": font.size, "lines": lines, "bg": bg, "ink": ink, "outline": busy})
        if not dry_run:
            for ln in lines:
                bb = dr.textbbox((0, 0), ln, font=font)
                lx = int(round(box[0] + (w - (bb[2] - bb[0])) / 2 - bb[0]))
                ly = int(round(cursor_y - bb[1]))
                if busy:
                    dr.text((lx, ly), ln, font=font, fill=ink,
                            stroke_width=max(1, font.size // 11), stroke_fill=outline)
                else:
                    dr.text((lx, ly), ln, font=font, fill=ink)
                cursor_y += (bb[3] - bb[1]) + gap
            drew = True
        stat["drawn"] += 1
        stat["items"].append(item)

    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if drew:
            # Honour the same per-image byte budget as save_cleaned_webp(): without it the
            # PIL re-save at quality 82 let 120 of 900 images exceed 46 KB (up to 89 KB),
            # which quietly ate ~1 MB of jsDelivr headroom.
            data = None
            for q_try in (quality, 78, 74, 70, 66):
                buf = io.BytesIO()
                im.save(buf, "WEBP", quality=q_try, method=4)
                data = buf.getvalue()
                if len(data) <= max_bytes:
                    stat["quality_used"] = q_try
                    break
            if data is not None and len(data) > max_bytes and max(im.size) > 600:
                small = im.resize((int(round(im.width * 600 / max(im.size))),
                                   int(round(im.height * 600 / max(im.size)))),
                                  Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                small.save(buf, "WEBP", quality=68, method=4)
                data = buf.getvalue()
                stat["downscaled_to"] = small.size
            if data is not None:
                dst.write_bytes(data)
                stat["bytes"] = len(data)
            stat["saved"] = True
        else:
            stat["saved"] = False
    return stat


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Render English into cleaned-image text boxes")
    ap.add_argument("--boxes", required=True, help="text_boxes.json from --save-boxes")
    ap.add_argument("--image-dir", default="cleaned-images", help="folder with cleaned WebP files")
    ap.add_argument("--out-dir", default="translated-images", help="output folder for translated WebP")
    ap.add_argument("--limit", type=int, default=0, help="only first N images (0 = all)")
    ap.add_argument("--quality", type=int, default=82, help="WebP quality (default 82)")
    ap.add_argument("--dry-run", action="store_true", help="log decisions, write nothing")
    ap.add_argument("--report", default="", help="CSV report path (default <out-dir>/translation_report.csv)")
    ap.add_argument("--json-report", default="", help="JSON report path")
    args = ap.parse_args(argv)

    box_path = pathlib.Path(args.boxes)
    if not box_path.is_file():
        print(f"❌ text_boxes.json পাওয়া যায়নি: {box_path}", file=sys.stderr)
        print("   আগে চালান: python3 remove_chinese_text.py --save-boxes ...", file=sys.stderr)
        return 2

    boxes: Dict[str, Dict[str, Any]] = json.loads(box_path.read_text(encoding="utf-8"))
    items = sorted(boxes.items())
    if args.limit > 0:
        items = items[: args.limit]

    img_dir = pathlib.Path(args.image_dir)
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    stats: List[Dict[str, Any]] = []
    for url, rec in items:
        fname = rec.get("filename") or ""
        src = img_dir / fname
        dst = out_dir / fname
        st = render_image(src, rec, dst, quality=args.quality, dry_run=args.dry_run)
        st["url"] = url
        stats.append(st)
        print(
            f"  {fname[:34]:34s} regions={st['regions']:2d} "
            f"en={st['translated']:2d} drawn={st['drawn']:2d} "
            f"ws={st['skipped_wholesale']:2d} unk={st['skipped_unknown']:2d}"
            + ("  [DRY]" if args.dry_run else "")
        )

    # সারসংক্ষেপ
    tot_reg = sum(s["regions"] for s in stats)
    tot_drawn = sum(s["drawn"] for s in stats)
    tot_ws = sum(s["skipped_wholesale"] for s in stats)
    tot_unk = sum(s["skipped_unknown"] for s in stats)
    saved = sum(1 for s in stats if s.get("saved"))
    print("\n" + "=" * 66)
    print(f"ছবি        : {len(stats)}  (সেভ হয়েছে: {saved})")
    print(f"মোট লেখা    : {tot_reg}")
    print(f"ইংরেজি আঁকা : {tot_drawn}")
    print(f"wholesale   : {tot_ws}  (শুধু মুছে ফেলা, কিছু আঁকা হয়নি)")
    print(f"অজানা       : {tot_unk}  (অভিধানে নেই — ফাঁকা রাখা হয়েছে)")
    print(f"সেভ লোকেশন : {out_dir}")
    print("=" * 66)

    # রিপোর্ট
    rep_path = pathlib.Path(args.report) if args.report else (out_dir / "translation_report.csv")
    rep_path.parent.mkdir(parents=True, exist_ok=True)
    with rep_path.open("w", encoding="utf-8-sig", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["image", "original_url", "chinese", "english", "box", "font", "drawn", "reason"])
        for s in stats:
            for it in s["items"]:
                wr.writerow([
                    pathlib.Path(s["src"]).name,
                    s.get("url", ""),
                    it["zh"], it.get("en") or "",
                    ",".join(f"{v:.0f}" for v in it.get("box", [])),
                    it.get("font", ""),
                    "yes" if it.get("pos") else "no",
                    it.get("why", ""),
                ])
    print(f"রিপোর্ট -> {rep_path}")

    if args.json_report:
        pathlib.Path(args.json_report).write_text(
            json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print(f"JSON -> {args.json_report}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
