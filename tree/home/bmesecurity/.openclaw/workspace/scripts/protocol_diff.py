#!/usr/bin/env python3
"""Compare two protocol manifests. Prints only differences. Zero cost."""
import json, sys
a, b = (json.load(open(p)) for p in sys.argv[1:3])
def walk(x, y, path=""):
    if isinstance(x, dict) and isinstance(y, dict):
        for k in sorted(set(x) | set(y)):
            if k == "host": continue
            walk(x.get(k, "<missing>"), y.get(k, "<missing>"), path + "/" + k)
    elif x != y:
        print("%s\n   A(%s): %s\n   B(%s): %s" % (path, a.get("host"), str(x)[:230], b.get("host"), str(y)[:230]))
walk(a, b)
