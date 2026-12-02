#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sift1m 赛道（SIFT-1M · 128 维 · l2_norm）的 runner 接入回归闸门

新赛道进 raceway 不只要"目录在位"，六件事缺一条就白烧一场或静默错口径
（20261202 首次接入时 1-4 里踩中三条）：

  1. run-bench 的 WHAT_ARGS / case / --help / 可用性表都收 sift1m
  2. track_index 认 sift-release-1m —— 语料 action 行写死了 `_index`，落到默认的
     "vectors" 时 sidecar 的 _settings/_segments/_mapping/store_size 全部打空，
     体积与段数结论静默丢失
  3. track_tmo_w / track_tmo_q 有分支 —— 没有就两者求和为 0，rally 被 timeout 秒杀
  4. track_params 传分片口径（index.json 是 Jinja 模板），并把 SIFT_PCT 缩量与
     bulk_warmup 绑在一起：SIFT 1M 全量写实测只花 ~30s，沿用 hv1024x 的 40s 预热
     会把整个写段盖进窗口 → index-append 吞吐 null → 全场 METRIC-NULL-FAIL
  5. index.json 要能被**真 Jinja2** 渲染成合法 JSON，且基线臂（不传
     vector_index_type）渲染出 hnsw：写成 `default(hnsw)`（丢引号）时 esrally info /
     derive_full_challenge / audit_track_settings 三条路都不报错，只静默建出
     index_options.type="" —— 这条只能靠渲染断言拦住
  6. track.json 的语料声明（文件名 / 条数 / action-and-meta-data / 索引名）与
     VARIANT.txt 记的血统一致

