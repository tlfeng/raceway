import json
import os


class KnnParamSource:
    """OpenSearch k-NN 查询形态（与 ES 的顶层 knn 不通用）。

    OS 是 query.knn.<field>.{vector, k, method_parameters.ef_search}，ES/Easysearch 是
    顶层 knn.{field, query_vector, k, num_candidates}。两者不能共用一份 param source：
    发错形态 OS 会当普通 query 解析，静默返回零命中而不是报错，QPS 与召回一起失真。
    所以本赛道自带 track.py 与 recall-probe.py。

    搜索宽度口径也不同：OS 用 ef_search（图遍历宽度），ES 用每分片 num_candidates。
    跨引擎对比时这两列不是同一个旋钮，只能按"同名档（100 / 1000）"并列看。
    """

    def __init__(self, track, params, **kwargs):
        self._index_name = params.get("index", track.indices[0].name)
        self._field = params.get("vector-field", "vector")
        self._k = int(params.get("k", 10))
        self._ef = int(params.get("ef-search", 100))
        over = params.get("oversample-factor")
        self._oversample = float(over) if over is not None else None
        self._queries = []
        cwd = os.path.dirname(__file__)
        with open(os.path.join(cwd, "queries.json"), "r") as f:
            for line in f:
                self._queries.append(json.loads(line))
        self._iters = 0
        self.infinite = True

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        q = self._queries[self._iters]
        self._iters = (self._iters + 1) % len(self._queries)
        knn = {"vector": q, "k": self._k, "method_parameters": {"ef_search": self._ef}}
        if self._oversample is not None:
            # on_disk / 32x 压缩后靠 rescore 拉回精度；rescore 只在显式给档时发
            knn["rescore"] = {"oversample_factor": self._oversample}
        return {
            "index": self._index_name,
            "cache": False,
            "body": {
                "query": {"knn": {self._field: knn}},
                "_source": False,
                "size": self._k,
            },
        }


def register(registry):
    registry.register_param_source("knn-param-source", KnnParamSource)
