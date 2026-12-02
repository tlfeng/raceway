import json
import os


class KnnParamSource:
    def __init__(self, track, params, **kwargs):
        self._index_name = params.get("index", track.indices[0].name)
        self._params = params
        self._field = params.get("vector-field", "vector")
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
        return {
            "index": self._index_name,
            "cache": False,
            "body": {
                "knn": {
                    "field": self._field,
                    "query_vector": q,
                    "k": self._params.get("k", 10),
                    "num_candidates": self._params.get("num-candidates", 100),
                },
                "_source": False,
                "size": self._params.get("k", 10),
            },
        }


def register(registry):
    registry.register_param_source("knn-param-source", KnnParamSource)
