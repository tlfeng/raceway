#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""编排矩阵的唯一定义：tracks/catalog.json 的加载、校验与对账。

分工刻意划在这里：
  - 本文件 + tracks/catalog.json 决定「页面上有哪些格、叫什么、est 多久、归哪族」；
  - vm-bench-lib.sh / run-bench.sh 决定「这个 id 怎么落地」（目录、--track-params、
    challenge、引擎白名单）。
两边都会随赛道增减而变，所以 check() 拿 catalog 去对执行侧文本，缺一条就报出来。
「页面里能勾、起跑时解析不到目录」是最贵的一类错，不该等到跑批才暴露。

catalog.json 里**不写压缩变体**：3 token × 2 source_reuse 是规则不是数据，由
bench-compose 的 build_catalog() 派生；这里只声明基座、开关臂、族布局与 est。

用法：
  python3 bench-tracks.py list                   # id / 展示名 / est / 组
  python3 bench-tracks.py show sift1m-os-disk    # 单条定义
  python3 bench-tracks.py families               # 族卡片（前端网格的原料）
  python3 bench-tracks.py check [--root R]       # 与 tracks/ 目录 + runner 文本对账
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CATALOG = os.path.join(HERE, 'tracks', 'catalog.json')
DEFAULT_ROOT = os.environ.get('RACEWAY_ROOT') or '/opt/raceway'

# runner 侧文本：catalog 里的 id 必须在这些文件里找得到落地分支
RUNNER_FILES = ('vm-bench-lib.sh', 'run-bench.sh')


