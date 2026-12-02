#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bench-sidecar.py —— 每场 race 的 sidecar 组装器（方案 §4）

用法（由 run-bench.sh 每场调用一次）:
  bench-sidecar.py --raw DIR --out FILE --campaign C --fid F --phase w|q --race-id ID \
      --car A --track TK --challenge CH --round N --attempt K --track-dir D --track-params "..." \
      --heap 16g --cores 32 --pkg PATH --jdk-want "25|TencentKonaJDK" --env-id bench-3node-32c32g

raw 目录里是编排抓好的原始探针（缺失项记 null，不猜值）:
  nodes-info.txt  curl "_nodes/_all/jvm,os,process,settings"（版本/JDK/heap_max/核数）
  nodes-stats.txt curl "_nodes/_all/stats/jvm,os,process,indices"（heap_used/GC/docs 实测）
  jdk-<ip>.txt    该节点 /infini/easysearch/jdk/bin/java -version 原文
  host.txt        发压机指纹 key=value
  vm-<ip>.txt     虚机指纹 key=value（nproc/mem/disk/kernel/thp/max_map_count/swap）
  virsh.txt       宿主机侧 `name|vcpu|mem_kib|vcpupin数` 每行一节点
  packages.txt    campaign PACKAGES.txt 内容
"""
import argparse
import ast
import datetime
import hashlib
import json
import os
import re
import sys

# track 目录里 git 定版定义的体积上限（现有的 git 内最大 spec 不到 1MB）。
# 运行时产物不该被读：软链（语料）与超限文件一律跳过，否则在压测机上
# 会把 GB 级语料整读进内存（hv1024 语料 22.7GB，读入即挂死 sidecar）。
SPEC_MAX_BYTES = 64 << 20


def read(raw, name):
    p = os.path.join(raw, name)
    if not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8", errors="replace") as f:
        return f.read()


def kv(text):
    """key=value 文本 → dict（忽略空行与非 kv 行）"""
    out = {}
    if not text:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or "=" not in line or line.startswith("#"):
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def num(v, default=None):
    try:
        return int(v) if re.fullmatch(r"-?\d+", str(v)) else float(v)
    except (TypeError, ValueError):
        return default


def heap_mb(declared):
    m = re.fullmatch(r"(\d+)([gm])", str(declared or "").lower())
    if not m:
        return num(declared)
    return int(m.group(1)) * (1024 if m.group(2) == "g" else 1)


# ---------- 赛道 spec：外部集群运行参数与语料规模（rally race.json 不记这些） ----------
# operation 级参数（target-throughput / clients / iterations）决定了 rally 的 latency 口径：
#   设了 target-throughput → 开环节流 → latency 是端到端（含发压机积压）
#   没设 → 闭环 → latency ≡ service_time
# 这个信息只在赛道 spec 里，race.json 不记，必须在这里解析出来落进 sidecar，
# 否则下游只能靠"latency 与 service_time 是否相等"反推（反推在没饱和时不可靠）。
_OP_RE = re.compile(r'"operation"\s*:\s*"([a-z0-9_-]+)"(?P<rest>[^{}]*?)\}', re.S)


def parse_operations(blob):
    """赛道 spec 文本 → {operation 名: {target_throughput, clients, iterations, warmup_iterations}}"""
    out = {}
    for m in _OP_RE.finditer(blob or ""):
        name, rest = m.group(1), m.group("rest")
        op = {}
        for key, field in (("target-throughput", "target_throughput"),
                           ("clients", "clients"),
                           ("iterations", "iterations"),
                           ("warmup-iterations", "warmup_iterations")):
            mm = re.search(r'"%s"\s*:\s*([0-9.]+)' % re.escape(key), rest)
            if mm:
                try:
                    op[field] = float(mm.group(1)) if "." in mm.group(1) else int(mm.group(1))
                except ValueError:
                    pass
        if op:
            out[name] = op
    return out


def latency_modes_of(operations):
    """operation → latency 口径（地面真值，不靠反推）"""
    modes = {}
    for name, op in (operations or {}).items():
        modes[name] = "open_loop" if op.get("target_throughput") else "closed_loop"
    return modes


def track_meta(track_dir, track_params, mapping_text=None, settings_text=None):
    tp = dict(kv_track_params(track_params))
    res = {
        "shards": num(tp.get("number_of_shards")),
        "replicas": num(tp.get("number_of_replicas")),
        "bulk_size": num(tp.get("bulk_size")),
        "clients": num(tp.get("bulk_indexing_clients")),
        "overrides": tp,
        "corpus": None,
        "corpus_docs": None,
        "corpus_source": None,
        "operations": {},
        "latency_modes": {},
        "source": {"bulk_size": None, "clients": None, "corpus_docs": None},
        "knn_params": parse_knn_params('', {}, track_params=tp, mapping_text=mapping_text),
    }
    measured_settings = index_settings(settings_text) or {}
    for setting, field in (('number_of_shards', 'shards'), ('number_of_replicas', 'replicas')):
        values = []
        for settings in measured_settings.values():
            value = settings.get('index.' + setting)
            if value is None:
                value = (settings.get('index') or {}).get(setting)
            values.append(num(value))
        if values and all(value is not None and value == values[0] for value in values):
            res[field] = values[0]
            res['source'][field] = 'index settings measured'
    if not track_dir or not os.path.isdir(track_dir):
        return res
    tj = os.path.join(track_dir, "track.json")
    if os.path.isfile(tj):
        t = read(track_dir, "track.json")
        m = re.search(r'"corpora"\s*:\s*\[\s*\{[^}]*?"name"\s*:\s*"([^"]+)"', t, re.S)
        if m:
            res["corpus"] = m.group(1)
        m = re.search(r'"source-path"\s*:\s*"([^"]+)"', t)
        if m:
            res["corpus_source"] = m.group(1)
        m = re.search(r'"document-count"\s*:\s*(\d+)', t)
        if m:
            res["corpus_docs"] = int(m.group(1))
            res["source"]["corpus_docs"] = "track.json"
    # spec 里的 jinja 默认值（未被 --track-params 覆盖时即为实际生效值）
    spec = []
    op_files = {}
    py_blob = []
    for sub in ("operations", "challenges", "."):
        d = os.path.join(track_dir, sub)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            p = os.path.join(d, fn)
            if os.path.islink(p) or not os.path.isfile(p) or os.path.getsize(p) > SPEC_MAX_BYTES:
                continue
            if fn.endswith(".json"):
                t = read(d, fn) or ""
                spec.append(t)
                op_files[sub + '/' + fn] = t
            elif fn.endswith(".py"):
                py_blob.append(read(d, fn) or "")
    blob = "\n".join(spec)
    rendered_index = render_param_values(read(track_dir, 'index.json'), tp)
    for setting, field in (('number_of_shards', 'shards'), ('number_of_replicas', 'replicas')):
        if res[field] is None:
            match = re.search(r'"(?:index\.)?%s"\s*:\s*(\d+)' % setting, rendered_index)
            if match:
                res[field] = int(match.group(1))
                res['source'][field] = 'track index rendered'
    for key, pat in (("bulk_size", r'"bulk-size"\s*:\s*\{\{\s*bulk_size\s*\|\s*default\((\d+)\)\}\}'),
                     ("clients", r'"clients"\s*:\s*\{\{\s*bulk_indexing_clients\s*\|\s*default\((\d+)\)\}\}')):
        if res[key] is None:
            m = re.search(pat, blob)
            if m:
                res[key] = int(m.group(1))
                res["source"][key] = "track spec default"
    res["operations"] = parse_operations(blob)
    res["latency_modes"] = latency_modes_of(res["operations"])
    res["knn_params"] = parse_knn_params(blob, op_files, "\n".join(py_blob),
                                          track_params=tp, mapping_text=mapping_text)
    return res


def render_param_values(blob, params):
    """只替换参数及字面量 default，不执行模板代码；未知表达式留空，绝不落库 Jinja。"""
    def replace(match):
        expr = match.group(1).strip()
        parsed = re.fullmatch(r"([a-zA-Z_]\w*)(?:\s*\|\s*default\((.*?)\))?", expr)
        if not parsed:
            return ''
        name, default = parsed.groups()
        value = params.get(name)
        if value is None and default is not None:
            try:
                value = ast.literal_eval(default.strip())
            except (ValueError, SyntaxError):
                value = None
        return str(value) if value is not None else ''
    return re.sub(r'\{\{(.*?)\}\}', replace, blob or '', flags=re.S)


def mapping_knn_params(mapping_text):
    """从实测 mapping 中取 dense_vector / knn_vector，冲突字段不混成一套配置。"""
    if not mapping_text:
        return None
    try:
        mapping = json.loads(mapping_text) if isinstance(mapping_text, str) else mapping_text
    except (ValueError, TypeError):
        return None
    vectors = []
    def visit(value):
        if not isinstance(value, dict):
            return
        kind = value.get('type')
        if kind in ('dense_vector', 'knn_vector'):
            options = value.get('index_options') or {}
            method = value.get('method') or {}
            parameters = method.get('parameters') or {}
            record = {'dims': value.get('dims', value.get('dimension')),
                      'element_type': value.get('element_type', value.get('data_type')),
                      'index_type': options.get('type') or method.get('name'),
                      'm': options.get('m', parameters.get('m')),
                      'ef_construction': options.get('ef_construction', parameters.get('ef_construction')),
                      'engine': method.get('engine'), 'encoder': parameters.get('encoder'),
                      'mode': value.get('mode'), 'compression_level': value.get('compression_level')}
            vectors.append({k: v for k, v in record.items() if v is not None})
        for child in value.values():
            if isinstance(child, dict):
                visit(child)
    visit(mapping)
    if not vectors:
        return None
    keys = set().union(*(v.keys() for v in vectors))
    agreed = {k: vectors[0][k] for k in keys if k in vectors[0]
              and all(v.get(k) == vectors[0][k] for v in vectors)}
    agreed['index_params_source'] = 'index mapping measured'
    return agreed


def parse_knn_params(spec_blob, op_files, py_blob='', track_params=None, mapping_text=None):
    """KNN 参数以实测 mapping 优先；声明只做参数/default 渲染，不保存 Jinja。"""
    tp = dict(kv_track_params(track_params)) if isinstance(track_params, str) else (track_params or {})
    spec = render_param_values(spec_blob, tp)
    p = {}
    for key, field in (('dims', 'dims'), ('dimension', 'dims')):
        match = re.search(r'"%s"\s*:\s*(\d+)' % key, spec)
        if match:
            p[field] = int(match.group(1))
            break
    for key in ('element_type', 'index_type'):
        pattern = (r'"element_type"\s*:\s*"([^"{}]+)"' if key == 'element_type'
                   else r'"index_options"\s*:\s*\{[^}]*?"type"\s*:\s*"([^"{}]+)"')
        match = re.search(pattern, spec, re.S)
        if match:
            p[key] = match.group(1)
    # OpenSearch 的 knn_vector 使用 method.name/engine/parameters。
    method = re.search(r'"method"\s*:\s*\{(.*?)\n?\s*\}', spec, re.S)
    if method:
        for key, field in (('name', 'index_type'), ('engine', 'engine')):
            match = re.search(r'"%s"\s*:\s*"([^"{}]+)"' % key, method.group(1))
            if match:
                p[field] = match.group(1)
    for key in ('m', 'ef_construction'):
        match = re.search(r'"(?:index_options|parameters)"\s*:\s*\{[^}]*?"%s"\s*:\s*(\d+)' % key,
                          spec, re.S)
        if match:
            p[key] = int(match.group(1))
    for key in ('mode', 'compression_level'):
        match = re.search(r'"%s"\s*:\s*"([^"{}]+)"' % key, spec)
        if match:
            p[key] = match.group(1)
    if p:
        p['index_params_source'] = 'track spec rendered'
    measured = mapping_knn_params(mapping_text)
    if measured:
        # 不拿声明补实测缺失值（引擎默认值未知），避免把拒绝/回落掩盖成声明成功。
        p = measured
    operation_texts = [render_param_values(text, tp) for text in (op_files or {}).values()]
    search_blob = '\n'.join(operation_texts + [spec, py_blob or ''])
    for names, field in ((r'num[-_]candidates', 'num_candidates'), (r'ef[-_]search', 'ef_search')):
        match = re.search(r'"(?:%s)"\s*:\s*(\d+)' % names, search_blob) or \
                re.search(r'"(?:%s)"\s*,\s*(\d+)' % names, search_blob)
        override = tp.get(field) or tp.get(field.replace('_', '-'))
        value = num(override) if override is not None else (int(match.group(1)) if match else None)
        if value is not None:
            p[field] = value
    if 'ef_search' in p:
        p['search_budget_type'] = 'ef_search'
    elif 'num_candidates' in p:
        p['search_budget_type'] = 'num_candidates'
    operation_rows = []
    for text in operation_texts:
        try:
            operations = json.loads(text)
        except (ValueError, TypeError):
            try:
                # operations/default.json 是多个 JSON 对象的片段（由 track collect 拼成数组）。
                operations = json.loads('[' + text + ']')
            except (ValueError, TypeError):
                continue
        if isinstance(operations, dict):
            operations = [operations]
        if isinstance(operations, list):
            operation_rows.extend(op for op in operations if isinstance(op, dict))
    kmap, budgets = {}, {}
    for operation in operation_rows:
        name, k = operation.get('name'), operation.get('k')
        if not name:
            continue
        if type(k) is int:
            kmap[name] = k
        for field in ('ef_search', 'num_candidates'):
            value = operation.get(field, operation.get(field.replace('_', '-')))
            if type(value) is int:
                budgets[name] = {'type': field, 'value': value}
                break
    if budgets:
        p['search_budget_by_task'] = budgets
        # 多任务预算不同，单个 scalar 不能冒充整场统一预算。
        for field in ('ef_search', 'num_candidates'):
            values = {b['value'] for b in budgets.values() if b['type'] == field}
            if len(values) > 1:
                p.pop(field, None)
    if kmap:
        p['k_by_task'] = kmap
    return p or None


# ---------- 段数口径修正：只数 open 且非 "." 开头的业务索引 ----------
# rally 赛末采的 _all.primaries.segments.count 是 _all 混合口径：.security 等系统
# 索引的碎片（EZ 3.0.0 实测 8 docs/8 段且永不合并）被一并计入，EZ 恒比 ES 多 8 段，
# 跨引擎比段数不可用 —— 见 raceway/docs/FINDING-ez-forcemerge-segment-count-20261113.md。
# 这里用每索引 stats（indices-segments.txt）+ _cat/indices 状态（indices-list.txt）
# 重算干净口径：open 且索引名不以 "." 开头。被排除项原样留痕，差值可审计。
def probe_json(text):
    """curl 输出 → JSON（容忍 curl 报错前缀/数组根；解析不了返回 None）"""
    if not text:
        return None
    t = text.strip()
    for start in (t.find("{"), t.find("[")):
        if start >= 0:
            try:
                return json.loads(t[start:])
            except (ValueError, json.JSONDecodeError):
                pass
    return None


# ---------- 业务索引体积：节点求和口径含系统索引，跨引擎不等价 ----------
# 与 segments_open_nondot 同一笔账：段数早已按 open 且非 "." 修正，体积一直没修。
# 探针缺席/不可解析一律返回 None —— 宁缺口径，不拿节点求和冒充索引口径。
def index_size_stats(text):
    """<index>/_stats/store,docs → {primary_store_bytes, total_store_bytes, docs, shards} | None"""
    j = probe_json(text)
    if not isinstance(j, dict) or not isinstance(j.get("indices"), dict):
        return None
    # 两种 level 都要认：默认 level=indices 时 primaries/total 挂在 indices.<索引名> 下
    # （实测 ES 9.5.6 / EZ 3.0.0 都是这个形状），只有 level=shards 之类才直接在 indices 上。
    node = j["indices"]
    name = None
    if "primaries" not in node and "total" not in node:
        named = [(k, v) for k, v in node.items()
                 if isinstance(v, dict) and ("primaries" in v or "total" in v)]
        if len(named) != 1:
            return None
        name, node = named[0]
    p = node.get("primaries") or {}
    t = node.get("total") or {}
    out = {}
    if name:
        out["index"] = name
    if (p.get("store") or {}).get("size_in_bytes") is not None:
        out["primary_store_bytes"] = p["store"]["size_in_bytes"]
    if (t.get("store") or {}).get("size_in_bytes") is not None:
        out["total_store_bytes"] = t["store"]["size_in_bytes"]
    if (p.get("docs") or {}).get("count") is not None:
        out["docs"] = p["docs"]["count"]
    sh = j.get("_shards") or {}
    if sh:
        out["shards"] = {"total": num(sh.get("total")), "successful": num(sh.get("successful")),
                         "failed": num(sh.get("failed"))}
    return out or None


def segments_open_nondot(stats_text, list_text):
    """(每索引段数 stats, _cat/indices 状态) → {count, per_index, excluded} | None

    两个探针任一缺失/不可解析都返回 None（缺探针不猜值，沿用旧口径并留痕）。
    """
    stats = probe_json(stats_text)
    listing = probe_json(list_text)
    if not stats or not isinstance(listing, list) or not listing:
        return None
    status_of = {}
    for it in listing:
        if isinstance(it, dict) and it.get("index"):
            status_of[it["index"]] = it.get("status")
    per, excluded = {}, {}
    for name, st in (stats.get("indices") or {}).items():
        cnt = (((st or {}).get("primaries") or {}).get("segments") or {}).get("count")
        if not isinstance(cnt, (int, float)) or isinstance(cnt, bool):
            continue
        stt = status_of.get(name)
        if stt != "open" or name.startswith("."):
            excluded[name] = {"count": cnt, "status": stt or "unknown"}
        else:
            per[name] = cnt
    if not per and not excluded:
        return None
    return {"count": sum(per.values()), "per_index": per or None,
            "excluded": excluded or None}


def business_index_segments(text):
    """<index>/_segments → {index, count} | None（只数主分片，副本不计）

    这是唯一"就是赛道那个索引"的段数探针。`_all/_stats/segments` 的 open-非点号汇总
    在 OpenSearch 上会被非点号系统索引污染（security-auditlog-YYYY.MM.DD 实测 +4 段）。
    """
    j = probe_json(text)
    if not isinstance(j, dict) or not isinstance(j.get("indices"), dict) or len(j["indices"]) != 1:
        return None
    (name, body), = list(j["indices"].items())
    total = 0
    seen = 0
    for shards in ((body or {}).get("shards") or {}).values():
        for sh in (shards or []):
            if not (sh.get("routing") or {}).get("primary", True):
                continue        # 副本分片段数与赛末 merge 无关
            # _segments 用 num_committed_segments；num_segments 是 _stats 的字段名
            n = sh.get("num_committed_segments")
            if not isinstance(n, int):
                seg = sh.get("segments")
                n = len(seg) if isinstance(seg, dict) else None
            if isinstance(n, int):
                total += n
                seen += 1
    if not seen:
        return None
    return {"index": name, "count": total,
            "shards": seen if seen else None}


def segment_stats(index_text, stats_text, list_text):
    """段数口径：业务索引优先，回退 open-非点号汇总，两者都缺才返回 None。"""
    biz = business_index_segments(index_text)
    base = segments_open_nondot(stats_text, list_text)
    if not biz:
        if base:
            base.setdefault("caliber", "open_nondot_all")
        return base
    out = {"count": biz["count"], "per_index": {biz["index"]: biz["count"]},
           "caliber": "business_index", "excluded": {}}
    if base:
        excl = dict(base.get("excluded") or {})
        for name, cnt in (base.get("per_index") or {}).items():
            if name != biz["index"]:
                excl[name] = {"count": cnt, "status": "open", "reason": "非本赛道索引"}
        out["excluded"] = excl or None
    return out


def node_extras(full_stats_text):
    """从完整 _nodes/stats 探针里取"引擎压力与健康"指标。

    只取拿得到就落、拿不到就不落 —— 旧探针不含这些字段。
    缺它们的后果：压测中"是不是把线程池打爆了""缓存命中多少"
    "引擎侧累计查询耗时"全部无法回答，饱和与限流在数据上不可区分。
    """
    nodes = load_nodes(full_stats_text)
    out = {}
    for nid, n in nodes.items():
        e = {}
        tp = n.get("thread_pool") or {}
        for pool in ("search", "write", "get", "force_merge"):
            p = tp.get(pool) or {}
            if p:
                e["thread_pool_%s" % pool] = {
                    "rejected": p.get("rejected"), "queue": p.get("queue"),
                    "active": p.get("active"), "completed": p.get("completed"),
                }
        br = n.get("breaker") or {}
        if br:
            e["breaker_tripped"] = sum((v or {}).get("tripped", 0) for v in br.values())
            e["breaker_tripped_count"] = {k: (v or {}).get("tripped") for k, v in br.items()}
        qc = ((n.get("indices") or {}).get("query_cache") or {})
        if qc:
            e["query_cache"] = {"hit_count": qc.get("hit_count"),
                                "miss_count": qc.get("miss_count"),
                                "memory_size_in_bytes": qc.get("memory_size_in_bytes")}
        idx = n.get("indices") or {}
        s = idx.get("search") or {}
        if s:
            e["engine_query_time_ms"] = s.get("query_time_in_millis")
            e["engine_query_total"] = s.get("query_total")
        i = idx.get("indexing") or {}
        if i:
            e["engine_index_time_ms"] = i.get("index_time_in_millis")
            e["engine_index_total"] = i.get("index_total")
        seg = idx.get("segments") or {}
        if seg:
            # 注意：节点统计是「该节点上所有索引」的混合口径（业务索引+系统索引碎片），
            # 跨引擎比较要用 segment_stats（open 且非 "." 索引，见 segments_open_nondot）
            e["segment_count"] = seg.get("count")
        st = idx.get("store") or {}
        if st.get("size_in_bytes"):
            e["store_size_bytes"] = st["size_in_bytes"]
            e["store_size_gb"] = round(st["size_in_bytes"] / 1e9, 3)
        dc = idx.get("docs") or {}
        if dc.get("count") is not None:
            e["doc_count"] = dc["count"]
        fs = n.get("fs") or {}
        if fs:
            tot = fs.get("total") or {}
            e["disk_total_gb"] = round((tot.get("total_in_bytes") or 0) / 1e9, 2) or None
            e["disk_free_gb"] = round((tot.get("free_in_bytes") or 0) / 1e9, 2) or None
        pr = n.get("process") or {}
        if pr.get("cpu"):
            e["process_cpu_percent"] = (pr.get("cpu") or {}).get("percent")
        if e:
            out[nid] = e
    return out or None


def kv_track_params(s):
    out = []
    for part in (s or "").split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            out.append((k.strip(), v.strip()))
    return out


# ---------- rally _nodes 实测（Easysearch 只认 info/stats 两路，fs/filesystem/mem 等 metric 名会 400） ----------
def load_nodes(text):
    if not text:
        return {}
    try:
        return json.loads(text[text.index("{"):]).get("nodes") or {}
    except (ValueError, json.JSONDecodeError):
        return {}


def mb(v):
    return int(v / 1048576) if isinstance(v, (int, float)) else None


def mbf(v):
    """KB~MB 量级的小计数保留两位小数：int 截断会把 0.8MB 抹成 0，分不清"没报"和"很小\""""
    return round(v / 1048576, 2) if isinstance(v, (int, float)) else None


