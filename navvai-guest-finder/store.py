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


SAVE_STATE = {"last_ok": "", "fails": 0, "dirty": False, "last_error": "", "alerted": False}


def _snap(o):
    """A copy of the data made one container at a time. dict(o) and list(o) copy in one step, so a search or
    scoring job adding a field at the same moment can never break the save (json.dumps on the live data could:
    from 22 Dec 2026 every save failed that way and nothing reached the disk)."""
    if isinstance(o, dict):
        return {k: _snap(v) for k, v in dict(o).items()}
    if isinstance(o, list):
        return [_snap(v) for v in list(o)]
    return o


def _write():
    data = load()
    if not DATA_FILE:
        return True
    err = None
    for attempt in range(20):
        try:
            text = json.dumps(_snap(data))
            break
        except RuntimeError as e:
            err = e
            time.sleep(0.05 * (attempt + 1))
    else:
        return _failed(f"could not copy the data: {err}")
    try:
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, DATA_FILE)
    except Exception as e:  # noqa: BLE001
        return _failed(f"could not write {DATA_FILE}: {e}")
    SAVE_STATE.update(last_ok=now(), fails=0, dirty=False, last_error="")
    if SAVE_STATE["alerted"]:
        SAVE_STATE["alerted"] = False
        for a in data.get("alerts", []):
            if a.get("service") == "Storage" and not a.get("cleared"):
                a["cleared"] = True
    return True


def _failed(msg):
    SAVE_STATE.update(fails=SAVE_STATE["fails"] + 1, dirty=True, last_error=msg)
    print(f"STORAGE save failed ({SAVE_STATE['fails']} in a row): {msg}", flush=True)
    if SAVE_STATE["fails"] >= 3 and not SAVE_STATE["alerted"]:
        SAVE_STATE["alerted"] = True
        try:
            import alerts
            alerts.raise_alert("Storage", "Leads are not being saved to disk, so they will be lost on the next deploy. "
                                          f"Last good save: {SAVE_STATE['last_ok'] or 'not since this start'}. {msg[:160]}")
        except Exception:  # noqa: BLE001
            pass
    return False


def save():
    with _lock:
        SAVE_STATE["dirty"] = True
        return _write()


def _autosave():
    """Safety net: anything a failed save missed is written within half a minute."""
    while True:
        time.sleep(30)
        if SAVE_STATE["dirty"]:
            with _lock:
                if SAVE_STATE["dirty"]:
                    _write()


threading.Thread(target=_autosave, daemon=True).start()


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
