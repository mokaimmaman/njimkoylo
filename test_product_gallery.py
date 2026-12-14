import unittest

from product_gallery import append_photos, product_photo, scan_status
from build_products_csv import output_fields


class GalleryTests(unittest.TestCase):
    def test_unscanned_is_not_clear(self):
        clean = dict(has_woman='false', has_chinese='false', has_korean='false', cjk_scripts='none')
        self.assertEqual(scan_status(clean), 'ready')
        for name in ('has_woman', 'has_chinese'):
            self.assertEqual(scan_status({**clean, name: 'unscanned'}), 'scan')
        self.assertEqual(scan_status(dict(clean, has_chinese='true')), 'translate')
        self.assertEqual(scan_status(dict(clean, has_woman='true')), 'hold')

    def test_audit_filters(self):
        base = dict(audit_status='ok', factory_tier='product_photo', dom_role='gallery',
                    offer_repeat_count='1', is_dedup_alias='false', compliance_flags_high='',
                    compliance_flags_maybe='', width='800', height='800')
        self.assertTrue(product_photo(base))
        for k, v in [('dom_role', 'review'), ('factory_tier', 'factory_maybe'),
                     ('compliance_flags_high', 'animal_creature'), ('offer_repeat_count', '2'),
                     ('is_dedup_alias', 'true'), ('height', '120')]:
            self.assertFalse(product_photo({**base, k: v}))

    def test_append_only_matching_ready_photos(self):
        photos = [f'https://cbu01.alicdn.com/img/ibank/{i}_!!123-0-cib.jpg' for i in range(5)]
        pending = []
        extras = {'42': [('123', 'sixth', 'ready'), ('456', 'wrong seller', 'ready'),
                         ('123', 'check', 'scan')], '99': [('123', 'wrong offer', 'ready')]}
        append_photos(photos, {'Product IDs (all variants)': '17, 42'}, extras, pending)
        self.assertEqual(photos[5:], ['sixth'])
        self.assertEqual(pending, [('42', 'check', 'scan')])
        self.assertEqual(output_fields([{'Image Count': '6'}])[-2:], ['Image 6', 'Image Count'])
