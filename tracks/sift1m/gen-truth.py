#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 ann-benchmarks 的 sift-128-euclidean.hdf5 生成 recall 两件套（赛道自带产物）。

  queries-recall.jsonl   每行 {"vector": [128 float]}   ← hdf5 的 test 集
  truth.jsonl            每行 [该 query 的精确 top-100]  ← hdf5 的 neighbors 集

行号即对齐键：第 i 行 query 对应第 i 行真值；真值里的下标就是文档 `_id`
（语料由 hdf5 train 按序导出，`_id` = 0..999999），所以探针不需要现算精确邻居
——这条赛道自带**权威真值**，比 ExactKnn 自算既快又不会引入近似误差。

两个文件都不进 git（.gitignore 的 tracks/**/truth.jsonl 与 tracks/**/queries*.jsonl），
换数据集时重跑本脚本即可；跑法（压测机上）：

  python3 tracks/sift1m/gen-truth.py \
      --hdf5 /testing/hnsw-bench/datasets/sift-128-euclidean.hdf5 \
      --out-dir tracks/sift1m
"""
import argparse
import json
import os
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hdf5", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--limit", type=int, default=0, help="只取前 N 条查询（0 = 全量 10000）")
    a = ap.parse_args()

    try:
        import h5py
    except ImportError:
        print("需要 h5py：pip install h5py（真值来自 hdf5，没它生成不出来）", file=sys.stderr)
        return 2
    if not os.path.isfile(a.hdf5):
        print("hdf5 不存在: %s" % a.hdf5, file=sys.stderr)
        return 2

    with h5py.File(a.hdf5, "r") as f:
        for key in ("test", "neighbors"):
            if key not in f:
                print("hdf5 缺数据集 %s: %s" % (key, a.hdf5), file=sys.stderr)
                return 2
        test, neighbors = f["test"][:], f["neighbors"][:]
    n = len(test) if not a.limit else min(a.limit, len(test))
    if len(neighbors) < n:
        print("neighbors 行数 %d < 查询数 %d" % (len(neighbors), n), file=sys.stderr)
        return 2

    qp = os.path.join(a.out_dir, "queries-recall.jsonl")
    tp = os.path.join(a.out_dir, "truth.jsonl")
    for path in (qp, tp):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as out:
            if path == qp:
                for i in range(n):
                    out.write(json.dumps({"vector": [float(x) for x in test[i]]}) + "\n")
            else:
                for i in range(n):
                    out.write(json.dumps([int(x) for x in neighbors[i]]) + "\n")
        os.replace(tmp, path)
    dims = len(test[0])
    print(json.dumps({"queries": n, "dims": dims, "truth_topk": len(neighbors[0]),
                      "queries_file": qp, "truth_file": tp, "source": a.hdf5},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
