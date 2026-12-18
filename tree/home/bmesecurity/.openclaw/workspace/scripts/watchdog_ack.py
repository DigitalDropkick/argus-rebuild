#!/usr/bin/env python3
"""Acknowledge current camera alerts so the watchdog does NOT escalate to the group."""
import json, os, time
p = os.path.expanduser("~/.openclaw/workspace/config/watchdog_ack.json")
json.dump({"ack_all_at": time.time(), "by": os.environ.get("ACK_BY", "Operator")}, open(p, "w"))
print("acknowledged at", time.strftime("%F %T"))
