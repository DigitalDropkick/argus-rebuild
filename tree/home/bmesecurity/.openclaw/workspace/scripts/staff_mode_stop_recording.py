#!/usr/bin/env python3
import json
import urllib.request

base = "http://localhost:8090"
objs = json.loads(urllib.request.urlopen(base + "/command.cgi?cmd=getObjects", timeout=8).read().decode())
for o in objs.get("objectList", []):
    if o.get("typeID") != 2:
        continue
    oid = o.get("id")
    try:
        urllib.request.urlopen(
            base + f"/command.cgi?cmd=record&oid={oid}&ot=2&on=false",
            timeout=5,
        ).read()
        print(f"record OFF oid={oid}")
    except Exception as e:
        print(f"record OFF fail oid={oid}: {e}")
