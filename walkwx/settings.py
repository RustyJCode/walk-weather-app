"""The settings the setup window shows, and writing them back to config.toml.

Kept apart from the window itself (gui.py) so it can be tested anywhere.

The form has an organiser (who gets problem alerts, and the forecasts too if
they tick the box) and the other people in the group; config.toml has `admin`
and `group`. Saving writes a new config.toml, checks it with config.load(), and
only then puts it in place, so a mistake never replaces good settings.
"""
import os
import tomllib
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path

from . import config as configlib
from . import files

TIMEZONES = [
    ("NSW and ACT (Sydney, Canberra)", "Australia/Sydney"),
    ("Victoria (Melbourne)", "Australia/Melbourne"),
    ("Queensland (Brisbane)", "Australia/Brisbane"),
    ("South Australia (Adelaide)", "Australia/Adelaide"),
    ("Northern Territory (Darwin)", "Australia/Darwin"),
    ("Tasmania (Hobart)", "Australia/Hobart"),
    ("Western Australia (Perth)", "Australia/Perth"),
]


@dataclass
class Form:
    username: str = ""
    api_key: str = ""
    organiser_name: str = ""
    organiser_number: str = ""
    organiser_gets_texts: bool = True
    others: list = field(default_factory=list)    # [(name, number), ...]
    schedule: str = ""
    timezone: str = "Australia/Sydney"
    keep: dict = field(default_factory=dict)      # settings the window doesn't show (times, state_dir)


def _same_number(a, b):
    try:
        return configlib.normalise_number(a) == configlib.normalise_number(b)
    except configlib.ConfigError:
        return str(a).strip() == str(b).strip()


def load_form(path):
    """The form for an existing config.toml (as much as can be read), or an
    empty one. Never fails: a half-finished file still fills in what it can."""
    form = Form()
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return form
    cs = raw.get("clicksend") or {}
    people = raw.get("people") or {}
    admin = people.get("admin") if isinstance(people.get("admin"), dict) else {}
    group = [p for p in people.get("group") or [] if isinstance(p, dict)]
    form.username = str(cs.get("username", ""))
    form.api_key = str(cs.get("api_key", ""))
    form.organiser_name = str(admin.get("name", ""))
    form.organiser_number = str(admin.get("number", ""))
    form.organiser_gets_texts = (not admin or not group
                                 or any(_same_number(p.get("number", ""), form.organiser_number)
                                        for p in group))
    form.others = [(str(p.get("name", "")), str(p.get("number", ""))) for p in group
                   if not (admin and _same_number(p.get("number", ""), form.organiser_number))]
    form.schedule = str(raw.get("schedule", ""))
    form.timezone = str(raw.get("timezone", form.timezone))
    form.keep = {k: raw[k] for k in ("times", "state_dir") if k in raw}
    return form


def problems(form):
    """Things to fix before saving, in plain words (empty list: fine)."""
    found = []
    if not form.organiser_name.strip():
        found.append("Type your name (you get a text if something goes wrong).")
    if not form.organiser_number.strip():
        found.append("Type your mobile number.")
    else:
        try:
            configlib.normalise_number(form.organiser_number)
        except configlib.ConfigError:
            found.append(f"Your mobile number {form.organiser_number!r} doesn't look right. "
                         "Use 04xx xxx xxx or +614xx xxx xxx.")
    for name, number in form.others:
        if not name.strip():
            found.append(f"Someone with the number {number!r} has no name.")
        try:
            configlib.normalise_number(number)
        except configlib.ConfigError:
            found.append(f"{name or 'Someone'}'s mobile number {number!r} doesn't look right.")
    if form.timezone not in {tz for _, tz in TIMEZONES}:
        found.append("Pick your home time zone.")
    group = ([(form.organiser_name, form.organiser_number)] if form.organiser_gets_texts else [])
    group += list(form.others)
    names = [n.strip().casefold() for n, _ in group if n.strip()]
    for name in sorted({n for n in names if names.count(n) > 1}):
        found.append(f"Two people are called {name.title()!r}: make the names different "
                     "(for example Sam B and Sam K).")
    numbers = []
    for _, number in group:
        try:
            numbers.append(configlib.normalise_number(number))
        except configlib.ConfigError:
            pass
    if len(set(numbers)) != len(numbers):
        found.append("The same mobile number is in the list twice.")
    return found


def _q(text):
    """A TOML basic string."""
    out = ['"']
    for ch in str(text):
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, time):
        return _q(v.strftime("%H:%M"))
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    return _q(v)


def _person(name, number):
    try:
        number = configlib.normalise_number(number)      # saved as +614..., however typed
    except configlib.ConfigError:
        number = number.strip()                         # problems() reports it
    return f"{{ name = {_q(name.strip())}, number = {_q(number)} }}"


def to_toml(form):
    group = []
    if form.organiser_gets_texts:
        group.append((form.organiser_name, form.organiser_number))
    group += list(form.others)
    lines = [
        "# walkwx settings, written by the walkwx setup window.",
        "# This file holds your ClickSend key and people's phone numbers: keep it private.",
        "",
        f"timezone = {_q(form.timezone)}",
        f"schedule = {_q(form.schedule.strip())}",
    ]
    if "state_dir" in form.keep:
        lines.append(f"state_dir = {_q(form.keep['state_dir'])}")
    lines += [
        "",
        "[clicksend]",
        f"username = {_q(form.username.strip())}",
        f"api_key = {_q(form.api_key.strip())}",
        "",
        "[people]",
        f"admin = {_person(form.organiser_name, form.organiser_number)}",
        "group = [",
        *[f"  {_person(n, m)}," for n, m in group],
        "]",
    ]
    times = form.keep.get("times")
    if isinstance(times, dict) and times:
        lines += ["", "[times]"] + [f"{k} = {_value(v)}" for k, v in times.items()]
    return "\n".join(lines) + "\n"


def save_form(path, form):
    """Write config.toml if the form is fine. Returns [] or a list of problems."""
    found = problems(form)
    if found:
        return found
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    trial = path.with_name(path.name + ".check")
    files.write_text_safely(trial, to_toml(form), private=True)
    try:
        configlib.load(trial)
    except configlib.ConfigError as e:
        discard_trial(path)
        return [str(e).replace(str(trial), "the settings")]
    files.replace(trial, path)
    return []


def discard_trial(path):
    """Remove a leftover trial copy (written by save_form, never the real file)."""
    trial = Path(path).with_name(Path(path).name + ".check")
    if trial.exists():
        os.unlink(trial)
