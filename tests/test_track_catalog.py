#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""编排矩阵定义（tracks/catalog.json）的契约测试。

矩阵的展示数据从代码搬进 JSON 之后，最容易退化的三件事：id 重名、族格子对不上、
以及「页面能勾但 runner 没分支」。这三条都钉在这里，外加一次与 bench-compose 的
常量对齐（防止有人只改 JSON 没让 console 吃到）。
"""
import importlib
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

T = importlib.import_module('bench-tracks')


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.cat = T.load()

    def test_ids_unique_and_nonempty(self):
        ids = self.cat.ids()
        self.assertTrue(ids)
        self.assertEqual(len(ids), len(set(ids)), '基座/开关臂 id 重复')

    def test_every_entry_has_dir_est_label(self):
        for tid in self.cat.ids():
            self.assertTrue(self.cat.dir_of(tid), '%s 缺 dir' % tid)
            est = self.cat._est_of(tid)
            self.assertTrue(isinstance(est, int) and 1 <= est <= 600, '%s est=%r' % (tid, est))
            if tid in self.cat.bases:            # 开关臂的展示名按 switches 派生，不在文件里
                self.assertTrue(self.cat.bases[tid][0], '%s 缺 label' % tid)

    def test_family_members_are_declared(self):
        self.assertTrue(self.cat.family_members)
        for tid, (fam, row, col, mapping) in self.cat.family_members.items():
            self.assertIn(tid, self.cat.ids(), '%s 不是任何基座/开关臂' % tid)
            self.assertIn(fam, self.cat.families)
            self.assertTrue(mapping, '%s 缺 mapping 文案' % tid)

    def test_family_cards_are_full_grid(self):
        cards = self.cat.family_cards()
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card['label'], 'SIFT 1M')
        self.assertEqual(len(card['rows']), 2)
        for row in card['rows']:
            self.assertEqual(len(row['cells']), len(card['columns']),
                             '%s 行缺格' % row['key'])
        names = [c['name'] for row in card['rows'] for c in row['cells']]
        self.assertEqual(len(names), 6)
        self.assertIn('sift1m-os-disk', names)

    def test_check_reports_no_errors(self):
        res = T.check(ROOT, self.cat)
        self.assertEqual(res['errors'], [])


class ComposeReadsCatalogTests(unittest.TestCase):
    def test_compose_constants_come_from_catalog(self):
        C = importlib.import_module('bench-compose')
        cat = T.load()
        self.assertEqual(sorted(C.BASE_TRACKS), sorted(cat.bases))
        self.assertEqual(len(C.SWITCH_ARMS), len(cat.arms))
        self.assertEqual(C.TRACK_FAMILIES, cat.families)
        self.assertEqual(C.FAMILY_MEMBERS, cat.family_members)

    def test_family_est_survives_catalog_roundtrip(self):
        C = importlib.import_module('bench-compose')
        self.assertEqual(C.TRACK_CATALOG['sift1m-os-disk']['est'], 14)
        self.assertEqual(C.TRACK_CATALOG['sift1m-os-disk']['mapping'], 'faiss on_disk 32x')
        self.assertEqual(C.TRACK_CATALOG['sift1m-os-bbq']['est'], 12)


if __name__ == '__main__':
    unittest.main()
