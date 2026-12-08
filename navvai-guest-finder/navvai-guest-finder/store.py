"""JSON file storage. Storage is a convenience, never a startup dependency."""
import json
import os
import threading
import time
import uuid

BASE = os.path.dirname(os.path.abspath(__file__))
_lock = threading.RLock()


def pick_data_dir():
    """Try DATA_DIR, then /var/data, then a folder beside the app, then /tmp. Never raise."""
    requested = os.environ.get("DATA_DIR", "/var/data")
    for cand in [requested, "/var/data", os.path.join(BASE, "data"), "/tmp/guest-finder"]:
        try:
            os.makedirs(cand, exist_ok=True)
            probe = os.path.join(cand, ".probe")
            with open(probe, "w") as f:
                f.write("ok")
            os.remove(probe)
            if cand != requested:
                print(f"STORAGE fallback: {requested} not writable, using {cand}", flush=True)
            return cand, requested
        except Exception as e:  # noqa: BLE001
            print(f"STORAGE skip {cand}: {e}", flush=True)
    print("STORAGE none: running in memory only", flush=True)
    return None, requested


DATA_DIR, REQUESTED_DIR = pick_data_dir()
DATA_FILE = os.path.join(DATA_DIR, "guest_finder.json") if DATA_DIR else None
_mem = None


def storage_state():
    if not DATA_DIR:
        return "none"
    if os.path.abspath(DATA_DIR) != os.path.abspath(REQUESTED_DIR):
        return "ephemeral"
    return "disk"


def _empty():
    return {"clients": {}, "leads": {}, "contacted": {}, "runs": {}}


def load():
    global _mem
    with _lock:
        if _mem is not None:
            return _mem
        data = None
        if DATA_FILE and os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE) as f:
                    data = json.load(f)
            except Exception as e:  # noqa: BLE001
                print(f"STORAGE read failed: {e}", flush=True)
        _mem = data or _empty()
        for k in _empty():
            _mem.setdefault(k, {})
        return _mem


def save():
    with _lock:
        data = load()
        if not DATA_FILE:
            return
        tmp = DATA_FILE + ".tmp"
        # two jobs can run at once (a search and an email job), so the data can change while it is being written:
        # take a snapshot first, and try again if it changed mid copy
        for attempt in range(5):
            try:
                text = json.dumps(data)
                break
            except RuntimeError:
                time.sleep(0.05)
        else:
            return
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, DATA_FILE)


def new_id():
    return uuid.uuid4().hex[:10]


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def norm(s):
    s = (s or "").lower().strip()
    out = []
    for ch in s:
        out.append(ch if ch.isalnum() else " ")
    return " ".join("".join(out).split())


def norm_company(s):
    n = norm(s)
    for suffix in [" inc", " llc", " ltd", " limited", " corp", " corporation", " co", " plc", " gmbh", " group"]:
        if n.endswith(suffix):
            n = n[: -len(suffix)].strip()
    return n


def norm_domain(s):
    s = (s or "").lower().strip()
    for p in ["https://", "http://"]:
        if s.startswith(p):
            s = s[len(p):]
    if s.startswith("www."):
        s = s[4:]
    return s.split("/")[0].split("?")[0]
