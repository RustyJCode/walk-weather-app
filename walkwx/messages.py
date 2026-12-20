"""Building the SMS texts, and keeping them short.

An SMS holds 160 characters of the GSM-7 alphabet. One character outside it
(a degree sign, curly quote or emoji) switches the whole message to UCS-2,
which holds only 70, so text is converted to plain GSM-7 first. Longer
messages are split into parts of 153 characters, each charged as one SMS.
"""
import math

GSM_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM_EXTENDED = set("^{}\\[~]|€")  # these take two characters each
REPLACEMENTS = {
    "‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
    "…": "...", "°": "", " ": " ", "\t": " ",
}
SINGLE_SMS = 160
PART_SIZE = 153


def to_gsm(text):
    out = []
    for ch in text:
        ch = REPLACEMENTS.get(ch, ch)
        out.append("".join(c if c in GSM_BASIC or c in GSM_EXTENDED else "?" for c in ch))
    return "".join(out)


def length(text):
    return sum(2 if c in GSM_EXTENDED else 1 for c in text)


def parts(text):
    n = length(text)
    return 1 if n <= SINGLE_SMS else math.ceil(n / PART_SIZE)


def shorten(text, limit):
    """Cut text to at most `limit` characters at a word boundary, adding '...'."""
    if length(text) <= limit:
        return text
    budget = max(0, limit - 3)        # room for "..."
    used, end = 0, 0
    for ch in text:                   # count GSM units: some characters take two
        used += 2 if ch in GSM_EXTENDED else 1
        if used > budget:
            break
        end += 1
    cut = text[:end]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,.;:") + "..."


def day_label(d):
    return f"{d:%a} {d.day} {d:%b}"            # "Sat 10 Jan"


def time_label(dt, tz):
    local = dt.astimezone(tz)
    hour = local.hour % 12 or 12
    return f"{local:%a} {hour}:{local:%M}{'am' if local.hour < 12 else 'pm'}"  # "Fri 4:16pm"


def short_warning_name(headline):
    """'Severe Heatwave Warning for the Illawarra ...' -> 'Severe Heatwave Warning'"""
    name = headline.split(" for ", 1)[0].strip().rstrip(".")
    return name or "Warning"


def forecast_sms(walk, place, issued, tz, warning_names):
    """One SMS (at most 160 characters) with the forecast for the walk's day."""
    head = f"{day_label(walk.day)} {place.name} (BoM {time_label(issued, tz)}): "
    period = place.periods.get(walk.day)
    if period is None:
        body = "No BoM forecast for this day yet."
        details = []
    else:
        body = period.precis or "No summary."
        details = []
        if period.min_t and period.max_t:
            details.append(f"{period.min_t}-{period.max_t}C.")
        elif period.max_t:
            details.append(f"Max {period.max_t}C.")
        elif period.min_t:
            details.append(f"Min {period.min_t}C.")
        if period.rain_chance:
            rain = f"Rain {period.rain_chance}"
            if period.rain_amount:
                rain += f", {period.rain_amount}"
            details.append(rain + ".")

    names = list(dict.fromkeys(warning_names))
    if not names:
        warn_options = ["Warnings: none."]
    else:
        warn_options = ["WARNING: " + "; ".join(names) + ".",
                        f"{len(names)} BoM warning{'s' if len(names) > 1 else ''} in force!"]

    # Prefer: everything; then drop the rain amount; then shorten the summary.
    for warn in warn_options:
        tail = " ".join(details + [warn])
        text = to_gsm(f"{head}{body} {tail}")
        if length(text) <= SINGLE_SMS:
            return text
    if period is not None and period.rain_amount:
        details = [d.split(",")[0] + "." if d.startswith("Rain") else d for d in details]
    tail = to_gsm(" ".join(details + [warn_options[-1]]))
    room = SINGLE_SMS - length(to_gsm(head)) - length(tail) - 1
    return to_gsm(head) + shorten(to_gsm(body), max(room, 10)) + " " + tail


def warning_sms(change, hazard, issued, tz, walks, max_parts=3):
    """A warning message for the group. `change` is NEW, UPDATED or CANCELLED."""
    affected = ", ".join(f"{day_label(w.day)} {w.place}" for w in walks)
    prefix = {"CANCELLED": "BoM warning cancelled", "UPDATED": "BoM warning UPDATED"}.get(
        change, "BoM WARNING")
    text = to_gsm(f"{prefix} ({time_label(issued, tz)}): {hazard.headline} "
                  f"Affects: {affected}.")
    return shorten(text, PART_SIZE * max_parts)


def failure_sms(job, reason):
    return shorten(to_gsm(f"walkwx {job} problem: {reason}"), SINGLE_SMS)
