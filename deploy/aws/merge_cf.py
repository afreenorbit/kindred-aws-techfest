"""Lay deploy.sh's CloudFront settings over the live distribution config (an update must send every field).
Dicts merge key by key; lists of dicts merge item by item (same order as deploy.sh writes them)."""
import json, sys

def merge(live, ours):
    if isinstance(live, dict) and isinstance(ours, dict):
        out = dict(live)
        for k, v in ours.items():
            out[k] = merge(live[k], v) if k in live else v
        return out
    if isinstance(live, list) and isinstance(ours, list) and len(live) == len(ours) and all(isinstance(x, dict) for x in live + ours):
        return [merge(a, b) for a, b in zip(live, ours)]
    return ours

current, ours, out = sys.argv[1:4]
live = json.load(open(current))["DistributionConfig"]
mine = json.load(open(ours))
mine.pop("CallerReference", None)
json.dump(merge(live, mine), open(out, "w"))