def gc_of(n):
    col = ((n.get("jvm") or {}).get("mem") or {}).get("gc", {}).get("collectors", {}) \
        or ((n.get("jvm") or {}).get("gc", {}) or {}).get("collectors", {})
    out = {}
    for gen in ("young", "old"):
        c = col.get(gen) or {}
        out[f"{gen}_count"] = c.get("collection_count")
        out[f"{gen}_time_ms"] = c.get("collection_time_in_millis")
    return out


def nodes_measured(info_text, stats_text):
    info, stats = load_nodes(info_text), load_nodes(stats_text)
    out = []
    for nid in sorted(set(info) | set(stats)):
        n = dict(info.get(nid) or {})
        s = stats.get(nid) or {}
        jvm_i, os_i = n.get("jvm") or {}, n.get("os") or {}
        jvm_s, os_s = s.get("jvm") or {}, s.get("os") or {}
        idx = (s.get("indices") or {}).get("docs") or {}
        # 段内存只记仍在真实计数的 on-heap 三项：rally 经 index stats 采的
        # terms/norms/doc_values/points 等六项在新 Lucene（ES 8.19、ez240/250 实测）
        # 已衰减为恒 0（reader 挪到 mmap 堆外），
        # index_writer/version_map/fixed_bit_set 仍是实值
        seg = (s.get("indices") or {}).get("segments") or {}
        rec = {
            "name": n.get("name") or s.get("name"),
            "ip": n.get("host") or n.get("ip") or (s.get("host") or s.get("ip")),
            "version_measured": n.get("version"),
            "roles": ",".join(sorted(n.get("roles", []))) or None,
            "jdk_version_measured": jvm_i.get("version"),
            "jvm_vm_version_measured": jvm_i.get("vm_version"),
            "jvm_heap_flags": [x for x in (jvm_i.get("input_arguments") or []) if "Xm" in x] or None,
            "heap_max_mb": mb((jvm_i.get("mem") or {}).get("heap_max_in_bytes")),
            "available_processors_measured": os_i.get("available_processors"),
            "kernel_measured": os_i.get("kernel") or os_s.get("name"),
            "uptime_ms": jvm_s.get("uptime_in_millis") or jvm_i.get("uptime_in_millis"),
            "heap_used_mb": mb(((jvm_s.get("mem") or {}).get("heap_used_in_bytes"))),
            "cpu_load_average_1m": (os_s.get("cpu") or {}).get("load_average"),
            "docs_total_measured": idx.get("count"),
            "index_writer_memory_mb": mbf(seg.get("index_writer_memory_in_bytes")),
            "version_map_memory_mb": mbf(seg.get("version_map_memory_in_bytes")),
            "fixed_bit_set_memory_mb": mbf(seg.get("fixed_bit_set_memory_in_bytes")),
        }
        rec.update({k: v for k, v in gc_of(s).items() if v is not None})
        out.append(rec)
    return out


