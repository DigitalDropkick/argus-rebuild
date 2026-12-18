#!/usr/bin/env python3
"""Detect BMESS staff keyword mode from free text. Prints mode id or empty."""
from __future__ import annotations
import re, sys

TEXT = " ".join(sys.argv[1:]).strip().lower()
if not TEXT:
    raise SystemExit(0)

t = re.sub(r"[’']", "'", TEXT)
t = re.sub(r"[^a-z0-9'\s]", " ", t)
t = re.sub(r"\s+", " ", t).strip()

rules = [
    ('sale_over', [r"\bsale'?s over\b", r"\bsale is over\b", r"\bsale over\b", r"\bsale ended\b", r"\bsale done\b", r"\bend(?:ed)? the sale\b"]),
    ('taken_down', [r"\btaken down\b", r"\btake down\b", r"\btakedown\b", r"\btearing down\b", r"\btear down\b", r"\bteardown\b", r"\bpacked up\b", r"\bpacking up\b"]),
    ('setup', [r"\bset[\s-]?up\b", r"\bsetting up\b", r"\bsetting up cameras\b"]),
    ('away', [r"\bwe'?re away\b", r"\bheaded out\b", r"\bleaving the house\b", r"\bbuilding empty\b", r"\bgoing away\b", r"\baway mode\b", r"\baway\b"]),
    ('home', [r"\bwe'?re home\b", r"\bi'?m home\b", r"\bback home\b", r"\bcoming home\b", r"\bhome mode\b", r"\bhome\b"]),
    ('sale', [r"\bsale on\b", r"\bsale started\b", r"\bsale day\b", r"\bstart(?:ing)? sale\b", r"\bsale mode\b", r"\bsale\b"]),
]

for mode, pats in rules:
    for p in pats:
        if re.search(p, t):
            print(mode)
            raise SystemExit(0)
raise SystemExit(0)