class Catalog:
    """把 catalog.json 还原成编排代码原来吃的几种结构（dict / tuple / list）。"""

    def __init__(self, raw, path='<memory>'):
        self.raw = raw
        self.path = path
        codec = raw.get('codec') or {}
        self.codec_tokens = list(codec.get('tokens') or [])
        self.token_label = dict(codec.get('label') or {})
        self.token_codec = dict(codec.get('codec') or {})
        self.groups = [tuple(g) for g in raw.get('groups') or []]
        self.groups_meta = [{'key': g[0], 'label': g[1]} for g in self.groups]
        self.families = {
            k: {
                'label': v['label'],
                'note': v.get('note', ''),
                'columns': [(c['key'], c['label']) for c in v.get('columns') or []],
                'rows': [(r['key'], r['label'], r.get('note', '')) for r in v.get('rows') or []],
            }
            for k, v in (raw.get('families') or {}).items()
        }
        self.bases = {}
        for tid, spec in (raw.get('bases') or {}).items():
            if spec.get('codec', True) is False:
                self.bases[tid] = (spec['label'], spec['est'], spec.get('dataset'), False)
            else:
                self.bases[tid] = (spec['label'], spec['est'], spec.get('dataset'))
        self.arms = tuple(
            (a['id'], a['base'], dict(a.get('switches') or {}), a['est_factor'], a.get('engines'))
            for a in raw.get('arms') or []
        )
        self.group_of = dict(raw.get('group_of') or {})
        self.family_members = {
            tid: (m['family'], m['row'], m['col'], m.get('mapping', ''))
            for tid, m in (raw.get('family_members') or {}).items()
        }
        self._validate()

    # ---- 派生视图 -------------------------------------------------------
    def ids(self):
        """全部可编排的赛道 id（基座 + 开关臂；压缩变体由规则派生，不算定义）。"""
        return list(self.bases) + [a[0] for a in self.arms]

    def dir_of(self, tid):
        spec = (self.raw.get('bases') or {}).get(tid)
        if spec is not None:
            return spec.get('dir')
        for a in self.raw.get('arms') or []:
            if a['id'] == tid:
                return a.get('dir')
        return None

    def family_cards(self):
        """族卡片：columns × rows，每格一个可勾的赛道 id（缺格不出现）。"""
        cards = []
        for fkey, spec in self.families.items():
            rows = []
            for rkey, rlabel, rnote in spec['rows']:
                cells = []
                for ckey, _clabel in spec['columns']:
                    tid = next((n for n, (f, r, c, _m) in self.family_members.items()
                                if f == fkey and r == rkey and c == ckey), None)
                    if not tid:
                        continue
                    cells.append({'col': ckey, 'name': tid,
                                  'mapping': self.family_members[tid][3],
                                  'est': self._est_of(tid),
                                  'engines': self._engines_declared(tid)})
                rows.append({'key': rkey, 'label': rlabel, 'note': rnote, 'cells': cells})
            cards.append({'key': fkey, 'label': spec['label'], 'note': spec['note'],
                          'columns': [{'key': k, 'label': v} for k, v in spec['columns']],
                          'rows': rows})
        return cards

    def label_of(self, tid):
        """展示名：基座取文件里的 label，开关臂按 switches 派生（与前端 chips 同口径）。"""
        if tid in self.bases:
            return self.bases[tid][0]
        for a in self.arms:
            if a[0] == tid:
                sw = a[2]
                bits = []
                if sw.get('quant'):
                    bits.append('量化 ' + str(sw['quant']))
                if sw.get('encrypted'):
                    bits.append('索引加密')
                if sw.get('snapshot'):
                    bits.append('快照·' + str(sw['snapshot']))
                return ' · '.join(bits) or tid
        return tid

    def group_for(self, tid):
        """开关臂跟随其基座的组。"""
        if tid in self.group_of:
            return self.group_of[tid]
        for a in self.arms:
            if a[0] == tid:
                return self.group_of.get(a[1], '-')
        return '-'

    def _est_of(self, tid):
        if tid in self.bases:
            return self.bases[tid][1]
        for a in self.arms:
            if a[0] == tid:
                base_est = self.bases.get(a[1], (None, 0))[1]
                return int(round(base_est * a[3]))
        return None

    def _engines_declared(self, tid):
        for a in self.arms:
            if a[0] == tid:
                return a[4]
        return None

    # ---- 校验 -----------------------------------------------------------
    def _validate(self):
        problems = []
        if not self.bases:
            problems.append('bases 为空')
        dup = [t for t in self.ids() if self.ids().count(t) > 1]
        if dup:
            problems.append('id 重复：%s' % sorted(set(dup)))
        for tid, spec in self.bases.items():
            label, est = spec[0], spec[1]
            if not label:
                problems.append('%s 缺 label' % tid)
            if not isinstance(est, int) or not 1 <= est <= 600:
                problems.append('%s 的 est 不合理：%r' % (tid, est))
            if tid not in self.group_of:
                problems.append('%s 没有归组（group_of）' % tid)
        arm_ids = [a[0] for a in self.arms]
        for a in self.arms:
            if a[1] not in self.bases:
                problems.append('开关臂 %s 的基座 %s 不存在' % (a[0], a[1]))
            if not 0 < a[3] <= 5:
                problems.append('开关臂 %s 的 est 系数不合理：%r' % (a[0], a[3]))
        for tid in self.group_of:
            if tid not in self.bases:
                problems.append('group_of 里的 %s 不是基座（%s）' % (tid, '开关臂' if tid in arm_ids else '未知 id'))
        for tid, (fam, row, col, mapping) in self.family_members.items():
            if tid not in self.ids():
                problems.append('族成员 %s 不在基座/开关臂里' % tid)
            spec = self.families.get(fam)
            if not spec:
                problems.append('族成员 %s 指向不存在的族 %s' % (tid, fam))
                continue
            if row not in [r[0] for r in spec['rows']]:
                problems.append('族成员 %s 的行 %s 不在族的 rows 里' % (tid, row))
            if col not in [c[0] for c in spec['columns']]:
                problems.append('族成员 %s 的列 %s 不在族的 columns 里' % (tid, col))
            if not mapping:
                problems.append('族成员 %s 缺 mapping 文案' % tid)
        if problems:
            raise ValueError('%s 定义有误：\n  - %s' % (self.path, '\n  - '.join(problems)))


def load(root=None):
    """读 catalog.json（默认仓库内那份）。root 给定时读 <root>/tracks/catalog.json。"""
    path = os.path.join(root, 'tracks', 'catalog.json') if root else DEFAULT_CATALOG
    with open(path, encoding='utf-8') as f:
        return Catalog(json.load(f), path=path)


def _bash_case_ids(path, func):
    """从 bash 文件里抠出某个函数 case 分支上的 id 字面量（不做求值，只做文本对账）。"""
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read()
    except OSError:
        return None
    m = re.search(r'^%s\(\)\s*\{' % re.escape(func), text, re.M)
    if not m:
        return None
    body = text[m.end():]
    end = body.find('\n}')
    body = body if end < 0 else body[:end]
    ids = set()
    for line in body.splitlines():
        s = line.strip()
        pat = re.match(r'^([A-Za-z0-9][A-Za-z0-9|*_.-]*)\)', s)
        if not pat:
            continue
        for tok in pat.group(1).split('|'):
            tok = tok.strip()
            if tok and tok != '*' and not tok.startswith('-'):
                ids.add(tok)
    return ids