跑法：python3 -m unittest tests.test_sift1m_runner -v
"""
import json
import os
import re
import sys
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRACK = os.path.join(ROOT, 'tracks', 'sift1m')
INDEX_NAME = 'sift-release-1m'          # 语料 action 行写死，不是可商定的命名

try:
    import jinja2
except ImportError:                     # 没装就 skip，不当失败（与 geonames 渲染闸门同策）
    jinja2 = None


def bash_run(script, env_extra=None):
    """在临时目录跑一段 bash（空 vm-bench.env，不依赖现场配置）。"""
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
    """从 run-bench.sh 抽一个函数全文（超时函数只活在那份文件里）。

    这些赛道函数以 `esac; }` 收尾（缩进，不是行首 `}`），两种收法都认。
    """
    text = open(os.path.join(ROOT, 'run-bench.sh'), encoding='utf-8').read()
    m = re.search(r'^' + re.escape(name) + r'\(\).*?(?:^\}|esac; \})\n', text, re.M | re.S)
    if not m:
        raise AssertionError('run-bench.sh 缺函数: %s' % name)
    return m.group(0)


def render(path, params):
    with open(path, encoding='utf-8') as f:
        src = f.read()
    env = jinja2.Environment(undefined=jinja2.Undefined)
    return json.loads(env.from_string(src).render(**params))


class TestRunnerWiring(unittest.TestCase):

    def setUp(self):
        self.src = open(os.path.join(ROOT, 'run-bench.sh'), encoding='utf-8').read()
        self.lib = open(os.path.join(ROOT, 'vm-bench-lib.sh'), encoding='utf-8').read()

    def test_what_args_and_case_accept_sift1m(self):
        self.assertIn('sift1m', self.src.split('WHAT_ARGS=')[1].split('\n')[0],
                      'WHAT_ARGS 没收 sift1m')
        m = re.search(r'^  sift1m\) TRACKS=\(sift1m\);;$', self.src, re.M)
        self.assertIsNotNone(m, 'case 缺 sift1m 分支（会被当成打错的名字拒掉）')

    def test_file_header_usage_lists_sift1m(self):
        """文件头注释与 WHAT_ARGS 同一份承诺（test_codec_variants 也按这条比）。"""
        header = self.src.splitlines()[3]
        self.assertIn('sift1m', header, '文件头用法行漏了 sift1m')

    def test_help_and_list_mention_sift1m(self):
        self.assertIn('sift1m', self.src, '--help 赛道表里看不见 sift1m')
        menu = re.search(r'echo "可用赛道: ([^"]+)"', self.src)
        self.assertIsNotNone(menu)
        self.assertIn(' sift1m ', ' %s ' % menu.group(1), 'list 菜单缺 sift1m')

    def test_availability_table_lists_sift1m(self):
        m = re.search(r'for _t in ([^;]+); do', self.lib)
        self.assertIsNotNone(m, '可用性表没找到')
        self.assertIn('sift1m', m.group(1), 'track_availability_table 缺 sift1m')

    def test_corpus_and_query_sources_wired(self):
        """语料与查询集的落地路径（不进 git，起跑时软链）。"""
        self.assertIn('documents-1m.json', self.src, 'prepare_track_corpus 没有 sift 语料分支')
        self.assertIn('SIFT_CORPUS', self.src)
        self.assertIn('SIFT_QUERIES', self.src)
        self.assertIn('查询向量维度 $qd ≠ 128', self.src, 'prepare_queries 缺 128 维断言')


class TestLibDerivation(unittest.TestCase):

    def test_dir_and_index_name(self):
        p = bash_run(
            'b=$(track_base sift1m); d=$(track_dir sift1m); i=$(track_index sift1m)\n'
            '[ "$b" = sift1m ] || { echo "base: $b" >&2; exit 1; }\n'
            '[ "$d" = "%s" ] || { echo "dir: $d" >&2; exit 1; }\n'
            '[ "$i" = "%s" ] || { echo "index: $i" >&2; exit 1; }\n'
            % (TRACK, INDEX_NAME))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)

    def test_params_shards_and_default_full_scale(self):
        p = bash_run('track_params sift1m')
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        out = p.stdout.strip()
        self.assertIn('number_of_shards:3', out, 'index.json 是模板，不传分片就落到模板默认')
        self.assertIn('ingest_percentage:100', out)
        self.assertNotIn('bulk_warmup', out, '全量跑法不该带缩量预热')

    def test_lite_params_pull_warmup_down(self):
        """缩量冒烟必须联动压小预热，否则写段整段落进预热 → 吞吐 null。"""
        p = bash_run('track_params sift1m', env_extra={'SIFT_PCT': '2'})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        out = p.stdout.strip()
        self.assertIn('ingest_percentage:2', out)
        self.assertRegex(out, r'bulk_warmup:\d+',
                         'SIFT_PCT<100 却没传 bulk_warmup（缩量场会判 METRIC-NULL-FAIL）')
        w = int(re.search(r'bulk_warmup:(\d+)', out).group(1))
        self.assertLess(w, 10, '缩量预热门槛高于全量默认，等于没压')

    def test_generic_derivations_stay_empty(self):
        """sift1m 是独立基座：不是压缩变体、不量化、两侧引擎通用。"""
        p = bash_run(
            'for f in track_compression track_source_reuse track_quant track_needs_enc; do\n'
            '  printf "%s=%s\\n" "$f" "$($f sift1m)"\n'
            'done\n'
            'printf "engines=%s\\n" "$(track_engines sift1m)"\n'
            'printf "dir_is_variant=%s\\n" "$(track_dir sift1m-codec-zstd-sr)"')
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        kv = dict(l.split('=', 1) for l in p.stdout.strip().splitlines())
        self.assertEqual(kv['track_compression'], '')
        self.assertEqual(kv['track_source_reuse'], '')
        self.assertEqual(kv['track_quant'], '')
        # dense_vector 只在 ES/Easysearch 认（OS 是 knn_vector），所以这里是一张
        # 白名单而不是空值（空 = 不限引擎）。
        self.assertEqual(kv['engines'], 'easysearch elasticsearch',
                         'sift1m 应限 ES/Easysearch，不该被排到 OpenSearch 之外还不声明')


class TestTimeouts(unittest.TestCase):
    """求和为 0 = rally 一起跑就被 timeout 杀掉（新赛道最常漏的一条）。"""

    def _tmo(self, fn):
        # track_base 在 vm-bench-lib.sh 里（bash_run 已 source），只有超时函数在 run-bench
        p = bash_run(runner_function(fn) + '%s sift1m\n' % fn)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        return p.stdout.strip()

    def test_write_and_query_timeouts_are_positive(self):
        w, q = self._tmo('track_tmo_w'), self._tmo('track_tmo_q')
        self.assertRegex(w, r'^\d+$', 'track_tmo_w sift1m 没分支（空值）')
        self.assertRegex(q, r'^\d+$', 'track_tmo_q sift1m 没分支（空值）')
        self.assertGreater(int(w), 0)
        self.assertGreater(int(q), 0)


@unittest.skipIf(jinja2 is None, '需要 jinja2')
class TestTrackDefinitionsRender(unittest.TestCase):

    def test_index_renders_hnsw_without_quant_param(self):
        """这条就是拦 default(hnsw) 丢引号：未传参必须渲染出 hnsw，不是空串。"""
        idx = render(os.path.join(TRACK, 'index.json'),
                     {'number_of_shards': 3, 'number_of_replicas': 0})
        vec = idx['mappings']['properties']['vector']
        io = vec['index_options']
        self.assertEqual(io['type'], 'hnsw',
                         '基线臂 index_options.type 渲染成 %r —— 量化条件块或 default() 漂了' % io['type'])
        self.assertEqual(vec['dims'], 128)
        self.assertEqual(vec['similarity'], 'l2_norm')
        self.assertEqual(idx['settings']['index']['number_of_shards'], 3)
        self.assertEqual(idx['settings']['index']['number_of_replicas'], 0)

    def test_index_honours_quant_and_budget_params(self):
        idx = render(os.path.join(TRACK, 'index.json'),
                     {'vector_index_type': 'bbq_hnsw', 'vector_m': 32,
                      'vector_ef_construction': 200})
        io = idx['mappings']['properties']['vector']['index_options']
        self.assertEqual(io, {'type': 'bbq_hnsw', 'm': 32, 'ef_construction': 200})

    def test_challenge_fragment_renders_and_keeps_gate(self):
        src = open(os.path.join(TRACK, 'challenges', 'default.json'), encoding='utf-8').read()
        env = jinja2.Environment(undefined=jinja2.Undefined)
        chs = json.loads(env.from_string('[' + src + ']').render())
        by_name = {c['name']: c for c in chs}
        self.assertEqual(sorted(by_name), ['query-only', 'write-only'],
                         'derive_full_challenge 要靠这两个挑战名拼 full')
        self.assertTrue(by_name['write-only'].get('default'), '缺 default 挑战，rally 直接拒')
        names = [t.get('name') or t['operation']['operation-type']
                 for t in by_name['write-only']['schedule']]
        self.assertIn('index-append', names)
        self.assertIn('wait-for-single-segment', names, '单段门禁是查询口径的前提')
        self.assertIn('force-merge', names)
        q = [t.get('name') for t in by_name['query-only']['schedule']]
        # bench-export.RECALL_TASK_BY_K 按这两个任务名取 recall，改名要同步
        self.assertEqual(q, ['knn-search-10-100', 'knn-search-100-1000'])

    def test_write_warmup_default_is_below_measured_write_duration(self):
        """默认预热必须留出可计量窗口：1M 全量写实测 ~30s，预热不能再是 40s。"""
        src = open(os.path.join(TRACK, 'challenges', 'default.json'), encoding='utf-8').read()
        m = re.search(r'"warmup-time-period": \{\{bulk_warmup \| default\((\d+)\)\}\}', src)
        self.assertIsNotNone(m, '写段预热没有 bulk_warmup 旋钮')
        self.assertLess(int(m.group(1)), 30,
                        '预热 ≥ 实测写段耗时（30s）会把 index-append 吞成 null 吞吐')

    def test_operations_declare_the_vector_field(self):
        src = open(os.path.join(TRACK, 'operations', 'default.json'), encoding='utf-8').read()
        ops = json.loads('[' + src + ']')
        self.assertEqual([o['name'] for o in ops], ['knn-search-10-100', 'knn-search-100-1000'])
        for o in ops:
            self.assertEqual(o['param-source'], 'knn-param-source')
            self.assertEqual(o['vector-field'], 'vector')

    def test_track_declares_corpus_matching_the_variant_ledger(self):
        src = open(os.path.join(TRACK, 'track.json'), encoding='utf-8').read()
        env = jinja2.Environment(undefined=jinja2.Undefined)
        # 剥掉 rally.helpers 导入与 collect 占位（那两块要 rally 的 loader 才有意义），
        # 剩下的骨架是纯 JSON + Jinja，可独立渲染
        src = re.sub(r'\{%\s*import .*?%\}\n', '', src)
        src = src.replace('{{ rally.collect(parts="operations/*.json") }}', '')
        src = src.replace('{{ rally.collect(parts="challenges/*.json") }}', '')
        spec = json.loads(env.from_string(src)
            .render())
        self.assertEqual([i['name'] for i in spec['indices']], [INDEX_NAME])
        self.assertEqual([i['body'] for i in spec['indices']], ['index.json'])
        corpus = spec['corpora'][0]
        self.assertEqual(corpus['name'], 'sift-1m')
        doc = corpus['documents'][0]
        self.assertEqual(doc['source-file'], 'documents-1m.json')
        self.assertEqual(doc['document-count'], 1000000)
        self.assertTrue(doc['includes-action-and-meta-data'],
                        '语料含 action 行 → 必须声明，否则 rally 会再包一层 meta')
        variant = open(os.path.join(TRACK, 'VARIANT.txt'), encoding='utf-8').read()
        self.assertIn('documents-1m.json', variant)
        self.assertIn(INDEX_NAME, variant, 'VARIANT.txt 要记下索引名不可改的原因')


class TestTrackFilesPresent(unittest.TestCase):

    def test_definition_files_exist(self):
        for rel in ('track.json', 'index.json', 'track.py',
                    'challenges/default.json', 'operations/default.json', 'VARIANT.txt'):
            self.assertTrue(os.path.isfile(os.path.join(TRACK, rel)), '缺文件: %s' % rel)

    def test_param_source_reads_bare_vector_lines(self):
        """SIFT queries.json 每行是裸数组（不是 {"vector": [...]}），track.py 按这个口径写。"""
        src = open(os.path.join(TRACK, 'track.py'), encoding='utf-8').read()
        self.assertIn('queries.json', src)
        self.assertIn('vector-field', src, 'track.py 应认 operations 里声明的 vector-field')


class TestArmsWiring(unittest.TestCase):
    """sift1m 其余四臂的推导归属（三引擎对比批的骨架）。

    两条设计选择都在这：ES/Easysearch 的量化臂**共享一份基座定义**（差异只是
    index_options.type，能表达成 params），OpenSearch 三臂**另成目录**（mappings
    类型是 knn_vector，与 dense_vector 不同族，且查询形态/探针都不同）。
    """

    def test_dirs_and_engines(self):
        cases = (
            # (id, 目录名, 量化档, 引擎白名单)
            ('sift1m', 'sift1m', '', 'easysearch elasticsearch'),
            ('sift1m-bbq', 'sift1m', 'bbq_hnsw', 'easysearch elasticsearch'),
            ('sift1m-bbqdisk', 'sift1m', 'bbq_disk', 'easysearch elasticsearch'),
            ('sift1m-os', 'sift1m-os', '', 'opensearch'),
            ('sift1m-os-bbq', 'sift1m-os', '', 'opensearch'),
            ('sift1m-os-disk', 'sift1m-os', '', 'opensearch'),
        )
        script = ""
        for tid, d, q, eng in cases:
            script += (
                'printf "%%s|%%s|%%s\n" "$(track_dir %(t)s)" '
                '"$(track_quant %(t)s)" "$(track_engines %(t)s)"\n' % {'t': tid})
        p = bash_run(script)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        got = p.stdout.strip().splitlines()
        self.assertEqual(len(got), len(cases))
        for line, (tid, d, q, eng) in zip(got, cases):
            dir_, quant, engines = line.split('|')
            self.assertEqual(dir_, os.path.join(ROOT, 'tracks', d),
                             '%s 目录归属错' % tid)
            self.assertEqual(quant, q, '%s 量化档错（会导致静默跑成同一种索引）' % tid)
            self.assertEqual(engines, eng, '%s 引擎白名单错' % tid)

    def test_hvik_keeps_its_own_quant_mechanism(self):
        """sift1m-bbqdisk 的量化规则必须**只**认 sift1m：hvik-bbqdisk 的同名后缀由
        HVIK_VTYPE 旋钮管，全局规则会让 hvik 基线 params 多出一份 vector_index_type。"""
        p = bash_run('track_quant hvik-bbqdisk')
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), '', 'bbq_disk 规则越界到 hvik 了')

    def test_os_arm_selection(self):
        want = {'sift1m-os': 'os_arm:hnsw',
                'sift1m-os-bbq': 'os_arm:bbq',
                'sift1m-os-disk': 'os_arm:disk,rescore_oversample:2.0'}
        for tid, frag in want.items():
            p = bash_run('track_params %s' % tid)
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
            self.assertIn(frag, p.stdout, '%s 没带上 %s' % (tid, frag))
            self.assertIn('number_of_shards:3', p.stdout)

    def test_os_track_renders_three_distinct_mappings(self):
        if jinja2 is None:
            self.skipTest('需要 jinja2')
        base = os.path.join(ROOT, 'tracks', 'sift1m-os', 'index.json')
        arms = {}
        for arm in ('hnsw', 'bbq', 'disk'):
            idx = render_file(base, {'number_of_shards': 3, 'number_of_replicas': 0,
                                      'os_arm': arm})
            arms[arm] = idx['mappings']['properties']['vector']
        self.assertEqual(arms['hnsw'].get('compression_level'), None)
        self.assertEqual(arms['hnsw'].get('mode'), None)
        self.assertEqual(arms['hnsw']['method']['engine'], 'lucene')
        self.assertEqual(arms['bbq']['compression_level'], '32x')
        self.assertEqual(arms['bbq'].get('mode'), None, 'bbq 臂不该带 on_disk')
        self.assertEqual(arms['disk']['method']['engine'], 'faiss')
        self.assertEqual(arms['disk']['mode'], 'on_disk')
        for arm_name, arm in arms.items():
            # OpenSearch 的 knn_vector 依赖 index.knn=true 启用插件；漏了它 create-index
            # 直接被拒，bulk 转而自动建索引 → 段门禁与 knn 全部 error_rate=1（20261203 踩过）
            idx = render_file(os.path.join(ROOT, 'tracks', 'sift1m-os', 'index.json'),
                              {'os_arm': arm_name})
            self.assertTrue(idx['settings']['index'].get('knn'),
                            '%s 臂缺 settings.index.knn' % arm_name)
        for arm in arms.values():
            self.assertEqual(arm['dimension'], 128)
            self.assertEqual(arm['space_type'], 'l2', 'SIFT 是欧氏集，不是 cosinesimil')

    def test_es_bbq_disk_arm_drops_graph_params(self):
        if jinja2 is None:
            self.skipTest('需要 jinja2')
        idx = render_file(os.path.join(TRACK, 'index.json'),
                          {'vector_index_type': 'bbq_disk'})
        self.assertEqual(idx['mappings']['properties']['vector']['index_options'],
                         {'type': 'bbq_disk'},
                         'DiskBBQ 带 m/ef_construction 会被引擎拒或静默忽略')

    def test_os_operations_use_ef_search(self):
        if jinja2 is None:
            self.skipTest('需要 jinja2')
        src = open(os.path.join(ROOT, 'tracks', 'sift1m-os', 'operations',
                                'default.json'), encoding='utf-8').read()
        env = jinja2.Environment(undefined=jinja2.Undefined)
        ops = json.loads('[' + env.from_string(src).render() + ']')
        for o in ops:
            self.assertIn('ef-search', o, 'OS 侧搜索宽度是 ef_search，不是 num_candidates')
            self.assertNotIn('num-candidates', o)
        disk = json.loads('[' + env.from_string(src).render(rescore_oversample=2.0) + ']')
        self.assertEqual(disk[0]['oversample-factor'], 2.0)

    def test_os_query_dialect_is_not_es_shape(self):
        src = open(os.path.join(ROOT, 'tracks', 'sift1m-os', 'track.py'),
                   encoding='utf-8').read()
        self.assertIn('"knn": {self._field: knn}', src.replace("'", '"'))
        self.assertIn('ef_search', src)
        probe = open(os.path.join(ROOT, 'tracks', 'sift1m-os', 'recall-probe.py'),
                     encoding='utf-8').read()
        self.assertIn('method_parameters', probe,
                      'OS 探针必须发 OS 形态的查询，否则静默零命中')

    def test_truth_files_are_linked_into_os_track(self):
        src = open(os.path.join(ROOT, 'run-bench.sh'), encoding='utf-8').read()
        self.assertIn('sift1m-os*) for rf in queries-recall.jsonl truth.jsonl', src,
                      'OS 目录没有链 recall 两件套，RECALL=1 会在探针里读空文件')

    def test_export_and_catalog_know_the_arms(self):
        E = _import('bench-export')
        C = _import('bench-compose')
        for tid in ('sift1m-bbqdisk', 'sift1m-os', 'sift1m-os-bbq', 'sift1m-os-disk'):
            self.assertIn(tid, E.CANON_TRACK, '%s 未登记，整场会被 track_unknown 丢掉' % tid)
            self.assertEqual(E.DOCS.get(tid), 1000000)
            self.assertEqual(E.CORPUS_NAME.get(tid), 'sift-1m')
            self.assertIn(tid, C.BASE_TRACKS)
            self.assertEqual(C.BASE_TRACKS[tid][3], False,
                             '%s 的 index.json 没有压缩条件块，不该开压缩变体' % tid)
        # sift1m-bbq 是量化档：入库归一到 sift1m，差异由 knn_index_type 列承载
        self.assertEqual(E.canon_track('sift1m-bbq'), 'sift1m')
        self.assertEqual(E.canon_track('sift1m-os-bbq'), 'sift1m-os-bbq',
                         'OS 的 -bbq 后缀是名字的一部分，不能剥成 ES 的量化档')
        H = _import('bench-history')
        self.assertEqual(H.engines_of('sift1m-os-disk'), 'opensearch')
        self.assertEqual(H.engines_of('sift1m'), 'easysearch elasticsearch')
        self.assertEqual([k for k in C.TRACK_CATALOG if k.startswith('sift1m-os-codec')],
                         [], 'OS 臂不该被生成压缩变体')


def render_file(path, params):
    src = open(path, encoding='utf-8').read()
    env = jinja2.Environment(undefined=jinja2.Undefined)
    return json.loads(env.from_string(src).render(**params))


def _import(name):
    import importlib
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    return importlib.import_module(name)



class TestApiCreds(unittest.TestCase):
    """OS 场次的 store_size / doc_count / segments / recall 全靠管控 API 取数。

    凭证写死成 Easysearch 那套时，失效方式是静默的：rally 的 track_options 走另一条
    正确通道 → 判定照常 VALID，只有 sidecar 与 recall 拿到 401 空响应，结果就是
    "有吞吐、没体积、没召回"。首轮 OS 场实测踩过。
    """

    FAKE_IBS = ('IBS_ROOT=/tmp/raceway-test-ibs.$$; mkdir -p "$IBS_ROOT/configs"; '
                'printf \'OS_ADMIN_USER=osadmin\\nOS_INITIAL_ADMIN_PASSWORD=ossecret\\n\' '
                '> "$IBS_ROOT/configs/.env"; export IBS_ROOT')

    def _creds(self, engine_name, arg=''):
        p = bash_run(self.FAKE_IBS + '\n' + runner_function('ibs_ens_val')
                     + runner_function('api_creds')
                     + 'api_creds %s\n' % arg,
                     env_extra={'ENGINE_NAME': engine_name,
                                'ADMIN_USER': 'ezuser', 'ADMIN_PW': 'ezpass'})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        return p.stdout.strip()

    def test_routes_by_engine(self):
        self.assertEqual(self._creds('easysearch'), 'ezuser:ezpass')
        self.assertEqual(self._creds('elasticsearch'), 'ezuser:ezpass')
        self.assertEqual(self._creds('opensearch'), 'osadmin:ossecret',
                         'OS 的 admin 凭证只在 ibs env 里，必须从那边取')
        self.assertEqual(self._creds('whatever', 'opensearch'), 'osadmin:ossecret',
                         '显式传引擎名时应优先于 ENGINE_NAME')

    def test_no_hardcoded_creds_in_capture_paths(self):
        sidecar = runner_function('sidecar_capture')
        probe = runner_function('recall_probe')
        self.assertNotIn('-u "$ADMIN_USER:$ADMIN_PW"', sidecar,
                         'sidecar 又写死 Easysearch 凭证了')
        self.assertIn('CREDS=$(api_creds "$eng")', sidecar)
        self.assertNotIn('--user "$ADMIN_USER"', probe, 'recall 探针又写死了')
        self.assertIn('CREDS=$(api_creds', probe)
        # 加密门的 _encryption/status 是 Easysearch 专属 API，那一处写死是有意的
        src = open(os.path.join(ROOT, "run-bench.sh"), encoding="utf-8").read()
        self.assertEqual(src.count('-u "$ADMIN_USER:$ADMIN_PW"'), 1,
                         '写死点数量变了：新增的管控取数要么用 api_creds，要么说明理由')


class TestIndexSizeCaliber(unittest.TestCase):
    """跨引擎比体积只能用业务索引自己的 _stats。

    store_size_gb_post_merge 走的是节点 _nodes/stats 求和，分母里带着各引擎自带的系统
    索引（EZ 的 .security、OS 的 searchguard、ES 的 .security/.async-search…），数量和
    大小三家都不一样。段数当年已按 open_nondot 修正（FINDING-ez-forcemerge-segment-count
    -20261113），体积是同一笔账 —— 首轮实测节点求和 606MB，业务索引实际更小。
    """

    def _sidecar(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            '_bs_probe', os.path.join(ROOT, 'bench-sidecar.py'))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_probe_is_captured(self):
        sidecar = runner_function('sidecar_capture')
        self.assertIn('/_stats/store,docs', sidecar, 'sidecar 没采业务索引体积')
        self.assertIn('index-stats.txt', sidecar)
        self.assertIn('-u "$CREDS"', sidecar.splitlines()[
            next(i for i, l in enumerate(sidecar.splitlines()) if 'index-stats.txt' in l) - 1],
                      '业务体积探针必须走按引擎路由的凭证（OS 的凭证在 ibs env 里）')

    def test_parser_rejects_non_stats_payloads(self):
        m = self._sidecar()
        # 真机形态（ES 9.5.6 / EZ 3.0.0 实测）：默认 level=indices，
        # primaries/total 挂在 indices.<索引名> 里，顶层另有 _shards 与 _all
        good = json.dumps({'_shards': {'total': 3, 'successful': 3, 'failed': 0},
                           '_all': {'primaries': {'store': {'size_in_bytes': 0}}},
                           'indices': {'sift-release-1m': {
                               'uuid': 'abc', 'health': 'green', 'status': 'open',
                               'primaries': {'store': {'size_in_bytes': 605099598},
                                             'docs': {'count': 1000000}},
                               'total': {'store': {'size_in_bytes': 605099598}}}}})
        got = m.index_size_stats(good)
        self.assertEqual(got['primary_store_bytes'], 605099598)
        self.assertEqual(got['total_store_bytes'], 605099598)
        self.assertEqual(got['index'], 'sift-release-1m', '体积必须带索引名，否则不知道量的是谁')
        self.assertEqual(got['shards'], {'total': 3, 'successful': 3, 'failed': 0})
        self.assertEqual(m.index_size_stats(good)['docs'], 1000000)
        for bad, why in ((None, '缺文件'), ('', '空文件'),
                         ('curl: (7) Failed to connect', 'curl 报错文本'),
                         (json.dumps({'error': {'type': 'index_not_found_exception'}}),
                          '索引不存在'),
                         (json.dumps({'error': 'Unauthorized'}), '401 空壳'),
                         (json.dumps({'indices': {}}), '空 indices'),
                         (json.dumps({'indices': {'a': {'primaries': {}},
                                                   'b': {'primaries': {}}}}), '多索引歧义')):
            self.assertIsNone(m.index_size_stats(bad), '不该产出数值: %s' % why)

    def test_export_declares_both_new_columns(self):
        """字段三处登记缺一不可：RACE_FIELDS 自检、模板 mapping、写入语句。

        漏 RACE_FIELDS → 导出期"文档字段 ⊆ 模板声明"自检直接拒批；
        漏 mapping → dynamic:strict 在 ES 侧整批拒收；
        漏写入 → 列永远空，看板以为没测。
        """
        src = open(os.path.join(ROOT, 'bench-export.py'), encoding='utf-8').read()
        for f in ('index_store_gb_post_merge', 'index_docs_post_merge'):
            self.assertEqual(src.count(f), 3,
                             '%s 应在 RACE_FIELDS/mapping/写入 三处各出现一次，实得 %d'
                             % (f, src.count(f)))
        self.assertIn('"index_store_gb_post_merge": {"type": "double"}', src)
        self.assertIn('"index_docs_post_merge": {"type": "long"}', src)
        self.assertIn('_side_idx_size = (side or {}).get("index_size")', src,
                      '写入处没接 sidecar 的 index_size')



class TestStaleInstallMarker(unittest.TestCase):
    """ip.txt 第 4 列是 ensure_engine 的部署状态单一事实来源，它说谎时必须作废。

    现场（20261203 第 6 场 os390-sift1m-os-bbq-r1）：ibs 部署在 admin bootstrap 处失败，
    但标记已写成 3.9.0 且节点上 bin 仍在 → ensure_engine 判定"已装且版本正确"直接返回，
    try2/try3 跳过部署去连半死集群，三次重试原地撞同一堵墙。
    """

    FIXTURE = ('10.0.0.1  10.0.0.1  control-host\n'
               '10.10.10.224 10.10.10.224 opensearch-0001 3.9.0\n'
               '10.10.10.225 10.10.10.225 opensearch-0002 3.9.0\n')

    def _run(self, ips, engine='opensearch'):
        # fixture 走环境变量传进去：这里的字符串要经 ssh + heredoc + bash 三层，
        # 内嵌引号会被逐层吃掉（本轮已踩过两次），不再制造第四层
        script = ('IBS_ROOT="$PWD"; mkdir -p "$IBS_ROOT/configs"\n'
                  'printf "%s" "$FIXTURE" > "$IBS_ROOT/configs/ip.txt"\n'
                  'VM_IPS=(' + ' '.join(ips) + ')\n'
                  'log() { echo "LOG: $*"; }\n'
                  + runner_function('invalidate_install_marker')
                  + 'invalidate_install_marker ' + engine + '\n'
                  'cat "$IBS_ROOT/configs/ip.txt"')
        p = bash_run(script, env_extra={'FIXTURE': self.FIXTURE})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        return p.stdout

    def test_marker_cleared_for_all_listed_nodes(self):
        out = self._run(['10.10.10.224', '10.10.10.225'])
        self.assertNotIn('3.9.0', out, '目标节点的标记没清 → 重试仍会跳过部署')
        self.assertIn('control-host', out, '控制机行不该被动')
        self.assertIn('opensearch-0001', out, '主机名列是 uninstall 解析角色的依据，不能一起抹掉')
        self.assertIn('已作废', out, '不作废也得留痕，否则下一个人只能对着 ip.txt 猜')

    def test_only_listed_nodes_are_cleared(self):
        """同 ip.txt 可能挂着别的引擎行：没进 VM_IPS 的不许动。"""
        out = self._run(['10.10.10.224'])
        cleared, untouched = out.split('opensearch-0002')
        self.assertNotIn('3.9.0', cleared, '被点名的节点应清掉')
        self.assertIn('3.9.0', untouched, '未列入 VM_IPS 的节点不该被清')

    def test_sync_ip_never_preclaims_a_version(self):
        """ip.txt 第 4 列 = "部署成功的版本"，写入权在 ibs deploy，不在编排预写。

        预写的后果（第 6 场实测）：部署失败后列里留着目标版本 + 节点上 bin 已在 →
        ensure_engine 判定已装直接返回 → try2/try3 跳过部署，重试全部原地撞墙。
        """
        script = ('IBS_ROOT="$PWD"; mkdir -p "$IBS_ROOT/configs"\n'
                  'printf "%s" "$FIXTURE" > "$IBS_ROOT/configs/ip.txt"\n'
                  'FULL_VER=3.9.0\nVM_NODES=()\nlog() { :; }\n'
                  + 'VM_NODES_OS=(opensearch-0001 opensearch-0002 opensearch-0003)\n'
                  + runner_function('ip_node_names_of')
                  + runner_function('ibs_sync_ip')
                  + 'ibs_sync_ip opensearch\n'
                  'cat "$IBS_ROOT/configs/ip.txt"')
        p = bash_run(script, env_extra={
            'FIXTURE': ('10.0.0.1  10.0.0.1  esrally-easysearch\n'
                        '10.10.10.224 10.10.10.224 elasticsearch-0001 9.5.6\n'
                        '10.10.10.225 10.10.10.225 elasticsearch-0002 9.5.6\n')})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        out = p.stdout
        self.assertIn('9.5.6', out, '版本列被预写成目标版本 → 失败后 ensure_engine 会跳过重部署')
        self.assertNotIn('opensearch-0001 3.9.0', out)
        self.assertIn('opensearch-0001', out, '主机名对齐才是这个函数的本职（uninstall 按前缀解析角色节点）')

    def test_readiness_gates_invalidate_the_marker(self):
        """四个"装出来的东西不对"的卡点都必须作废标记 —— 漏一个就还有一类原地死循环。"""
        src = open(os.path.join(ROOT, 'run-bench.sh'), encoding='utf-8').read()
        for tag in ('CLUSTER-NOT-READY', 'COLD-START-FAIL', 'HEAP-ASSERT-FAIL',
                    'CPU-ASSERT-FAIL'):
            line = [l for l in src.splitlines() if tag in l and 'return 1' in l]
            self.assertTrue(line, '找不到 %s 的失败分支' % tag)
            self.assertIn('invalidate_install_marker', line[0],
                          '%s 失败后没作废标记' % tag)


class TestNodeReadiness(unittest.TestCase):
    """rally 逐台试主机，集群级门放行不等于每台可用。

    第 9 场 try1/try2 各 4-6 秒就 RACE-FAIL：wipe 完约 40 秒 ops.status gate 放行
    （集群 health 已通），但 .224 仍在起。OS 对安全层未就绪的节点回 401（不是 503），
    rally 在 es.info() 试到它就整场判 AuthenticationException 退出 —— 看着像密码错。
    """

    def src(self):
        with open(os.path.join(ROOT, 'run-bench.sh'), encoding='utf-8') as f:
            return f.read()

    def test_gate_wired_before_race(self):
        src = self.src()
        self.assertIn('nodes_auth_ready "$eng"', src, '探活没接进 race 流程')
        i = src.index('nodes_auth_ready "$eng"')
        j = src.index('full race 开始（timeout', i)
        self.assertLess(i, j, '探活排在 race 之后，拦不住 401')
        seg = src[i:j]
        self.assertIn('NODE-NOT-READY', seg, '拦下后要给可归因的判定，不能只失败')
        self.assertIn('invalidate_install_marker', seg, '连不上就作废标记，别把假就绪留给下一趟')

    def test_http_code_not_double_printed(self):
        f = runner_function('nodes_auth_ready')
        self.assertIn('2>/dev/null) || code=000', f,
                      'curl 失败时状态码会串成 000000（真机验证时暴露过）')

    def test_loop_covers_every_node(self):
        f = runner_function('nodes_auth_ready')
        self.assertIn('for ip in "${VM_IPS[@]}"', f,
                      '只探一台会漏掉 rally 逐台试的其它节点')


class TestSegmentCaliber(unittest.TestCase):
    """"open 且非点号"在 OpenSearch 上仍然会被系统索引污染。

    真机（第 2 行 os-bbq）：sidecar 报 7 段，而 index-segments.txt 里每个主分片都是 1 段
    —— 多出来的 4 段来自不带点号前缀的 security-auditlog-YYYY.MM.DD。EZ/ES 的系统索引
    都带点号，所以旧规则在那两家恰好干净，属于漏判而非正确。
    """

    def _m(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            '_bs_seg', os.path.join(ROOT, 'bench-sidecar.py'))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_business_index_wins_over_open_nondot(self):
        m = self._m()
        biz = json.dumps({'_shards': {'total': 3, 'successful': 3, 'failed': 0},
                          'indices': {'sift-release-1m': {'shards': {
                              '0': [{'num_committed_segments': 1, 'segments': {'_a': {}},
                                 'routing': {'primary': True, 'node': 'n1'}}],
                              '1': [{'num_committed_segments': 1, 'segments': {'_b': {}},
                                 'routing': {'primary': True, 'node': 'n2'}}],
                              '2': [{'num_committed_segments': 1, 'segments': {'_c': {}},
                                 'routing': {'primary': True, 'node': 'n3'}}]}}}})
        allstats = json.dumps({'indices': {
            'sift-release-1m': {'primaries': {'segments': {'count': 3}}},
            'security-auditlog-2026.12.02': {'primaries': {'segments': {'count': 4}}},
            '.opendistro_security': {'primaries': {'segments': {'count': 2}}}}})
        listing = json.dumps([{'index': 'sift-release-1m', 'status': 'open'},
                              {'index': 'security-auditlog-2026.12.02', 'status': 'open'},
                              {'index': '.opendistro_security', 'status': 'open'}])
        got = m.segment_stats(biz, allstats, listing)
        self.assertEqual(got['count'], 3, '把非点号系统索引算进来了（真机实测会是 7）')
        self.assertEqual(got['caliber'], 'business_index')
        self.assertIn('security-auditlog-2026.12.02', got['excluded'],
                      '被排除的索引必须留痕，否则差值无从审计')
        self.assertEqual(got['excluded']['security-auditlog-2026.12.02']['count'], 4)

    def test_replica_shards_not_counted(self):
        m = self._m()
        biz = json.dumps({'indices': {'sift-release-1m': {'shards': {
            '0': [{'num_committed_segments': 1, 'routing': {'primary': True}},
                   {'num_committed_segments': 3, 'routing': {'primary': False}}]}}}})
        self.assertEqual(m.business_index_segments(biz)['count'], 1,
                         '副本分片段数不该计入（副本段数与赛末 merge 无关）')

    def test_uses_committed_segments_not_stats_field(self):
        """_segments 与 _stats 的字段名不同：取错键会静默回退到被污染的老口径。"""
        m = self._m()
        only_len = json.dumps({'indices': {'i': {'shards': {
            '0': [{'segments': {'_1': {}, '_2': {}}, 'routing': {'primary': True}}]}}}})
        self.assertEqual(m.business_index_segments(only_len)['count'], 2,
                         'num_committed_segments 缺失时应退回 len(segments)')
        wrong = json.dumps({'indices': {'i': {'shards': {
            '0': [{'num_segments': 1, 'routing': {'primary': True}}]}}}})
        self.assertIsNone(m.business_index_segments(wrong),
                          '只带 _stats 字段名的输入不该被当成 _segments 解析成功')

    def test_falls_back_when_probe_missing(self):
        m = self._m()
        allstats = json.dumps({'indices': {'geonames': {'primaries': {'segments': {'count': 1}}}}})
        listing = json.dumps([{'index': 'geonames', 'status': 'open'}])
        got = m.segment_stats(None, allstats, listing)
        self.assertEqual(got['caliber'], 'open_nondot_all', '老 campaign 的回退路径要标口径')
        self.assertEqual(got['count'], 1)

    def test_real_capture_from_this_campaign(self):
        """端到端：直接吃 48 场战役第 2 行的真机原始探针。"""
        base = os.path.join(ROOT, 'campaigns', 'jdk3-20261203-025221', 'logs', 'fp',
                            'os390-sift1m-os-bbq-r1-wq')
        if not os.path.isdir(base):
            self.skipTest('真机产物不在了（campaign 目录会被清理）')

        def rd(n):
            p = os.path.join(base, n)
            return open(p, encoding='utf-8').read() if os.path.exists(p) else None
        got = self._m().segment_stats(rd('index-segments.txt'), rd('indices-segments.txt'),
                                      rd('indices-list.txt'))
        self.assertEqual(got['count'], 3, '真机每主分片 1 段 × 3 分片')
        self.assertEqual(got['caliber'], 'business_index')


if __name__ == '__main__':
    unittest.main()
