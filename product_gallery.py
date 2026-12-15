"""Append reviewed supplier photos without replacing the curated gallery."""
import csv
import hashlib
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


DATA = ROOT / 'data'
INDEX = DATA / 'gallery_audit.csv'


MEDIA_REPO = 'mokaimmaman/njimkoylo2'
CATALOG_REPO = 'mokaimmaman/njimkoylo'
MEDIA_DIRS = {MEDIA_REPO: 'cleaned-images', CATALOG_REPO: 'gallery-images'}
MEDIA_MAP = DATA / 'gallery_media.csv'


def media_filename(url):
    return 'img_' + hashlib.sha1(url.encode()).hexdigest()[:14] + '.webp'


def media_url(url, revision, repo=MEDIA_REPO):
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Expected an immutable media commit')
    return f'https://cdn.jsdelivr.net/gh/{repo}@{revision}/{MEDIA_DIRS[repo]}/{media_filename(url)}'


def product_photo(audit):
    return (audit['audit_status'] == 'ok' and audit['factory_tier'] == 'product_photo'
            and audit['dom_role'] in {'gallery', 'variant', 'detail_top', 'detail_mid'}
            and audit['offer_repeat_count'] == '1' and audit['is_dedup_alias'] == 'false'
            and not audit['compliance_flags_high'] and not audit['compliance_flags_maybe']
            and min(int(audit[k] or 0) for k in ('width', 'height')) >= 400)


def scan_status(review):
    if review.get('status', 'ok') not in ('ok', 'cached'):
        return 'scan'
    if review['has_woman'] == 'unscanned' or review['has_chinese'] == 'unscanned':
        return 'scan'
    if review['has_woman'] != 'false' or review['has_korean'] != 'false':
        return 'hold'
    if review['has_chinese'] == 'true':
        return 'translate'
    if review['has_chinese'] == 'false' and review['cjk_scripts'] == 'none':
        return 'ready'
    return 'hold'


def audit_index(path, links, scan_path=None):
    """Keep only structurally eligible audit results. Never infer a negative scan."""
    audits = read(path)
    def identity(r):
        return r['file name'], r['img link']
    expected = {identity(r) for r in links}
    if len(audits) != len(links) or {identity(r) for r in audits} != expected:
        raise ValueError('Image audit does not match unique_image_links.csv')
    scan_rows = read(scan_path) if scan_path else []
    scans = {identity(r): r for r in scan_rows}
    if scan_path and (len(scan_rows) != len(links) or set(scans) != expected):
        raise ValueError('Image scan does not match unique_image_links.csv')
    for r in audits:
        if product_photo(r) and PHOTO.fullmatch(r['img link']):
            yield {'offer_id': r['offer_id'], 'img link': r['img link'],
                   'status': scan_status(scans.get(identity(r), r))}


def galleries(sources, decisions, audit_path=None):
    links = read(DATA / 'unique_image_links.csv')
    manual = {(r['file name'], r['img link']): r for r in read(DATA / 'manual_review_edits.csv')}
    records = audit_index(audit_path, links) if audit_path else read(INDEX)
    statuses = {(r['offer_id'], r['img link']): r['status'] for r in records}
    # Existing two-column mappings all refer to the media repository.
    published = {r['img link']: media_url(r['img link'], r['commit'], r.get('repo', MEDIA_REPO))
                 for r in read(MEDIA_MAP)}
    blocked = {key(r['original_url']) for r in read(DATA / 'known_women_links.csv')}
    blocked.update(key(url) for d in decisions['by_file'].values() for url in d['excluded_urls'])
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
        d = decisions['by_file'].get(name)
        match = PHOTO.fullmatch(url)
        if not d or not match or key(url) in blocked or len(owners[key(url)]) != 1:
            continue
        if decisions['by_offer'][offer]['decision'] == 'exclude_product':
            continue
        if d['decision'] not in {'keep', 'clean', 'exclude_variants_only', 'maybe_review'}:
            continue
        if d['excluded_variants'] or d['note'] or (offer, url) not in statuses:
            continue
        status = statuses[offer, url]
        edit = manual.get((name, url))
        if edit:
            if (edit['manual_reviewed'] != 'true' or edit['url_category'] != 'product'
                    or edit['is_dedup_alias'] != 'false'):
                continue
            status = scan_status(edit)
        if status in ('ready', 'translate', 'scan'):
            if status == 'translate' and url in published:
                url = published[url]
                status = 'published'
            result[offer].append((match[1], url, status))
            blocked.add(key(row['img link']))
    return result


def append_photos(images, raw, extras, pending):
    sellers = {m[1] for url in images if (m := PHOTO.fullmatch(url))}
    published = []
    for offer in dict.fromkeys(re.findall(r'\d+', raw['Product IDs (all variants)'])):
        for seller, url, status in extras.get(offer, ()):
            if seller not in sellers:
                continue
            if status == 'ready':
                images.append(url)
            elif status == 'published':
                published.append(url)
            else:
                pending.append((offer, url, status))
    images.extend(published)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Refresh the compact product photo audit index')
    parser.add_argument('audit', type=Path)
    parser.add_argument('--scan', type=Path, required=True)
    args = parser.parse_args()
    rows = list(audit_index(args.audit, read(DATA / 'unique_image_links.csv'), args.scan))
    with INDEX.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['offer_id', 'img link', 'status'], lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
