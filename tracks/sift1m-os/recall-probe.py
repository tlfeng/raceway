#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sift1m × OpenSearch 的 recall 探针（OS 查询形态版）。

与 tracks/sift1m/recall-probe.py 的唯一差异是请求体：OS 走
query.knn.<field>.{vector,k,method_parameters.ef_search}，搜索宽度是 ef_search
而不是 ES 的 num_candidates。CLI 保持 raceway recall_probe 的形状不变，
--candidates 在本探针里就是 ef_search 的取值。

真值仍来自 hdf5 的 neighbors（精确 top-100，下标即文档 _id），与 ES 侧同一份
queries-recall.jsonl / truth.jsonl（由 run-bench 在起跑前链进本目录）。
"""
import argparse
import base64
import json
import ssl
import sys
import time
import urllib.request


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="")
    ap.add_argument("--index", required=True)
    ap.add_argument("--queries", required=True)
    ap.add_argument("--truth", required=True)
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--candidates", type=int, default=100, help="OS 侧即 ef_search")
    ap.add_argument("--limit", type=int, default=2000)
    ap.add_argument("--tag", default="")
    ap.add_argument("--field", default="vector")
    ap.add_argument("--oversample", type=float, default=0.0)
    a = ap.parse_args()

    auth = "Basic " + base64.b64encode(("%s:%s" % (a.user, a.password)).encode()).decode()
    ctx = ssl._create_unverified_context()
    url = "%s/%s/_search" % (a.host.rstrip("/"), a.index)

    pairs = 0
    total = 0.0
    mn = 1.0
    t0 = time.time()
    with open(a.queries, encoding="utf-8") as qf, open(a.truth, encoding="utf-8") as tf:
        for ql, tl in zip(qf, tf):
            if a.limit and pairs >= a.limit:
                break
            q = json.loads(ql)
            vec = q["vector"] if isinstance(q, dict) else q
            truth = set(str(x) for x in json.loads(tl)[:a.k])
            knn = {"vector": vec, "k": a.k,
                   "method_parameters": {"ef_search": max(a.candidates, a.k)}}
            if a.oversample:
                knn["rescore"] = {"oversample_factor": a.oversample}
            body = {"query": {"knn": {a.field: knn}}, "size": a.k, "_source": False}
            req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": auth})
            with urllib.request.urlopen(req, timeout=600, context=ctx) as r:
                hits = json.load(r)["hits"]["hits"]
            got = len({h["_id"] for h in hits} & truth)
            cur = got / (len(truth) or 1)
            total += cur
            mn = min(mn, cur)
            pairs += 1

    if not pairs:
        print("没有可用查询（queries/truth 有一个是空的？）", file=sys.stderr)
        return 1
    print(json.dumps({
        "tag": a.tag, "index": a.index, "k": a.k, "num_candidates": a.candidates,
        "engine_dialect": "opensearch query.knn / ef_search",
        "field": a.field, "queries": pairs,
        "avg_recall": round(total / pairs, 4), "min_recall": round(mn, 4),
        "seconds": round(time.time() - t0, 1),
        "truth": "ann-benchmarks hdf5 neighbors（精确 top-K，非自算）",
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
