"""Sending SMS through ClickSend's REST API (v3)."""
import base64
import json
import urllib.error
import urllib.request

CLICKSEND_URL = "https://rest.clicksend.com/v3/sms/send"
TIMEOUT = 30


class SmsError(Exception):
    """Nothing was sent."""


def mask(number):
    """+61491570006 -> +614*****006, for logs."""
    return number[:4] + "*" * max(0, len(number) - 7) + number[-3:] if len(number) > 7 else "***"


def send(text, people, username, api_key, dry_run=False):
    """Send `text` to each person ({"name", "number"}).

    Returns "name (ClickSend status)" for each person it failed for (empty
    list = all sent).
    Raises SmsError if ClickSend could not be reached or refused everything.
    """
    if not people:
        return []
    if dry_run:
        print(f"[dry run] would send to {', '.join(p['name'] for p in people)}:\n{text}")
        return []

    payload = {"messages": [{"source": "walkwx", "body": text, "to": p["number"]}
                            for p in people]}
    token = base64.b64encode(f"{username}:{api_key}".encode()).decode()
    req = urllib.request.Request(
        CLICKSEND_URL, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Basic {token}"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            result = json.load(resp)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise SmsError(f"ClickSend HTTP {e.code}: {detail}") from None
    except (OSError, ValueError) as e:
        raise SmsError(f"cannot reach ClickSend: {e}") from None

    if result.get("response_code") != "SUCCESS":
        raise SmsError(f"ClickSend refused the messages: {result.get('response_msg')}")
    replies = (result.get("data") or {}).get("messages") or []
    if len(replies) == len(people):
        # ClickSend answers in the order the messages were sent; matching by
        # position avoids depending on how it formats the numbers it returns.
        statuses = [m.get("status") for m in replies]
    else:
        by_number = {m.get("to"): m.get("status") for m in replies}
        statuses = [by_number.get(p["number"]) for p in people]
    failed = [f"{p['name']} ({s or 'no status'})" for p, s in zip(people, statuses)
              if s != "SUCCESS"]
    if len(failed) == len(people):
        raise SmsError("ClickSend accepted the request but sent no messages: "
                       + ", ".join(sorted({str(s) for s in statuses})))
    return failed
