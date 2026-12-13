"""Measure key validation and copying only. No serialization or network."""
import json
from statistics import median
from time import process_time_ns

import base
import emda_db


class Sink:
    def _checked_request(self, operation, layout, validate):
        return operation["keys"]


sink = Sink()
for prefix in ("objects/", "şirket/"):
    for count in (1, 64):
        keys = [f"{prefix}{i:04d}" for i in range(count)]
        for container in (list, tuple):
            arg = container(keys)
            times = {"A": [], "B": []}
            for arm in "ABBABAAB" * 3:
                read = (base if arm == "A" else emda_db).Session.kv_get_many
                if read(sink, arg) != keys:
                    raise RuntimeError("key mismatch")
                start = process_time_ns()
                for _ in range(10000):
                    read(sink, arg)
                times[arm].append((process_time_ns() - start) / 10000)
            print(json.dumps(dict(ascii=prefix.isascii(), keys=count, type=container.__name__,
                                  before=median(times["A"]), after=median(times["B"]))))
