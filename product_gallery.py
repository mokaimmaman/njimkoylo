"""Append reviewed supplier photos without replacing the curated gallery."""
import csv
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PHOTO = re.compile(r'https://cbu\d+\.alicdn\.com/img/ibank/[\w-]+_!!(\d+)-\d+-cib\.jpg')


def read(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def key(url):
    # Alibaba thumbnails and WebP suffixes retain the original asset ID.
    return url.split('?')[0].rsplit('/', 1)[-1].split('.')[0]


def eligible(decision, manual, audit):
    if decision['decision'] not in {'keep', 'clean', 'exclude_variants_only', 'maybe_review'}:
        return False
    if decision['excluded_variants'] or decision['note']:
        return False
    if manual and (manual['manual_reviewed'] != 'true' or manual['url_category'] != 'product'
                   or manual['status'] != 'ok' or manual['is_dedup_alias'] != 'false'):
        return False
    if audit is not None:
        if (audit['audit_status'] != 'ok' or audit['factory_tier'] != 'product_photo'
                or audit['dom_role'] not in {'gallery', 'variant', 'detail_top', 'detail_mid'}
                or audit['compliance_flags_high'] or audit['compliance_flags_maybe']
                or audit['is_dedup_alias'] != 'false'):
            return False
    elif not (manual and decision['manual_keep'] and manual['width'] == manual['height']):
        # No per-image audit: never infer approval from an absent exclusion alone.
        return False
    review = manual or audit
    return (all(review[k] == 'false' for k in ('has_woman', 'has_chinese', 'has_korean'))
            and review['cjk_scripts'] == 'none'
            and min(int(review[k] or 0) for k in ('width', 'height')) >= 400)


def galleries(sources, decisions, audit_path=None):
    data = ROOT / 'data'
    links = read(data / 'unique_image_links.csv')
    manual = {(r['file name'], r['img link']): r for r in read(data / 'manual_review_edits.csv')}
    audits = {(r['file name'], r['img link']): r for r in read(audit_path)} if audit_path else {}
    blocked = {key(r['original_url']) for r in read(data / 'known_women_links.csv')}
    blocked.update(key(url) for d in decisions['by_offer'].values() for url in d['excluded_urls'])
    # Include even previously removed slots so a trim can never be undone.
    for row in sources:
        blocked.update(key(row[f'Image {n}']) for n in range(1, 6))
    owners = defaultdict(set)
    for row in links:
        owners[key(row['img link'])].add(row['file name'])
    result = defaultdict(list)
    for row in links:
        name, url = row['file name'], row['img link']
        offer = decisions['file_offers'].get(name)
        d = decisions['by_offer'].get(offer)
        match = PHOTO.fullmatch(url)
        if not d or not match or key(url) in blocked or len(owners[key(url)]) != 1:
            continue
        audit = audits.get((name, url))
        if audit_path and (not audit or audit['offer_id'] != offer):
            continue
        if eligible(d, manual.get((name, url)), audit):
            result[offer].append((match[1], url))
            blocked.add(key(url))
    return result


def append_photos(images, raw, extras):
    sellers = {m[1] for url in images if (m := PHOTO.fullmatch(url))}
    for offer in dict.fromkeys(re.findall(r'\d+', raw['Product IDs (all variants)'])):
        for seller, url in extras.get(offer, ()):
            if seller in sellers:
                images.append(url)
