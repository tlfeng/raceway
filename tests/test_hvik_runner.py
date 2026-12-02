#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hvik-bbqdisk（DiskBBQ + IK 中文文本复合赛道）的接入回归闸门

这条赛道 2026-11-26 上线时只在压测机工作区里跑通了（p1 三场 VALID），入库词表
和 runner 清单都漏了 —— 漏法是静默的：场能跑完、产物在磁盘上，但导出侧按
track_unknown 整场丢弃，看板上看不见。这里把当时缺的和你可能再漏的都钉住：

  1. run-bench 的 WHAT_ARGS / 文件头 / case / --help 表 / list 菜单 / 可用性表六处
     清单齐全（漏菜单的后果是 list 说没有、但真能跑；漏 case 反之）
  2. 语料与中文查询集靠 HV_CORPUS_IK / HV_QUERIES_IK 落地，维度断言覆盖到本赛道
  3. track_tmo_w / track_tmo_q 有分支：漏了求和为 0，rally 被 timeout 当场杀
  4. track_params：不传旋钮 = 纯基线（不得混进 steady_* / filtered_knn），
     HVIK_* 各旋钮逐项映射；本赛道不是压缩/量化变体、两侧引擎通用
  5. index.json 真 Jinja 渲染：bbq_disk 基线**不写** m/ef_construction（写了 ES 报错），
     对照臂 hnsw/int8 才补上；_source 只排 emb，docid 留着当 recall 身份
  6. challenges 渲染：长稳块只在 steady_seconds 存在时出现，filtered 两任务只在
     filtered_knn 为真时出现；单段门禁默认按分片数收敛
  7. 入库登记表：CANON_TRACK / DOCS / CORPUS_NAME 与编排目录 BASE_TRACKS 成套
     （test_codec_variants 只保证 BASE_TRACKS ⊆ CANON_TRACK，管不住"两边都没登记"
     这种整场静默丢弃）

跑法：python3 -m unittest tests.test_hvik_runner -v
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRACK = os.path.join(ROOT, 'tracks', 'hvik-bbqdisk')
ID = 'hvik-bbqdisk'

try:
    import jinja2
except ImportError:
    jinja2 = None


def bash_run(script, env_extra=None):
    with tempfile.TemporaryDirectory() as d:
        shutil.copy(os.path.join(ROOT, 'vm-bench-lib.sh'), d)
        with open(os.path.join(d, 'vm-bench.env'), 'w', encoding='utf-8', newline='\n') as f:
            f.write('ROOT=%s\n' % ROOT)
        env = dict(os.environ)
        env.update(env_extra or {})
        sp = os.path.join(d, '_probe.sh')
        with open(sp, 'w', encoding='utf-8', newline='\n') as f:
            f.write("cd '%s' || exit 9\nsource ./vm-bench-lib.sh || exit 8\n%s" % (d, script))
        return subprocess.run(['bash', sp], capture_output=True, text=True, env=env, timeout=30)


def runner_function(name):
    text = open(os.path.join(ROOT, 'run-bench.sh'), encoding='utf-8').read()
    m = re.search(r'^' + re.escape(name) + r'\(\).*?(?:^\}|esac; \})\n', text, re.M | re.S)
    if not m:
        raise AssertionError('run-bench.sh 缺函数: %s' % name)
    return m.group(0)


def render(relpath, params):
    src = open(os.path.join(TRACK, relpath), encoding='utf-8').read()
    env = jinja2.Environment(undefined=jinja2.Undefined)
    return json.loads(env.from_string(src).render(**params))


class TestRunnerWiring(unittest.TestCase):

    def setUp(self):
        self.src = open(os.path.join(ROOT, 'run-bench.sh'), encoding='utf-8').read()
        self.lib = open(os.path.join(ROOT, 'vm-bench-lib.sh'), encoding='utf-8').read()

    def test_all_six_lists_carry_the_track(self):
        checks = {
            'WHAT_ARGS': self.src.split('WHAT_ARGS=')[1].split('\n')[0],
            '文件头用法': self.src.splitlines()[3],
            'case 分支': self.src,
            '--help 赛道表': self.src.split('赛道（名字 → 赛道定义在哪）')[1][:3000]
            if '赛道（名字 → 赛道定义在哪）' in self.src else '',
            'list 菜单': re.search(r'echo "可用赛道: ([^"]+)"', self.src).group(1),
            '可用性表': re.search(r'for _t in ([^;]+); do', self.lib).group(1),
        }
        for where, blob in checks.items():
            self.assertIn(ID, blob, '%s 里没有 %s' % (where, ID))
        self.assertIsNotNone(
            re.search(r'^  %s\) TRACKS=\(%s\);;$' % (ID, ID), self.src, re.M),
            'case 缺 %s 分支' % ID)

    def test_corpus_and_ik_queries_are_linked(self):
        self.assertIn('documents-hvik.json', self.src)
        self.assertIn('HV_CORPUS_IK', self.src)
        self.assertIn('HV_QUERIES_IK', self.src)
        self.assertIn('queries-ik.json', self.src)

    def test_dim_assertion_covers_this_track(self):
        self.assertRegex(self.src, r'hv1024\*\|%s\).*查询向量维度' % ID)


