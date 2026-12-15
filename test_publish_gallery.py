import unittest
from unittest.mock import patch

from publish_gallery import CAP, ROOT, check_budget, validate
from product_gallery import append_photos, media_url


class PublishTests(unittest.TestCase):
    @patch('publish_gallery.git')
    def test_whole_tree_budget(self, git):
        git.side_effect = ['tree', f'{CAP - 100}\n100']
        with self.assertRaises(ValueError):
            check_budget(ROOT)

    def test_pinned_link_and_queue(self):
        photo = 'https://cbu01.alicdn.com/img/ibank/a_!!123-0-cib.jpg'
        with self.assertRaises(ValueError):
            media_url(photo, 'main')
        link = media_url(photo, 'a' * 40)
        self.assertIn('njimkoylo2@' + 'a' * 40, link)
        images, pending = [photo], []
        extras = {'12': [('123', link, 'published'), ('123', 'later', 'translate'),
                         ('123', 'original', 'ready')]}
        append_photos(images, {'Product IDs (all variants)': '12'}, extras, pending)
        self.assertEqual(images, [photo, 'original', link])
        self.assertEqual(pending, [('12', 'later', 'translate')])

    def test_lost_or_duplicate_links_block_publication(self):
        old = {'SKU': 'a', 'Image 1': 'base', 'Image Count': '1'}
        new = {**old, 'Image 2': 'new', 'Image Count': '2'}
        validate([old], [new], {'new'})
        for invalid in [old, {**new, 'Image 1': 'other'}, {**new, 'SKU': 'b'},
                        {**new, 'Image Count': '3', 'Image 3': 'new'}]:
            with self.assertRaises(ValueError):
                validate([old], [invalid], {'new'})

    def test_spillover_and_capacity(self):
        from publish_gallery import allocate, CATALOG_REPO, MEDIA_REPO
        sizes = {'first': 50000, 'second': 50000, 'wait': 50000}
        batches = allocate(sizes, 150000, 550000)
        self.assertEqual(batches[MEDIA_REPO], ['first'])
        self.assertEqual(batches[CATALOG_REPO], ['second'])
        url = media_url('second', 'a' * 40, CATALOG_REPO)
        self.assertIn('njimkoylo@' + 'a' * 40 + '/gallery-images/', url)
        self.assertFalse(any(allocate(sizes, 1, 1).values()))