def check(root=None, cat=None):
    """对账：catalog ↔ tracks/ 目录 ↔ runner 文本。

    返回 {'errors': [...], 'warnings': [...]}：
      errors   = 页面能勾但跑不起来（缺目录 / 缺 runner 分支），必须修；
      warnings = runner 支持、页面没列（能跑但看不见），只提示、不阻塞。
    """
    root = root or DEFAULT_ROOT
    cat = cat or load(root if os.path.isdir(os.path.join(root, 'tracks')) else None)
    problems = []
    warnings = []
    for tid in cat.ids():
        d = cat.dir_of(tid)
        if not d:
            problems.append('%s 没有 dir 字段' % tid)
            continue
        tj = os.path.join(root, d, 'track.json')
        if not os.path.exists(tj):
            problems.append('%s → %s 里没有 track.json' % (tid, d))
    # 族成员必须在清单里，且每族每格至多一个 id
    cells = {}
    for tid, (fam, row, col, _m) in cat.family_members.items():
        cells.setdefault((fam, row, col), []).append(tid)
    for key, tids in cells.items():
        if len(tids) > 1:
            problems.append('族 %s 的格子 %s/%s 有多个 id：%s' % (key[0], key[1], key[2], tids))
    # 执行侧文本：catalog 的 id 能不能落地
    texts = {}
    for name in RUNNER_FILES:
        p = os.path.join(root, name)
        try:
            with open(p, encoding='utf-8') as f:
                texts[name] = f.read()
        except OSError:
            problems.append('找不到 %s（对账跑不全）' % name)
    if texts:
        all_text = '\n'.join(texts.values())
        for tid in cat.ids():
            if tid not in all_text:
                problems.append('%s 在 runner 文本里找不到（track_dir/track_params 没分支？）' % tid)
        # 反向：track_params 分支里写了、catalog 里没有的 id（多半是改名的残留）
        tp = _bash_case_ids(os.path.join(root, 'vm-bench-lib.sh'), 'track_params')
        if tp is None:
            problems.append('vm-bench-lib.sh 里找不到 track_params()（版本不对？）')
        else:
            known = set(cat.ids())
            stale = sorted(t for t in tp if t not in known and '*' not in t
                           and re.search(r'[a-z]', t) and not t.startswith(('LITE', 'SIFT', 'HVIK')))
            if stale:
                warnings.append('runner 支持但编排页没列：%s（要用就在 catalog.json 补条目）' % stale)
    return {'errors': problems, 'warnings': warnings}


def _main(argv=None):
    ap = argparse.ArgumentParser(description='编排矩阵定义（tracks/catalog.json）的查询与对账')
    ap.add_argument('--root', default=None, help='部署根（默认仓库内；check 默认 /opt/raceway）')
    ap.add_argument('cmd', choices=('list', 'show', 'families', 'check'))
    ap.add_argument('id', nargs='?')
    a = ap.parse_args(argv)
    cat = load(a.root)
    if a.cmd == 'list':
        for tid in cat.ids():
            print('%-18s %-40s %3smin  %s' % (tid, cat.label_of(tid), cat._est_of(tid),
                                              cat.group_for(tid)))
        return 0
    if a.cmd == 'show':
        if not a.id:
            print('用法: bench-tracks.py show <id>', file=sys.stderr)
            return 2
        spec = cat.raw.get('bases', {}).get(a.id)
        if spec is None:
            spec = next((x for x in cat.raw.get('arms') or [] if x['id'] == a.id), None)
        if spec is None:
            print('没有这个赛道: %s' % a.id, file=sys.stderr)
            return 2
        print(json.dumps(spec, ensure_ascii=False, indent=2))
        return 0
    if a.cmd == 'families':
        print(json.dumps(cat.family_cards(), ensure_ascii=False, indent=2))
        return 0
    res = check(a.root, cat)
    for w in res['warnings']:
        print('提示：%s' % w)
    if res['errors']:
        print('对账失败 %d 项：' % len(res['errors']))
        for p in res['errors']:
            print('  - %s' % p)
        return 1
    print('对账通过：%d 个赛道、%d 个族、%d 个组'
          % (len(cat.ids()), len(cat.families), len(cat.groups)))
    return 0


if __name__ == '__main__':
    sys.exit(_main())
