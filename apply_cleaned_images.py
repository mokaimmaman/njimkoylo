#!/usr/bin/env python3
"""
apply_cleaned_images.py — লাইভ data/products.csv-এ ক্লিন/অনুবাদিত ছবির jsDelivr লিংক বসাও
========================================================================================

`output/cleaning_report.csv`-এ প্রতিটি ছবির ``Original URL -> Final URL (jsDelivr)``
ম্যাপিং আছে। এই স্ক্রিপ্ট সেটা ব্যবহার করে ``data/products.csv``-এর Image 1..5
সেলগুলোতে আসল চীনা ছবির বদলে cleaned/translated WebP বসায়।

ব্যবহার::

    python3 apply_cleaned_images.py                    # লিখবে (data/products.csv)
    python3 apply_cleaned_images.py --dry-run          # শুধু সারাংশ
    python3 apply_cleaned_images.py --only-translated  # যেগুলোতে ইংরেজি বসেছে শুধু সেগুলো

নিরাপত্তা:
  * চেনা URL-ই বদলাবে, বাকিগুলো হুবহু থাকবে
  * কোনো সেল খালি হবে না (empty-risk নেই)
  * ``--only-translated`` দিলে translation_report.csv দেখে শুধু ইংরেজিযুক্ত
    ছবিগুলো বদলাবে
"""

from __future__ import annotations

import argparse
import csv
import pathlib
import sys
from typing import Dict, List, Optional

ROOT = pathlib.Path(__file__).resolve().parent
DEFAULT_PRODUCTS = ROOT / "data" / "products.csv"
DEFAULT_REPORT = ROOT / "output" / "cleaning_report.csv"
DEFAULT_TRANSLATION = ROOT / "output" / "translation_report.csv"
IMAGE_COLS = [f"Image {i}" for i in range(1, 6)]


def load_mapping(report: pathlib.Path, only_translated: bool, translation: pathlib.Path) -> Dict[str, str]:
    """Original URL -> jsDelivr URL."""
    allowed: Optional[set] = None
    if only_translated and translation.is_file():
        with translation.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        allowed = {
            (r.get("Filename") or "").strip()
            for r in rows
            if (r.get("Saved") or "").strip() == "yes"
        }
        print(f"[Info] --only-translated: {len(allowed)} images have English drawn")

    mapping: Dict[str, str] = {}
    with report.open(encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            orig = (r.get("Original URL") or "").strip()
            final = (r.get("Final URL (jsDelivr if modified)") or "").strip()
            if not orig or not final or "jsdelivr" not in final:
                continue
            if (r.get("Status") or "").strip() != "cleaned":
                continue
            if allowed is not None and final.rsplit("/", 1)[-1] not in allowed:
                continue
            mapping[orig] = final
    return mapping


def apply(products: pathlib.Path, mapping: Dict[str, str], dry_run: bool) -> Dict[str, int]:
    with products.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    cols = [c for c in IMAGE_COLS if c in fieldnames]
    if not cols:
        raise SystemExit(f"❌ কোনো Image কলাম পাওয়া যায়নি: {fieldnames}")

    stats = {"rows": len(rows), "replaced": 0, "untouched": 0, "products_changed": 0,
             "emptied": 0, "already": 0}
    out_rows: List[Dict[str, str]] = []
    for row in rows:
        new_row = dict(row)
        changed = False
        for col in cols:
            url = (new_row.get(col) or "").strip()
            if not url:
                continue
            if "jsdelivr" in url:
                stats["already"] += 1
                continue
            replacement = mapping.get(url)
            if replacement:
                new_row[col] = replacement
                stats["replaced"] += 1
                changed = True
            else:
                stats["untouched"] += 1
        if changed:
            stats["products_changed"] += 1
        # safety: a product must never lose every image
        if not any((new_row.get(c) or "").strip() for c in cols):
            stats["emptied"] += 1
        out_rows.append(new_row)

    if not dry_run:
        with products.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(out_rows)

    return stats


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Apply cleaned/translated jsDelivr links to products.csv")
    ap.add_argument("--products", default=str(DEFAULT_PRODUCTS))
    ap.add_argument("--report", default=str(DEFAULT_REPORT))
    ap.add_argument("--translation", default=str(DEFAULT_TRANSLATION))
    ap.add_argument("--only-translated", action="store_true",
                    help="only swap images that actually got English text")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    products = pathlib.Path(args.products)
    report = pathlib.Path(args.report)
    if not products.is_file():
        print(f"❌ পাওয়া যায়নি: {products}", file=sys.stderr)
        return 2
    if not report.is_file():
        print(f"❌ পাওয়া যায়নি: {report}  (clean-and-translate রান আগে চালান)", file=sys.stderr)
        return 2

    mapping = load_mapping(report, args.only_translated, pathlib.Path(args.translation))
    print(f"[Info] {len(mapping)} original -> jsDelivr mappings")

    stats = apply(products, mapping, args.dry_run)
    print("\n" + "=" * 62)
    print(f"পণ্য           : {stats['rows']}")
    print(f"পণ্য বদলাবে     : {stats['products_changed']}")
    print(f"ছবি বদলাবে      : {stats['replaced']}")
    print(f"অপরিবর্তিত      : {stats['untouched']}")
    print(f"আগেই jsDelivr   : {stats['already']}")
    print(f"খালি পণ্য       : {stats['emptied']}  (হতে হবে ০)")
    print(f"{'DRY RUN — কিছু লেখা হয়নি' if args.dry_run else f'লেখা হয়েছে: {products}'}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