def jdk_per_node(raw, ips):
    out = []
    for ip in ips:
        t = read(raw, f"jdk-{ip}.txt")
        lines = [l.strip() for l in (t or "").splitlines() if l.strip()][:3]
        out.append({"ip": ip, "java_version": lines or None})
    return out


def main():
    a = argparse.ArgumentParser()
    for k in ("raw", "out", "campaign", "fid", "phase", "race_id", "car", "track", "challenge",
              "heap", "cores", "pkg", "jdk_want", "env_id", "track_dir"):
        # --arm 是 --car 的旧名：改名前的调用方（含远端旧脚本）仍可用
        names = ("--car", "--arm") if k == "car" else ("--" + k.replace("_", "-"),)
        a.add_argument(*names, dest=k, required=k in ("raw", "out", "campaign", "fid"))
    a.add_argument("--round", type=int, default=None)
    a.add_argument("--attempt", type=int, default=1)
    a.add_argument("--track-params", default="")
    args = a.parse_args()

    ips = sorted({re.fullmatch(r"vm-([0-9.]+)\.txt", f).group(1)
                  for f in os.listdir(args.raw) if re.fullmatch(r"vm-[0-9.]+\.txt", f)})

    virsh = {}
    for line in (read(args.raw, "virsh.txt") or "").splitlines():
        parts = line.split("|")
        if len(parts) >= 3:
            virsh[parts[0]] = {"vcpu": num(parts[1]), "mem_gib": num(float(parts[2]) / 1048576) if parts[2] else None,
                               "vcpupin": (parts[3] if len(parts) > 3 else "0")}

    vm_fp = {}
    for ip in ips:
        d = kv(read(args.raw, f"vm-{ip}.txt"))
        thp_raw = d.get("thp") or ""
        m = re.search(r"\[(\w+)\]", thp_raw)
        vm_fp[ip] = {
            "ip": ip, "hostname": d.get("hostname"), "name": d.get("name"),
            "nproc_inside": num(d.get("nproc")),
            "mem_gb": round(num(d.get("mem_mb"), 0) / 1024.0, 1) if d.get("mem_mb") else None,
            "disk_avail_gb": num((d.get("disk_avail_gb") or "").strip("G")), "kernel": d.get("kernel"),
            # 磁盘类型/设备：写入性能的一阶因子，换 NVMe→SATA 的结论没有它做不出来
            "disk_path": d.get("disk_path"), "disk_type": d.get("disk_type"),
            "disk_rota": d.get("disk_rota"),
            "thp": m.group(1) if m else (thp_raw or None), "thp_raw": thp_raw or None,
            "max_map_count": num(d.get("max_map_count")),
            "swap_lines": num(d.get("swap_lines")), "cpu_model": d.get("cpu_model"),
            "vcpu_hypervisor": virsh.get(d.get("name", ""), {}).get("vcpu"),
            "mem_gib_hypervisor": virsh.get(d.get("name", ""), {}).get("mem_gib"),
            "cpu_pinning_hypervisor": virsh.get(d.get("name", ""), {}).get("vcpupin"),
        }

    host = kv(read(args.raw, "host.txt"))
    tm = track_meta(args.track_dir, args.track_params, read(args.raw, "index-mapping.txt"),
                    read(args.raw, "index-settings.txt"))
    pkg = read(args.raw, "packages.txt") or ""
    sha = None
    if args.pkg:
        m = re.search(r"([0-9a-f]{64})\s+\S*" + re.escape(os.path.basename(args.pkg)), pkg)
        sha = m.group(1) if m else None
    jdk_want_major, _, jdk_want_vendor = (args.jdk_want or "").partition("|")
    measured = nodes_measured(read(args.raw, "nodes-info.txt") or read(args.raw, "nodes.txt"),
                              read(args.raw, "nodes-stats.txt"))
    jdk_raw = jdk_per_node(args.raw, ips)

    def detect_vendor(text):
        if "TencentKonaJDK" in text:
            return "TencentKonaJDK"
        if "GraalVM" in text:
            return "GraalVM"
        if "OpenJDK" in text or "openjdk" in text:
            return "OpenJDK"
        return None

    raw_by_ip = {r["ip"]: " ".join(r["java_version"] or []) for r in jdk_raw}
    per_node = []
    for m in measured:
        vd = detect_vendor(raw_by_ip.get(m["ip"], "")) or detect_vendor(m["jvm_vm_version_measured"] or "")
        per_node.append({"ip": m["ip"], "name": m["name"],
                         "major_measured": m["jdk_version_measured"], "vendor_detected": vd})
    match_want = None
    if jdk_want_major and jdk_want_vendor and per_node:
        match_want = all(str(n["major_measured"] or "").split(".")[0] == jdk_want_major
                         and n["vendor_detected"] == jdk_want_vendor for n in per_node)

    doc = {
        "schema": "sidecar-v1",
        "captured_at_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "run": {
            "campaign": args.campaign, "fid": args.fid, "phase": args.phase,
            "race_id": args.race_id or None, "car": args.car, "track": args.track,
            "challenge": args.challenge, "round": args.round, "attempt": args.attempt,
        },
        "engine": {
            # 从包名推导，不能写死 easysearch：写死会让 es819 车出现
            # name=easysearch 而 pkg/version=8.19.23 的自相矛盾
            "name": engine_name(args.pkg),
            "pkg": os.path.basename(args.pkg) if args.pkg else None,
            "pkg_sha256": sha,
            "version_from_pkg": version_from_pkg(args.pkg),
            "version_measured_nodes": sorted({m["version_measured"] for m in measured if m["version_measured"]}) or None,
        },
        "jdk": {
            "declared_car": args.car,
            "want": {"major": jdk_want_major or None, "vendor": jdk_want_vendor or None},
            "measured_nodes": [m["jdk_version_measured"] for m in measured] or None,
            "measured_vm_versions": [m["jvm_vm_version_measured"] for m in measured] or None,
            "java_version_raw_per_node": jdk_raw,
            "per_node": per_node or None,
            "match_want": match_want,
        },
        "run_params": {
            "heap_declared": args.heap, "heap_declared_mb": heap_mb(args.heap),
            "heap_max_measured_mb": [m["heap_max_mb"] for m in measured] or None,
            "cores_declared": num(args.cores),
            "available_processors_measured": [m["available_processors_measured"] for m in measured] or None,
            "index_writer_memory_measured_mb": [m["index_writer_memory_mb"] for m in measured] or None,
            "version_map_memory_measured_mb": [m["version_map_memory_mb"] for m in measured] or None,
            "fixed_bit_set_memory_measured_mb": [m["fixed_bit_set_memory_mb"] for m in measured] or None,
            "shards": tm["shards"], "replicas": tm["replicas"],
            "bulk_size": tm["bulk_size"], "clients": tm["clients"],
            "params_source": tm["source"], "track_params_passed": args.track_params or None,
            # operation 级参数与 latency 口径（地面真值）：rally 的 latency 在开环 task
            # （设了 target-throughput）里含发压机积压，闭环 task 里 ≡ service_time。
            # 没有这一项，下游只能靠"latency 是否等于 service_time"反推 —— 反推在
            # 没饱和时会把开环 task 误判成闭环。
            "operations": tm["operations"] or None,
            "latency_modes": tm["latency_modes"] or None,
            # KNN 索引/查询参数：不记就只能比吞吐，无法判断"快"是算法更优还是候选集不同
            "knn_params": tm["knn_params"],
            # 集群里实测生效的索引 settings（codec/source_reuse 类结论的可证明来源：
            # 赛道烘了某行 ≠ 引擎真接受了那行，ES 拒绝未知设置时会静默回落到默认编码）
            "index_settings_measured": index_settings(read(args.raw, "index-settings.txt")),
        },
        "corpus": {"name": tm["corpus"], "docs": tm["corpus_docs"],
                   "source_path": tm["corpus_source"],
                   "spec_hash": corpus_spec_hash(tm)},
        "cluster_measured": measured,
        "cluster_extras": node_extras(read(args.raw, "nodes-stats-full.txt")),
        # 段数干净口径（open 且非 "." 系统索引）：跨引擎比段数用它，
        # 不要用 rally 的 _all.primaries 口径（被系统索引碎片污染）——
        # FINDING-ez-forcemerge-segment-count-20261113
        "segment_stats": segment_stats(read(args.raw, "index-segments.txt"),
                                        read(args.raw, "indices-segments.txt"),
                                        read(args.raw, "indices-list.txt")),
        # 业务索引体积（主分片口径）：跨引擎比"索引多大"用它；cluster_extras 的
        # store_size_bytes 是节点求和，分母里带着各自的系统索引
        "index_size": index_size_stats(read(args.raw, "index-stats.txt")),
        "env": {
            "env_id": args.env_id,
            "host": {"hostname": host.get("hostname"), "cpu_model": host.get("cpu_model"),
                     "logical_cores": num(host.get("nproc")), "mem_gb": num(host.get("mem_gb")),
                     "kernel": host.get("kernel"), "role": "rally 发压机/控制机"},
            "vm_nodes": list(vm_fp.values()),
        },
        "source": ["race.json(rally FileRaceStore)",
                   "_nodes/_all/jvm,os,process,settings", "_nodes/_all/stats/jvm,os,process,indices",
                   "<index>/_stats/store,docs",
                   "_cat/indices?h=index,status", "_all/_stats/segments",
                   "pkg java -version", "procfs/lscpu/virsh", "track spec", "PACKAGES.txt"],
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print(f"sidecar → {os.path.basename(args.out)}（测量节点 {len(measured)} 台，指纹 {len(vm_fp)} 台）")


