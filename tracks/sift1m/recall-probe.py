#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sift1m 的 recall 探针（兼容 run-bench 的 recall_probe 调用形状）。

与通用探针 hv-recall-self.py 的三处差异，全部由这条赛道的定义决定：

  1. 向量字段是 `vector`，不是 `emb`；
  2. `_source` 关闭、也没有 docid 字段 → 命中身份取 hit `_id`（语料按 train 顺序
     导出，`_id` = 0..999999），不是 `docvalue_fields: ["docid"]`；
  3. 真值不需要现算：`truth.jsonl` 来自 ann-benchmarks hdf5 的 neighbors（精确 top-100），
     所以没有 ExactKnn 那一步，也没有"自算真值本身近似"带来的误差。

CLI 与 raceway 传参一致：--host --user --password --index --queries --truth
--k --candidates --limit --tag。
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
    ap.add_argument("--candidates", type=int, default=100)
    ap.add_argument("--limit", type=int, default=2000)
    ap.add_argument("--tag", default="")
    a = ap.parse_args()

    auth = "Basic " + base64.b64encode(("%s:%s" % (a.user, a.password)).encode()).decode()
    ctx = ssl._create_unverified_context()
    url = "%s/%s/_search" % (a.host.rstrip("/"), a.index)

    pairs = 0
    total = 0.0
    mn = 1.0
    t0 = time.time()
    with open(a.queries, encoding="utf-8") as qf, open(a.truth, encoding="utf-8") as tf:
        for i, (ql, tl) in enumerate(zip(qf, tf)):
            if a.limit and pairs >= a.limit:
                break
            q = json.loads(ql)
            vec = q["vector"] if isinstance(q, dict) else q
            truth = [str(x) for x in json.loads(tl)[:a.k]]
            body = {"knn": {"field": "vector", "query_vector": vec, "k": a.k,
                            "num_candidates": max(a.candidates, a.k)},
                    "size": a.k, "_source": False}
            req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": auth})
            with urllib.request.urlopen(req, timeout=600, context=ctx) as r:
                hits = json.load(r)["hits"]["hits"]
            got = len({h["_id"] for h in hits} & set(truth))
            want = len(truth) or 1
            cur = got / want
            total += cur
            mn = min(mn, cur)
            pairs += 1

    if not pairs:
        print("没有可用查询（queries/truth 有一个是空的？）", file=sys.stderr)
        return 1
    print(json.dumps({
        "tag": a.tag, "index": a.index, "k": a.k, "num_candidates": a.candidates,
        "field": "vector", "queries": pairs,
        "avg_recall": round(total / pairs, 4), "min_recall": round(mn, 4),
        "seconds": round(time.time() - t0, 1),
        "truth": "ann-benchmarks hdf5 neighbors（精确 top-K，非自算）",
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
