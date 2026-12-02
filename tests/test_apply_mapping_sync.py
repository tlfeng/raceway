# -*- coding: utf-8 -*-
"""mapping 漂移补齐的离线回归：post 全为内存桩，不接 ES。

要钉住的行为：
  1. 只加新列，绝不动已有列的类型（改类型必须 reindex，是人工决定）；
  2. 索引不存在 → 不发 _mapping 请求，交给模板；
  3. --drop → 不补齐（马上要重建），既有测试的调用序列不变；
  4. 类型冲突 → 失败且一个文档都不发（宁可整批不入库，也不要静默丢列）。

夹具用 benchmark-result-env：它的必填列只有 env_id，race 索引的必填集会让 preflight
先把整批挡下来（rc=2），测不到 mapping 这一段。
"""
import contextlib
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
A = importlib.import_module('bench-apply')

IDX = 'benchmark-result-env'
BASE_PROPS = {'env_id': {'type': 'keyword'}, 'vcpu': {'type': 'integer'}}


def tmpl(props):
    return {'index_patterns': [IDX],
            'template': {'mappings': {'dynamic': 'strict', 'properties': props}}}


class TestMappingDelta(unittest.TestCase):

    def test_adds_only_new_columns(self):
        add, conflict = A.mapping_delta(
            {'fid': {'type': 'keyword'}},
            {'fid': {'type': 'keyword'}, 'index_store_gb_post_merge': {'type': 'double'},
             'index_docs_post_merge': {'type': 'long'}})
        self.assertEqual(sorted(add), ['index_docs_post_merge', 'index_store_gb_post_merge'])
        self.assertEqual(conflict, [])

    def test_type_conflict_is_reported_not_fixed(self):
        add, conflict = A.mapping_delta({'round': {'type': 'keyword'}},
                                        {'round': {'type': 'integer'}})
        self.assertEqual(add, {})
        self.assertEqual(conflict, [('round', 'keyword', 'integer')])

    def test_nested_objects_add_only_the_missing_leaf(self):
        live = {'dims': {'type': 'object', 'properties': {'d': {'type': 'integer'}}}}
        want = {'dims': {'type': 'object', 'properties': {
            'd': {'type': 'integer'}, 'ef': {'type': 'integer'}}}}
        add, conflict = A.mapping_delta(live, want)
        self.assertEqual(conflict, [])
        self.assertEqual(list(add), ['dims'])
        self.assertEqual(list(add['dims']['properties']), ['ef'],
                         '嵌套对象只补叶子，整棵子树重推会带上已有列')

    def test_nested_conflict_path_names_the_leaf(self):
        _, conflict = A.mapping_delta(
            {'dims': {'type': 'object', 'properties': {'d': {'type': 'keyword'}}}},
            {'dims': {'type': 'object', 'properties': {'d': {'type': 'integer'}}}})
        self.assertEqual(conflict[0][0], 'dims.d')


class TestApplyMappingSync(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='map-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.calls = []
        self.save_templates({IDX: tmpl(dict(BASE_PROPS, mem_gb={'type': 'double'}))})
        self.save_docs([{'_index': IDX, '_id': 'env-a', 'env_id': 'env-a', 'vcpu': 8}])

    def save_templates(self, templates):
        (self.base / 'templates.json').write_text(
            json.dumps(templates, ensure_ascii=False), encoding='utf-8')

    def save_docs(self, docs):
        (self.base / (IDX + '.jsonl')).write_text(
            ''.join(json.dumps(d, ensure_ascii=False) + '\n' for d in docs), encoding='utf-8')

    def fake_post(self, live_props=None, exists=True):
        def post(url, body, auth, insecure, ctype='application/x-ndjson', method='POST'):
            self.calls.append((method, url, body))
            if url.endswith('/_mapping') and method == 'GET':
                if not exists:
                    raise urllib.error.HTTPError(url, 404, 'not found', {}, None)
                return {IDX: {'mappings': {'properties': live_props or {}}}}
            if '/_bulk' in url:
                lines = body.splitlines()
                return {'items': [{'index': {'status': 201}} for _ in range(len(lines) // 2)]}
            return {'acknowledged': True}
        return post

    def run_main(self, extra=(), post=None):
        argv = ['bench-apply.py', '--dir', str(self.base), '--es', 'http://offline.invalid',
                '--only', IDX] + list(extra)
        with mock.patch.object(sys, 'argv', argv), \
                mock.patch.object(A, 'post', side_effect=post or self.fake_post()), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return A.main()

    def mapping_puts(self):
        return [b for m, u, b in self.calls if m == 'PUT' and u.endswith('/_mapping')]

    def test_missing_column_is_added_before_bulk(self):
        rc = self.run_main(post=self.fake_post(BASE_PROPS))
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.mapping_puts()), 1, '应恰好补一次 _mapping')
        self.assertEqual(json.loads(self.mapping_puts()[0])['properties'],
                         {'mem_gb': {'type': 'double'}})
        seq = [(m, u) for m, u, _ in self.calls]
        at_map = seq.index(('PUT', 'http://offline.invalid/%s/_mapping' % IDX))
        at_bulk = next(i for i, (_, u) in enumerate(seq) if '/_bulk' in u)
        self.assertLess(at_map, at_bulk, '补列要发生在 bulk 之前')

    def test_no_mapping_put_when_column_already_exists(self):
        rc = self.run_main(post=self.fake_post(dict(BASE_PROPS, mem_gb={'type': 'double'})))
        self.assertEqual(rc, 0)
        self.assertEqual(self.mapping_puts(), [], '列已存在还 PUT 就是无谓写操作')

    def test_absent_index_defers_to_template(self):
        rc = self.run_main(post=self.fake_post(exists=False))
        self.assertEqual(rc, 0)
        self.assertEqual(self.mapping_puts(), [],
                         '索引不存在时不该发 _mapping，模板会在创建时生效')

    def test_type_conflict_sends_no_documents(self):
        self.save_templates({IDX: tmpl(dict(BASE_PROPS, vcpu={'type': 'long'}))})
        rc = self.run_main(post=self.fake_post(BASE_PROPS))
        self.assertEqual(rc, 1)
        self.assertEqual([u for _, u, _ in self.calls if '/_bulk' in u], [],
                         '类型冲突必须整批不入库，否则新数据按老类型写坏')

    def test_drop_skips_sync(self):
        rc = self.run_main(extra=['--drop'], post=self.fake_post(BASE_PROPS))
        self.assertEqual(rc, 0)
        self.assertEqual([u for m, u, _ in self.calls if u.endswith('/_mapping') and m == 'GET'],
                         [], '--drop 后索引重建，补齐是多余请求')


if __name__ == '__main__':
    unittest.main()
