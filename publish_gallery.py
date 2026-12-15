"""Stage two size-checked trees. The workflow pushes media before the catalogue."""
import argparse
import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path

from product_gallery import (CATALOG_REPO, DATA, MEDIA_DIRS, MEDIA_MAP, MEDIA_REPO,
                             PHOTO, ROOT, media_filename,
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
    return CAP - total - 1


def allocate(sizes, media_free, catalog_free):
    # Leave room for GitHub metadata and the rebuilt CSV, including wider rows.
    media_free -= 100_000
    catalog_free -= 500_000
    batches = {MEDIA_REPO: [], CATALOG_REPO: []}
    for url, size in sizes.items():
        if size <= media_free:
            batches[MEDIA_REPO].append(url)
            media_free -= size
        elif size <= catalog_free:
            batches[CATALOG_REPO].append(url)
            catalog_free -= size
    return batches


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
    source = work / 'cleaned-images'
    sizes = {url: (source / name).stat().st_size for url, name in files.items()}
    # If the media push succeeded but the catalogue push failed, reuse those
    # immutable files on retry instead of charging their bytes a second time.
    existing = media / MEDIA_DIRS[MEDIA_REPO]
    reused = [url for url, name in files.items() if (existing / name).is_file()]
    for url in reused:
        del sizes[url]
    batches = allocate(sizes, check_budget(media), check_budget(ROOT))
    batches[MEDIA_REPO].extend(reused)
    new_rows = []
    expected = set()
    for repo, urls in batches.items():
        if not urls:
            continue
        directory = media if repo == MEDIA_REPO else ROOT
        folder = MEDIA_DIRS[repo]
        target = directory / folder
        if target.is_symlink():
            raise ValueError('Unexpected gallery directory')
        target.mkdir(exist_ok=True)
        paths = []
        for url in urls:
            name = files[url]
            dest = target / name
            if dest.is_symlink():
                raise ValueError(name)
            if dest.exists():
                if dest.read_bytes() != (source / name).read_bytes():
                    raise ValueError(f'Refusing to replace existing {name}')
            else:
                shutil.copyfile(source / name, dest)
            paths.append(f'{folder}/{name}')
        git(directory, 'add', '--', *paths)
        check_budget(directory)
        # Commit images separately so their links can pin the exact revision.
        if git(directory, 'diff', '--cached', '--name-only'):
            git(directory, 'commit', '-m', f'Publish {len(urls)} cleaned gallery WebPs')
        revision = git(directory, 'rev-parse', 'HEAD')
        tracked = set(git(directory, 'ls-tree', '-r', '--name-only', revision).splitlines())
        if not tracked.issuperset(paths):
            raise ValueError('Untracked media')
        print(f'{repo}: {len(urls)} images at {revision}')
        new_rows.extend((url, revision, repo) for url in urls)
        expected.update(media_url(url, revision, repo) for url in urls)
    if not new_rows:
        raise ValueError('No capacity left under 50 MB; nothing pushed')
    if len(new_rows) < len(files):
        print(f'::warning::{len(files)-len(new_rows)} pictures left pending for space')
    before = read(PRODUCTS)
    previous = read(MEDIA_MAP)
    with MEDIA_MAP.open('w', newline='', encoding='utf-8') as fh:
        writer = csv.writer(fh, lineterminator='\n')
        writer.writerow(['img link', 'commit', 'repo'])
        writer.writerows((r['img link'], r['commit'], r.get('repo', MEDIA_REPO)) for r in previous)
        writer.writerows(new_rows)
    subprocess.run([sys.executable, 'build_products_csv.py', '--pending', QUEUE], cwd=ROOT, check=True)
    remaining = {r['img link'] for r in read(QUEUE)}
    if remaining != allowed - {row[0] for row in new_rows}:
        raise ValueError('Queue changed unexpectedly')
    validate(before, read(PRODUCTS), expected)
    git(ROOT, 'add', '--', MEDIA_MAP, PRODUCTS, QUEUE)
    check_budget(ROOT)
    print(f'Prepared {len(new_rows)} images; {len(remaining)} still pending')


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
