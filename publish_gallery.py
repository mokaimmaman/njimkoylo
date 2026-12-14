"""Stage two size-checked trees. The workflow pushes media before the catalogue."""
import argparse
import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path

from product_gallery import (DATA, MEDIA_MAP, MEDIA_REPO, PHOTO, ROOT, media_filename,
                             media_url, read)

QUEUE = ROOT / 'output/gallery_pending.csv'
PRODUCTS = DATA / 'products.csv'
CAP = 50_000_000


def git(repo, *args):
    return subprocess.check_output(['git', *args], cwd=repo, text=True).strip()


def check_budget(repo):
    tree = git(repo, 'write-tree')
    sizes = git(repo, 'ls-tree', '-r', tree, '--format=%(objectsize)')
    total = sum(int(size) for size in sizes.splitlines() if size != '-')
    print(f'{repo.name}: {total:,} / {CAP:,} bytes')
    if total >= CAP:
        raise ValueError('50 MB limit reached. Nothing pushed. Review sizes before retrying.')


def prepare(work, limit):
    queue = read(QUEUE)
    if any(r['status'] != 'translate' or not PHOTO.fullmatch(r['img link']) for r in queue):
        raise ValueError('Unexpected gallery queue entry; rebuild the queue first')
    if not queue:
        raise SystemExit('Nothing pending')
    work.mkdir(parents=True, exist_ok=False)
    subprocess.run([sys.executable, 'remove_chinese_text.py', '--input', QUEUE,
                    '--image-cols', 'img link', '--output', work / 'result.csv',
                    '--repo-root', work, '--image-dir', work / 'cleaned-images',
                    '--gh-repo', MEDIA_REPO, '--no-resume', '--save-boxes',
                    '--translate', '--quality', '74', '--translate-quality', '74',
                    '--max-dim', '1080', '--limit', str(limit)], cwd=ROOT, check=True)


def stage(work, media):
    from PIL import Image
    allowed = {r['img link'] for r in read(QUEUE) if r['status'] == 'translate'}
    manifest = json.loads((work / 'progress_manifest.json').read_text())
    translations = {r['Original URL']: r for r in read(work / 'translation_report.csv')}
    files = {}
    for url, record in manifest.items():
        if record['status'] != 'cleaned':
            continue  # No OCR match or download failed: leave pending.
        name = media_filename(url)
        if (url not in allowed or not PHOTO.fullmatch(url) or record['filename'] != name
                or translations[url]['Filename'] != name or name in files.values()):
            raise ValueError('Unexpected or duplicate output')
        src = work / 'cleaned-images' / name
        with Image.open(src) as image:
            image.load()
            if image.format != 'WEBP' or max(image.size) > 1080:
                raise ValueError(name)
        files[url] = name
    if not files:
        raise ValueError('No confirmed cleaned images; check the reports')
    target = media / 'cleaned-images'
    if target.is_symlink():
        raise ValueError('Unexpected media directory')
    target.mkdir(exist_ok=True)
    for name in files.values():
        if (target / name).is_symlink():
            raise ValueError(name)
        shutil.copyfile(work / 'cleaned-images' / name, target / name)
    git(media, 'add', '--', *['cleaned-images/' + name for name in files.values()])
    check_budget(media)
    if git(media, 'diff', '--cached', '--name-only'):
        git(media, 'commit', '-m', f'Publish {len(files)} cleaned gallery WebPs')
    revision = git(media, 'rev-parse', 'HEAD')
    tracked = set(git(media, 'ls-tree', '-r', '--name-only', revision).splitlines())
    if any('cleaned-images/' + name not in tracked for name in files.values()):
        raise ValueError('Untracked media')
    before = read(PRODUCTS)
    with MEDIA_MAP.open('a', newline='', encoding='utf-8') as fh:
        csv.writer(fh, lineterminator='\n').writerows((url, revision) for url in files)
    subprocess.run([sys.executable, 'build_products_csv.py', '--pending', QUEUE], cwd=ROOT, check=True)
    remaining = {r['img link'] for r in read(QUEUE)}
    if remaining != allowed - files.keys():
        raise ValueError('Queue changed unexpectedly')
    validate(before, read(PRODUCTS), {media_url(url, revision) for url in files})
    git(ROOT, 'add', '--', MEDIA_MAP, PRODUCTS, QUEUE)
    check_budget(ROOT)
    print(f'Prepared {len(files)} images at {revision}; {len(remaining)} still pending')


def validate(before, after, expected):
    added = []
    for old, new in zip(before, after, strict=True):
        for k, v in old.items():
            if not k.startswith('Image ') and new[k] != v:
                raise ValueError(f'Unexpected change to {k}')
        def images(row):
            urls = [row[f'Image {i}'] for i in range(1, int(row['Image Count']) + 1)]
            if not urls or not all(urls):
                raise ValueError('Empty gallery slot')
            return urls
        prior, current = images(old), images(new)
        if [url for url in current if url not in expected] != prior:
            raise ValueError('Existing images changed')
        added.extend(url for url in current if url in expected)
    if set(added) != expected or len(added) != len(expected):
        raise ValueError('Missing or duplicated new gallery link')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'stage'])
    parser.add_argument('work', type=Path)
    parser.add_argument('--media', type=Path)
    parser.add_argument('--limit', type=int, default=0)
    args = parser.parse_args()
    if args.action == 'prepare':
        prepare(args.work.resolve(), args.limit)
    elif args.media:
        stage(args.work.resolve(), args.media.resolve())
    else:
        parser.error('stage needs --media')