def corpus_spec_hash(tm):
    """语料规格指纹（name + docs + source-path 的稳定摘要）。

    不做内容级哈希（语料是 GB 级，每场重算会把压测机拖垮），而是把"这份语料是哪个
    spec 的第几版"钉住 —— 同名语料在不同场次是不是同一份，靠它判断。
    """
    key = "|".join(str(x) for x in (tm.get("corpus"), tm.get("corpus_docs"), tm.get("corpus_source")))
    if not any((tm.get("corpus"), tm.get("corpus_docs"), tm.get("corpus_source"))):
        return None
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def index_settings(text):
    """GET /<index>/_settings?flat_settings=true 原文 → {索引名: 扁平 settings}；解析不了返回 None"""
    if not text:
        return None
    try:
        d = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(d, dict) or not d:
        return None
    return {k: v.get("settings", v) for k, v in d.items() if isinstance(v, dict)}


def engine_name(pkg):
    """包名 → 引擎名（es819 车不能再记成 easysearch）"""
    b = os.path.basename(pkg or "")
    for name in ("elasticsearch", "easysearch", "opensearch"):
        if b.startswith(name + "-"):
            return name
    return None


def version_from_pkg(pkg):
    if not pkg:
        return None
    m = re.search(r"^(?:easysearch|elasticsearch|opensearch)-([0-9][^-]*(?:-[0-9]+)?)-", os.path.basename(pkg))
    return m.group(1) if m else None


if __name__ == "__main__":
    sys.exit(main())
