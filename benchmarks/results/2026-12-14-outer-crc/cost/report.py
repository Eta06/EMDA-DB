from statistics import median
from pathlib import Path
for name in ("linux.log","mac.log"):
    samples = {}
    for line in Path(name).read_text().splitlines():
        length, i, reuse, ns = line.split()
        samples[int(length),int(i),reuse] = int(ns)/1e6
    for length in [4096,8192,16384,65536]:
        pairs = [(samples[length,i,"false"],samples[length,i,"true"]) for i in range(2,14)]
        print(name,length,*(round(median(x),2) for x in zip(*pairs)),round(median(100*(b/a-1) for a,b in pairs),2),sum(b<a for a,b in pairs))
