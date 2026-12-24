"""Loading and checking config.toml (see config.example.toml)."""
import re
import tomllib
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import files

DEFAULT_PATH = files.config_dir() / "config.toml"
NUMBER_RE = re.compile(r"^\+\d{8,15}$")
NO_TZ_DATA = ("this computer has no time zone data for Python. Install it with: "
              "python -m pip install tzdata")


class ConfigError(Exception):
    pass


@dataclass
class Config:
    path: Path
    timezone: ZoneInfo
    schedule: str
    state_dir: Path
    username: str
    api_key: str
    admin: dict            # {"name", "number"}: failure alerts and test messages
    group: list            # [{"name", "number"}, ...]
    morning_at: time
    morning_fresh_after: time
    morning_deadline: time
    evening_at: time
    evening_fresh_after: time
    evening_deadline: time
    quiet_start: time
    quiet_end: time
    warnings: list         # (non-fatal) things worth telling the user


def _time(value, name):
    try:
        return time.fromisoformat(str(value))
    except ValueError:
        raise ConfigError(f"{name}: expected a time like \"06:00\", got {value!r}") from None


def normalise_number(text, where="number"):
    """'0491 570 156' or '+61 491-570-156' -> '+61491570156'; ConfigError if
    it isn't a phone number."""
    number = re.sub(r"[\s().-]", "", str(text))
    if number.startswith("04") and len(number) == 10:   # Australian mobile written locally
        number = "+61" + number[1:]
    if not NUMBER_RE.match(number):
        raise ConfigError(f"{where}: {str(text)!r} is not a mobile number like 0491 570 156 "
                          "or +61491570156")
    return number


def _person(entry, where):
    if not isinstance(entry, dict) or not entry.get("number"):
        raise ConfigError(f"{where}: needs a number, like {{ name = \"Sam\", number = \"+61491570156\" }}")
    number = normalise_number(entry["number"], where)
    return {"name": str(entry.get("name") or number), "number": number}


def load(path=None):
    path = Path(path).expanduser() if path else DEFAULT_PATH
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
        others_can_read = files.readable_by_others(path)
    except FileNotFoundError:
        raise ConfigError(f"no config file at {path} (copy config.example.toml there)") from None
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from None

    notes = []
    if others_can_read:
        notes.append(f"{path} can be read by other users; it holds your ClickSend key "
                     f"and phone numbers. Fix with: chmod 600 {path}")

    try:
        tz = ZoneInfo(raw.get("timezone", "Australia/Sydney"))
    except (ZoneInfoNotFoundError, ValueError):
        if not time_zone_data_ok():
            raise ConfigError(NO_TZ_DATA) from None
        raise ConfigError(f"unknown timezone {raw.get('timezone')!r}") from None

    # Optional here, so a test text can be sent before the sheet exists;
    # anything that needs the schedule says so when it runs.
    schedule = str(raw.get("schedule", "")).strip()
    if not schedule:
        notes.append("no schedule yet: add your Google Sheet's published CSV link")

    cs = raw.get("clicksend", {})
    people = raw.get("people", {})
    if not people.get("admin"):
        raise ConfigError("people.admin: who gets failure alerts? e.g. "
                          "admin = { name = \"Me\", number = \"+61491570156\" }")
    admin = _person(people["admin"], "people.admin")
    group = [_person(p, f"people.group entry {i}") for i, p in enumerate(people.get("group", []), 1)]
    if not group:
        notes.append("people.group is empty: forecasts and warnings will go to nobody")
    numbers = [p["number"] for p in group]
    if len(set(numbers)) != len(numbers):
        raise ConfigError("people.group: the same number is listed twice")
    names = [p["name"].casefold() for p in group]
    if len(set(names)) != len(names):
        raise ConfigError("people.group: two people have the same name; make them different "
                          "(failure alerts say who missed out by name)")

    times = raw.get("times", {})
    quiet = times.get("quiet_hours", ["21:00", "06:00"])
    if not (isinstance(quiet, list) and len(quiet) == 2):
        raise ConfigError('times.quiet_hours: expected ["21:00", "06:00"]')
    t = {name: _time(times.get(name, default), f"times.{name}") for name, default in (
        ("morning_at", "06:00"), ("morning_fresh_after", "03:00"), ("morning_deadline", "07:30"),
        ("evening_at", "16:30"), ("evening_fresh_after", "12:00"), ("evening_deadline", "18:00"))}
    for kind in ("morning", "evening"):
        if not t[f"{kind}_fresh_after"] <= t[f"{kind}_at"] <= t[f"{kind}_deadline"]:
            raise ConfigError(f"times: need {kind}_fresh_after <= {kind}_at <= {kind}_deadline")

    return Config(
        path=path,
        timezone=tz,
        schedule=schedule,
        state_dir=(Path(str(raw["state_dir"])).expanduser() if raw.get("state_dir")
                   else files.state_dir()),
        username=str(cs.get("username", "")),
        api_key=str(cs.get("api_key", "")),
        admin=admin,
        group=group,
        **t,
        quiet_start=_time(quiet[0], "times.quiet_hours"),
        quiet_end=_time(quiet[1], "times.quiet_hours"),
        warnings=notes,
    )


def time_zone_data_ok():
    try:
        ZoneInfo("Australia/Sydney")
        return True
    except ZoneInfoNotFoundError:
        return False


def require_clicksend(cfg):
    if not cfg.username or not cfg.api_key:
        raise ConfigError("clicksend.username and clicksend.api_key are needed to send")