class TestLibDerivation(unittest.TestCase):

    def test_dir_and_index_name(self):
        p = bash_run('d=$(track_dir %s); i=$(track_index %s)\n'
                     '[ "$d" = "%s" ] || { echo "dir: $d" >&2; exit 1; }\n'
                     '[ "$i" = vectors ] || { echo "index: $i" >&2; exit 1; }\n' % (ID, ID, TRACK))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)

    def test_baseline_params_carry_no_soak_knobs(self):
        """不传 HVIK_* = 纯基线：稳态/过滤/对照参数一个都不许混进去。"""
        p = bash_run('track_params %s' % ID)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        out = p.stdout.strip()
        self.assertIn('number_of_shards:3', out)
        for k in ('steady_seconds', 'steady_bulk', 'filtered_knn', 'vector_index_type'):
            self.assertNotIn(k, out, '基线混进了 %s（会把 P1 跑成 P2/P3/P4）' % k)

    def test_soak_and_filtered_knobs_map(self):
        p = bash_run('track_params %s' % ID, env_extra={
            'HVIK_STEADY_SEC': '86400', 'HVIK_STEADY_BULK': 'true',
            'HVIK_STEADY_KNN_CLIENTS': '24', 'HVIK_FILTERED': 'true',
            'HVIK_VTYPE': 'hnsw'})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        out = p.stdout.strip()
        self.assertIn('steady_seconds:86400', out)
        self.assertIn('steady_bulk:true', out)
        self.assertIn('steady_knn_clients:24', out)
        self.assertIn('filtered_knn:true', out)
        self.assertIn('vector_index_type:hnsw', out)

    def test_not_a_compression_or_quant_variant(self):
        fns = ("track_compression", "track_source_reuse", "track_quant", "track_engines")
        inner = "".join("[$(%s %s)]" % (f, ID) for f in fns)
        p = bash_run('echo "%s"' % inner)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "[][][][]",
                         '本赛道应是两侧通用基座，不带压缩/量化/引擎限制')


class TestTimeouts(unittest.TestCase):

    def _tmo(self, fn):
        p = bash_run(runner_function(fn) + '%s %s\n' % (fn, ID))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        return p.stdout.strip()

    def test_both_are_positive(self):
        for fn, floor in (('track_tmo_w', 3600), ('track_tmo_q', 600)):
            v = self._tmo(fn)
            self.assertRegex(v, r'^\d+$', '%s 没有 %s 分支' % (fn, ID))
            self.assertGreaterEqual(int(v), floor,
                                    '%s=%s 撑不住 1M×1024 + forcemerge' % (fn, v))


