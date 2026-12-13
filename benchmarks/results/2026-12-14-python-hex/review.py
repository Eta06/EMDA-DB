"""Compare the two local reports and reject cross-platform frame drift."""
import json
from pathlib import Path
from statistics import median

mac, linux = [json.loads(Path(f'{name}.json').read_text()) for name in ('mac', 'linux')]
if mac['sdk'] != linux['sdk'] or len(mac['results']) != 16:
    raise ValueError('unexpected SDK or sample set')
for left, right in zip(mac['results'], linux['results'], strict=True):
    for key in ('width', 'size', 'kind', 'frame_sha256'):
        if left[key] != right[key]:
            raise ValueError(key)
    print(left['kind'], left['width'], left['size'], end=' ')
    for row in (left, right):
        a, b = (row['us'][arm] for arm in 'AB')
        if len(a) != 10 or len(b) != 10 or min(a + b) <= 0:
            raise ValueError('invalid timing samples')
        print(f'{median(a):.2f} -> {median(b):.2f} ({100*(median(b)/median(a)-1):+.1f}%)', end=' ')
    print()
