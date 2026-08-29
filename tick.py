"""Loop cadence decision (stateful, on-disk so it survives context resets).

The data endpoints are durably throttled on the current IP; rests <=1h proven
insufficient. So: only make a REAL crawl attempt every REST_H hours — UNLESS the egress
IP changed (user enabled Mullvad / a proxy), in which case attempt immediately on the
clean IP. Prints exactly one directive line: 'ATTEMPT <reason>' or 'REST <minutes_left>'.
"""
import json, os, subprocess, time

P = "/mnt/projects/dev/cubancigarwebsite/logs/cadence.json"
REST_H = 3.0

def egress_ip():
    try:
        return subprocess.run(["curl", "-s", "--max-time", "10", "https://api.ipify.org"],
                              capture_output=True, text=True, timeout=12).stdout.strip()
    except Exception:
        return ""

st = json.load(open(P)) if os.path.exists(P) else {"streak": 0, "last_attempt": 0, "last_ip": ""}
ip = egress_ip()
now = int(time.time())
elapsed_h = (now - st.get("last_attempt", 0)) / 3600.0
ip_changed = bool(ip) and bool(st.get("last_ip")) and ip != st["last_ip"]

if ip_changed:
    print(f"ATTEMPT egress-ip-changed {st['last_ip']}->{ip} (clean IP — go now)")
elif elapsed_h >= REST_H:
    print(f"ATTEMPT rested {elapsed_h:.1f}h >= {REST_H}h")
else:
    mins_left = int((REST_H - elapsed_h) * 60)
    print(f"REST {mins_left} (rested {elapsed_h:.1f}h of {REST_H}h; ip={ip})")
