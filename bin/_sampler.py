import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mihomo_api as M

out = open(sys.argv[1], "a", encoding="utf-8")
end = time.time() + float(sys.argv[2] if len(sys.argv) > 2 else 40)
seen = set()
while time.time() < end:
    try:
        st, raw = M.call("GET", "/connections")
        d = json.loads(raw)
        for c in d.get("connections") or []:
            m = c.get("metadata") or {}
            host = m.get("host") or m.get("destinationIP") or ""
            proc = m.get("process") or ""
            chain = " > ".join(c.get("chains") or [])
            key = (host, proc, chain)
            if key in seen:
                continue
            seen.add(key)
            lh = host.lower()
            if any(k in lh for k in ("google", "gemini", "antigravity", "gstatic", "googleapis", "goog")):
                out.write(f"{host}\t{proc}\t{chain}\n")
                out.flush()
    except Exception:
        pass
    time.sleep(0.4)
out.close()
