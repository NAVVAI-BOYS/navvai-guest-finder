"""Alerts when a paid service runs out of credits or rejects its key. Shown on the site; emailed when Resend is set up."""
import json
import os
import re
import threading
import urllib.error
import urllib.request

import store

SERVICES = {
    "Prospeo": "https://app.prospeo.io/billing",
    "Anymailfinder": "https://anymailfinder.com/account/billing",
    "Apify": "https://console.apify.com/billing",
    "Anthropic": "https://console.anthropic.com/settings/billing",
    "Instantly": "https://app.instantly.ai/app/settings/billing",
}

_LIMIT = re.compile(r"HTTP Error (401|402|403)|credit|quota|insufficient|payment required|usage limit|limit exceeded|"
                    r"monthly limit|invalid.{0,10}key|unauthori[sz]ed", re.I)


def is_limit_error(err):
    """True when an error means the account is out of credits, over its limit, or the key is wrong."""
    return bool(_LIMIT.search(str(err)))


def raise_alert(service, problem):
    """Adds an alert unless the same service already has one open. Emails it when Resend is configured."""
    data = store.load()
    alerts = data.setdefault("alerts", [])
    if any(a["service"] == service and not a.get("cleared") for a in alerts):
        return
    msg = f"{service}: {problem}"
    alerts.insert(0, {"id": store.new_id(), "service": service, "message": msg, "date": store.now(),
                      "link": SERVICES.get(service, ""), "cleared": False})
    del alerts[50:]
    store.save()
    print(f"ALERT {msg}", flush=True)
    threading.Thread(target=_email, args=(service, msg), daemon=True).start()


def clear_low(service):
    """Close an open running low alert once the account has been topped up."""
    data = store.load()
    changed = False
    for a in data.get("alerts", []):
        if a["service"] == service and not a.get("cleared") and "running low" in a["message"]:
            a["cleared"] = True
            changed = True
    if changed:
        store.save()


def check(service, err):
    """Call with any error from a paid service. Raises an alert when it looks like a limit or key problem."""
    if is_limit_error(err):
        text = str(err)
        if re.search(r"401|invalid.{0,10}key|unauthori[sz]ed", text, re.I):
            problem = "the API key was rejected. Check it in Render."
        else:
            problem = "out of credits or over the plan limit. Top up to keep this working."
        raise_alert(service, problem)
        return True
    return False


def _email(service, msg):
    key, to = os.environ.get("RESEND_API_KEY"), os.environ.get("ALERT_EMAIL")
    if not (key and to) or os.environ.get("FIXTURE_DIR"):
        return
    body = {"from": os.environ.get("ALERT_FROM", "Guest Finder <onboarding@resend.dev>"),
            "to": [x.strip() for x in to.split(",") if x.strip()],
            "subject": f"Guest Finder: {service} needs attention",
            "text": f"{msg}\n\nTop up or check it here: {SERVICES.get(service, '')}\n\nSent by the Navvai Guest Finder."}
    req = urllib.request.Request("https://api.resend.com/emails", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "User-Agent": "NavvaiGuestFinder/1.0 (+https://navvai.com)"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:  # noqa: BLE001
        print(f"ALERT email failed: {e}", flush=True)


def send_test(subject, html, text):
    """Send one written invite to the alert address, so the host sees it in a real inbox first.
    Returns the address it went to. Raises RuntimeError with a plain reason if it cannot send."""
    key, to = os.environ.get("RESEND_API_KEY"), os.environ.get("ALERT_EMAIL")
    if not (key and to):
        raise RuntimeError("Add RESEND_API_KEY and ALERT_EMAIL in Render to send test emails to yourself")
    dest = [x.strip() for x in to.split(",") if x.strip()]
    if os.environ.get("FIXTURE_DIR"):
        return ", ".join(dest)
    body = {"from": os.environ.get("ALERT_FROM", "Guest Finder <onboarding@resend.dev>"), "to": dest,
            "subject": "[Test] " + subject, "html": html, "text": text}
    req = urllib.request.Request("https://api.resend.com/emails", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "User-Agent": "NavvaiGuestFinder/1.0 (+https://navvai.com)"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Resend refused the test email: {e.read().decode('utf-8', 'replace')[:200]}") from e
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Could not send the test email: {e}") from e
    return ", ".join(dest)


def send_mail(subject, html, text):
    """Send an email to the alert address through Resend. Returns the address, or raises RuntimeError with the reason."""
    key, to = os.environ.get("RESEND_API_KEY"), os.environ.get("ALERT_EMAIL")
    if not (key and to):
        raise RuntimeError("Add RESEND_API_KEY and ALERT_EMAIL in Render")
    dest = [x.strip() for x in to.split(",") if x.strip()]
    if os.environ.get("FIXTURE_DIR"):
        return ", ".join(dest)
    body = {"from": os.environ.get("ALERT_FROM", "Guest Finder <onboarding@resend.dev>"), "to": dest,
            "subject": subject, "html": html, "text": text}
    req = urllib.request.Request("https://api.resend.com/emails", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "User-Agent": "NavvaiGuestFinder/1.0 (+https://navvai.com)"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Resend refused the email: {e.read().decode('utf-8', 'replace')[:200]}") from e
    return ", ".join(dest)