@unittest.skipIf(jinja2 is None, '需要 jinja2')
class TestTrackDefinitionsRender(unittest.TestCase):

    def test_bbq_disk_baseline_omits_graph_params(self):
        """bbq_disk 不吃 m/ef_construction —— 条件块写反会直接被引擎拒绝。"""
        idx = render('index.json', {'number_of_shards': 3, 'number_of_replicas': 0})
        emb = idx['mappings']['properties']['emb']
        self.assertEqual(emb['index_options'], {'type': 'bbq_disk'})
        self.assertEqual(emb['dims'], 1024)
        self.assertEqual(emb['similarity'], 'dot_product')
        # 本赛道把分片占位写在引号里（"{{number_of_shards | default(3)}}"）→ 渲染成
        # 字符串；引擎会自己转成数字，sift1m 那份是不带引号的整数。两种都能建，
        # 但断言必须按**实际渲染值**写，否则闸门只会红在无关的地方。
        self.assertEqual(idx['settings']['index'],
                         {'number_of_shards': '3', 'number_of_replicas': '0'})
        self.assertEqual(idx['mappings']['_source'], {'excludes': ['emb']})
        self.assertIn('docid', idx['mappings']['properties'],
                      'docid 是 recall 的身份列，关掉就没法比真值')
        for text_field in ('title', 'content'):
            an = idx['mappings']['properties'][text_field]['analyzer']
            self.assertEqual(an, 'ik_max_word', '%s 没走 IK 分词' % text_field)

    def test_contrast_arm_adds_graph_params(self):
        idx = render('index.json', {'vector_index_type': 'hnsw'})
        self.assertEqual(idx['mappings']['properties']['emb']['index_options'],
                         {'type': 'hnsw', 'm': 32, 'ef_construction': 100})

    def test_query_block_is_gated(self):
        base = json.loads('[' + render_text('challenges/default.json') + ']')
        q = {c['name']: c for c in base}['query-only']
        names = [t.get('name') for t in q['schedule']]
        # 基线 = 向量两档 + IK 文本一档（复合赛道的定义就是同索引三条路径）；
        # 长稳与 filtered 才是旋钮门控的额外任务。
        self.assertEqual(names, ['knn-search-10-100', 'knn-search-100-1000', 'ik-match'],
                         '基线查询段形状变了（多/少了长稳或过滤任务）')

    def test_soak_and_filtered_appear_only_when_requested(self):
        soak = json.loads('[' + render_text('challenges/default.json',
                                            {'steady_seconds': 60}) + ']')
        names = flatten_names(next(c for c in soak if c['name'] == 'query-only'))
        self.assertIn('steady-knn', names)
        self.assertIn('steady-ik', names)
        self.assertNotIn('steady-bulk', names, '没开 steady_bulk 却挂了并发写')
        self.assertNotIn('knn-filtered', names)

        filt = json.loads('[' + render_text('challenges/default.json',
                                            {'filtered_knn': True}) + ']')
        fnames = flatten_names(next(c for c in filt if c['name'] == 'query-only'))
        self.assertIn('knn-filtered', fnames)
        self.assertIn('knn-filtered-deep', fnames)
        self.assertNotIn('steady-knn', fnames, 'filtered 臂不该顺手带出长稳块')

    def test_segment_gate_defaults_to_shard_count(self):
        w = next(c for c in json.loads('[' + render_text('challenges/default.json') + ']')
                 if c['name'] == 'write-only')
        gate = next(t for t in w['schedule'] if t.get('name') == 'wait-for-single-segment')
        self.assertEqual(gate['operation']['condition']['expected-value'], 3)

    def test_operations_cover_vector_text_and_filtered_paths(self):
        ops = json.loads('[' + render_text('operations/default.json') + ']')
        by = {o['name']: o for o in ops}
        for n in ('knn-search-10-100', 'knn-search-100-1000', 'ik-match',
                  'knn-filtered', 'knn-filtered-deep'):
            self.assertIn(n, by, 'operations 缺 %s' % n)
        self.assertEqual(by['ik-match']['param-source'], 'ik-param-source')
        self.assertEqual(by['knn-filtered']['param-source'], 'knn-filter-param-source')


def render_text(relpath, params=None):
    src = open(os.path.join(TRACK, relpath), encoding='utf-8').read()
    env = jinja2.Environment(undefined=jinja2.Undefined)
    return env.from_string(src).render(**(params or {}))


def flatten_names(challenge):
    out = []
    for t in challenge['schedule']:
        if 'parallel' in t:
            out.extend(x.get('name') for x in t['parallel']['tasks'])
        else:
            out.append(t.get('name'))
    return out


class TestIngestRegistration(unittest.TestCase):
    """导出/编排两侧必须成套 —— 漏一侧就是"跑得完、库里没有"。"""

    def test_export_vocabularies(self):
        E = _load('bench-export')
        self.assertIn(ID, E.CANON_TRACK, 'track_unknown 闸门会把整场丢掉')
        self.assertEqual(E.DOCS.get(ID), 1000000)
        self.assertEqual(E.CORPUS_NAME.get(ID), 'dense-vector-1024-ik')
        self.assertEqual(E.canon_track(ID), ID)
        self.assertEqual(E.track_name_of(ID), ID,
                         '历史别名表漏配会把 rally 原值当赛道名写进库')

    def test_compose_catalog_and_group(self):
        C = _load('bench-compose')
        self.assertIn(ID, C.BASE_TRACKS, '编排台排不到这条赛道')
        self.assertEqual(C.BASE_GROUP.get(ID), 'vector')
        spec = C.BASE_TRACKS[ID]
        self.assertEqual(spec[3] if len(spec) > 3 else True, False,
                         'index.json 没有 index_codec/source_reuse 条件块，'
                         '编排台不能给本赛道开压缩变体')
        self.assertFalse([k for k in C.TRACK_CATALOG if k.startswith(ID + '-codec-')],
                         '压缩变体被目录生成了出来，但起跑会被 track_assert_storage_params 挡')


def _load(mod):
    import importlib
    import sys
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    return importlib.import_module(mod)


if __name__ == '__main__':
    unittest.main()
