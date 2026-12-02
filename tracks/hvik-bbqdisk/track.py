import json
import os


class KnnParamSource:
    """kNN 查询参数源：queries.json（JSONL，每行一个 1024 维向量数组）轮询。
    与 hv1024x/track.py 同口径（body.size=k，不依赖 Rally 外层 size）。"""

    def __init__(self, track, params, **kwargs):
        if len(track.indices) == 1:
            default_index = track.indices[0].name
        else:
            default_index = "_all"

        self._index_name = params.get("index", default_index)
        self._cache = params.get("cache", False)
        self._exact_scan = params.get("exact", False)
        self._params = params
        self._queries = []

        cwd = os.path.dirname(__file__)
        with open(os.path.join(cwd, "queries.json"), "r") as file:
            for line in file:
                self._queries.append(json.loads(line))
        self._iters = 0
        self.infinite = True

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        result = {"index": self._index_name, "cache": self._params.get("cache", False)}

        if self._exact_scan:
            result["body"] = {
                "query": {
                    "script_score": {
                        "query": {"match_all": {}},
                        "script": {
                            "source": "cosineSimilarity(params.query, 'emb') + 1.0",
                            "params": {"query": self._queries[self._iters]},
                        },
                    }
                },
                "_source": False,
            }
        else:
            result["body"] = {
                "knn": {
                    "field": "emb",
                    "query_vector": self._queries[self._iters],
                    "k": self._params.get("k", 10),
                    "num_candidates": self._params.get("num-candidates", 100),
                },
                "_source": False,
            }
        # Rally search runner 只发送 body，不读取外层 size。
        result["body"]["size"] = self._params.get("k", 10)
        self._iters += 1
        if self._iters >= len(self._queries):
            self._iters = 0
        return result


class IkParamSource:
    """IK 文本查询参数源：queries-ik.json（JSONL，每行一个 JSON 字符串）轮询。
    检索口径与 mapping 一致：content 字段 / ik_smart（search_analyzer）。"""

    def __init__(self, track, params, **kwargs):
        if len(track.indices) == 1:
            default_index = track.indices[0].name
        else:
            default_index = "_all"
        self._index_name = params.get("index", default_index)
        self._params = params
        self._queries = []

        cwd = os.path.dirname(__file__)
        with open(os.path.join(cwd, "queries-ik.json"), "r") as file:
            for line in file:
                self._queries.append(json.loads(line))
        self._iters = 0
        self.infinite = True

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        q = self._queries[self._iters]
        size = self._params.get("size", 10)
        result = {
            "index": self._index_name,
            "body": {
                "query": {"match": {"content": {"query": q}}},
                "size": size,
                "_source": False,
            },
        }
        self._iters += 1
        if self._iters >= len(self._queries):
            self._iters = 0
        return result


class KnnFilterParamSource:
    """过滤 kNN 探针：kNN + cat term 过滤（3.0 是否支持 knn 内嵌 filter 由 P0 冒烟定去留）。
    查询向量取自 queries.json，过滤词按迭代轮询 cat 值表。"""

    CATS = ["logistics", "ecommerce", "finance", "media", "education", "medical",
            "iot", "security", "travel", "social", "gaming", "ai", "cloud",
            "automotive", "retail", "energy", "legal", "gov", "telecom", "misc"]

    def __init__(self, track, params, **kwargs):
        if len(track.indices) == 1:
            default_index = track.indices[0].name
        else:
            default_index = "_all"
        self._index_name = params.get("index", default_index)
        self._params = params
        self._queries = []

        cwd = os.path.dirname(__file__)
        with open(os.path.join(cwd, "queries.json"), "r") as file:
            for line in file:
                self._queries.append(json.loads(line))
        self._iters = 0
        self.infinite = True

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        k = self._params.get("k", 10)
        result = {
            "index": self._index_name,
            "body": {
                "knn": {
                    "field": "emb",
                    "query_vector": self._queries[self._iters],
                    "k": k,
                    "num_candidates": self._params.get("num-candidates", 100),
                    "filter": {"term": {"cat": self.CATS[self._iters % len(self.CATS)]}},
                },
                "_source": False,
            },
        }
        result["body"]["size"] = k
        self._iters += 1
        if self._iters >= len(self._queries):
            self._iters = 0
        return result


def register(registry):
    registry.register_param_source("knn-param-source", KnnParamSource)
    registry.register_param_source("ik-param-source", IkParamSource)
    registry.register_param_source("knn-filter-param-source", KnnFilterParamSource)
