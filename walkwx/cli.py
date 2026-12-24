"""walkwx: BoM forecasts and warnings by SMS for a walking group.

Commands (run `python3 -m walkwx --help`):
  check      read the config and schedule, check every place against BoM; sends nothing
  places     list BoM forecast places (CSV) for the sheet's drop-down list
  run        do whatever is due now: cron runs this every 10 minutes
  morning    text today's walk forecast now
  evening    text tomorrow's walk forecast now
  warnings   text new, upgraded or cancelled BoM warnings now
  test-sms   send a test message to the admin (or --group: to everyone)
  setup      open the setup window (what double-clicking walkwx.exe does)
  autorun    on Windows: turn automatic runs (every 10 minutes) on or off
  selftest   check this computer has what walkwx needs
"""
import argparse
import csv
import difflib
import json
import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import __version__, files, messages, schedule as schedlib, sms
from . import bom as bomlib
from . import config as configlib

URGENT_WORDS = re.compile(
    r"thunderstorm|severe weather|flash flood|flood warning|tsunami|emergency|bushfire", re.I)
ALERT_GAP = timedelta(hours=6)       # at most one failure alert per job per 6 hours
# Network trouble (BoM or Google or ClickSend unreachable) is usually over by the
# next run, so it's only reported once it has lasted this long (3 runs).
ALERT_AFTER = timedelta(minutes=25)
KEEP_STATE = timedelta(days=21)
LAST_RUN = "last-run.json"           # when `run` last ran, and whether all went well


class JobError(Exception):
    """A job could not do its work; the admin gets told."""


class PartialFailure(Exception):
    """The message went out, but not to everyone."""


# --------------------------------------------------------------------------
# Outside world (tests replace these)
# --------------------------------------------------------------------------

class Runtime:
    def __init__(self, cfg, dry_run=False):
        self.cfg = cfg
        self.dry_run = dry_run
        self.walks = None   # the schedule, read once per command
        self.problems = []  # things the admin should hear about (e.g. a damaged state file)

    def now(self):
        return datetime.now(self.cfg.timezone)

    def bom(self):
        return bomlib.Bom()

    def schedule_text(self):
        return schedlib.read_source(self.cfg.schedule)

    def send(self, text, people):
        if not self.dry_run:
            configlib.require_clicksend(self.cfg)
        return sms.send(text, people, self.cfg.username, self.cfg.api_key, self.dry_run)


@contextmanager
def state(rt, name):
    """A small JSON file in state_dir, locked while in use. Saved on the way out,
    even after an error, so sends that did happen are remembered."""
    folder = rt.cfg.state_dir
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / f"{name}.json"
    with files.locked(folder / f"{name}.lock"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
        except FileNotFoundError:
            data = {}
        except ValueError as e:
            # Keep the damaged file for a person to look at, and start afresh.
            # Starting afresh can repeat texts already sent (better than missing one).
            aside = path.with_name(f"{name}.damaged-{rt.now():%Y%m%d-%H%M%S}.json")
            if not rt.dry_run:
                os.replace(path, aside)
            note = f"{path.name} was damaged ({e}); kept as {aside.name}. Some texts may repeat."
            print(f"warning: {note}", file=sys.stderr)
            rt.problems.append(note)
            data = {}
        try:
            yield data
        finally:
            if not rt.dry_run:
                save_json(path, data)


save_json = files.save_json


def prune(entries, now):
    """Drop entries whose "at" time is older than KEEP_STATE. Entries that
    can't be read are left alone rather than stopping the job."""
    old = []
    for key, value in entries.items():
        try:
            if datetime.fromisoformat(value["at"]) < now - KEEP_STATE:
                old.append(key)
        except (KeyError, TypeError, ValueError):
            continue
    for key in old:
        del entries[key]


def load_walks(rt):
    if rt.walks is None:
        rt.walks = schedlib.parse(rt.schedule_text(), set(bomlib.PRECIS_PRODUCTS))
    return rt.walks


def walk_tz(walk):
    return ZoneInfo(bomlib.STATE_TIMEZONE[walk.state])


def walks_on(walks, now, days_ahead):
    """Walks on their own local today (days_ahead=0) or tomorrow (1). Each
    walk keeps its state's clock: 6pm in Hobart is 3pm in Perth."""
    return [w for d, w in sorted(walks.items())
            if now.astimezone(walk_tz(w)).date() + timedelta(days=days_ahead) == d]


def in_quiet_hours(cfg, t):
    start, end = cfg.quiet_start, cfg.quiet_end
    if start <= end:
        return start <= t < end
    return t >= start or t < end


# --------------------------------------------------------------------------
# Warnings
# --------------------------------------------------------------------------

def scan_warnings(b, states, now, cache):
    """Current (unexpired) BoM warnings for these states.

    Every product has an .amoc.xml file; most aren't warnings. IDs found not to
    be warnings are remembered in the cache so later runs skip them."""
    skip = set(cache.get("not_warnings", []))
    found = []
    for name in bomlib.amoc_names(b.list_names(), states):
        ident = name.split(".")[0]
        if ident in skip:
            continue
        data = b.fetch(name)            # a download failure stops the run
        try:
            w = bomlib.parse_amoc(data, name)
        except bomlib.BomError as e:    # one odd file doesn't
            print(f"skipping {name}: {e}", file=sys.stderr)
            continue
        if w.product_type != "W":
            skip.add(ident)
            continue
        if w.expires is not None and w.expires < now:
            continue
        found.append(w)
    cache["not_warnings"] = sorted(skip)
    return found


def is_cancelled(hazard, district_phase):
    return "CAN" in (district_phase, hazard.phase, hazard.severity.upper())


def is_urgent(hazard):
    return hazard.urgency in ("Immediate", "Expected") or bool(URGENT_WORDS.search(hazard.headline))


def active_warning_names(warnings, district):
    names = []
    for w in warnings:
        for hz in w.hazards:
            phase = hz.districts.get(district)
            if phase is not None and not is_cancelled(hz, phase):
                names.append(messages.short_warning_name(hz.headline))
    return names


def classify(prev, district_phase, hazard, warning):
    """What the group should hear about this warning in this district:
    NEW, UPDATED, CANCELLED, or None (nothing new).

    `prev` is what was recorded when we last sent (or quietly followed) it."""
    cancelled = is_cancelled(hazard, district_phase)
    if prev is not None and prev.get("issued") == warning.issued.isoformat():
        return None                      # this issue was already handled
    # BoM reuses product IDs (every NSW heatwave warning is IDN21013), so a
    # record of an expired or cancelled warning means this one is a new event.
    over = prev is not None and (prev.get("cancelled") or (
        prev.get("expires") and datetime.fromisoformat(prev["expires"]) < warning.issued))
    if prev is None or over:
        return None if cancelled else "NEW"
    if cancelled:
        return "CANCELLED"
    upgraded = "UPG" in (district_phase, hazard.phase) and prev.get("phase") != "UPG"
    if upgraded or hazard.severity != prev.get("severity") or hazard.type != prev.get("type"):
        return "UPDATED"
    return None                          # a routine reissue: same warning again


def record(warning, hazard, district_phase, change, now):
    return {"issued": warning.issued.isoformat(),
            "expires": warning.expires.isoformat() if warning.expires else None,
            "severity": hazard.severity, "type": hazard.type,
            "phase": "UPG" if "UPG" in (district_phase, hazard.phase) else district_phase,
            "cancelled": change == "CANCELLED", "urgent": is_urgent(hazard),
            "at": now.isoformat()}


def warnings_job(rt, scheduled=False):
    cfg = rt.cfg
    now = rt.now()
    walks, _ = load_walks(rt)
    upcoming = walks_on(walks, now, 0) + walks_on(walks, now, 1)
    if not upcoming:
        if not scheduled:
            print("No walk today or tomorrow; no warnings to check.")
        return 0

    with state(rt, "warnings") as st, state(rt, "cache") as cache:
        districts = cache.setdefault("districts", {})   # "TAS|cradle mountain" -> district
        key = lambda w: f"{w.state}|{w.place.strip().casefold()}"
        with rt.bom() as b:
            for w in upcoming:
                if key(w) not in districts:
                    fc = bomlib.get_forecast(b, w.state)
                    for p in fc.places.values():
                        districts[f"{w.state}|{p.name.casefold()}"] = p.district
                if key(w) not in districts:
                    raise JobError(f"{w.place!r} is not a BoM forecast place in {w.state} "
                                   f"(sheet row {w.row})")
            found = scan_warnings(b, {w.state for w in upcoming}, now, cache)

        walks_in = {}
        for w in upcoming:
            walks_in.setdefault(districts[key(w)], []).append(w)
        sent = st.setdefault("sent", {})
        held = st.setdefault("held", {})   # warnings held back tonight (not sent)
        failures = []

        for w in found:
            for hz in w.hazards:
                changes = []
                for district, phase in hz.districts.items():
                    if district not in walks_in:
                        continue
                    k = f"{w.id}/{hz.index}/{district}"
                    prev = sent.get(k)
                    change = classify(prev, phase, hz, w)
                    if change:
                        changes.append((k, district, phase, change))
                    elif (prev is not None and not prev.get("cancelled")
                          and prev.get("issued") != w.issued.isoformat()
                          and not is_cancelled(hz, phase)):
                        # A routine reissue: follow it quietly (new expiry, phase).
                        sent[k] = record(w, hz, phase, None, now) | {"urgent": prev.get("urgent")}
                if not changes:
                    continue
                urgent = is_urgent(hz) or any(sent.get(k, {}).get("urgent") for k, _, _, _ in changes)
                tz = walk_tz(walks_in[changes[0][1]][0])     # quiet hours where the walk is
                hold_key = f"{w.id}/{hz.index}"
                if not urgent and in_quiet_hours(cfg, now.astimezone(tz).time()):
                    if held.get(hold_key) != w.issued.isoformat():   # log it once, not every run
                        print(f"{now:%H:%M} quiet hours: holding {w.id} until morning: {hz.headline}")
                        held[hold_key] = w.issued.isoformat()
                    continue
                held.pop(hold_key, None)
                # One text per kind of change, so a walk whose district was
                # cancelled isn't told the warning is new (or the other way round).
                for change in ("NEW", "UPDATED", "CANCELLED"):
                    group = [c for c in changes if c[3] == change]
                    if not group:
                        continue
                    affected = [walk for _, d, _, _ in group for walk in walks_in[d]]
                    text = messages.warning_sms(change, hz, w.issued, tz, affected)
                    failed = rt.send(text, cfg.group)
                    for k, _, phase, c in group:
                        sent[k] = record(w, hz, phase, c, now)
                    verb = "would send" if rt.dry_run else "sent"
                    print(f"{now:%a %H:%M} {verb} warning ({change}): {hz.headline}")
                    if failed:
                        failures.append(f"{w.id} not delivered to {', '.join(failed)}")
        prune(sent, now)

    if failures:
        raise PartialFailure("; ".join(failures))
    return 0


# --------------------------------------------------------------------------
# Forecasts
# --------------------------------------------------------------------------

def forecast_job(rt, kind, scheduled=False):
    """Text the walk forecast: "morning" for today's walk, "evening" for tomorrow's,
    each by the walk's own local time.

    Run by hand it sends straight away, using BoM's latest forecast. From `run`
    (scheduled=True) it only acts between *_at and an hour after the deadline,
    and before the deadline only once BoM's new issue is there; otherwise it
    returns and the next run (10 minutes later) looks again."""
    now = rt.now()
    walks, _ = load_walks(rt)
    due = walks_on(walks, now, 0 if kind == "morning" else 1)
    if not due and not scheduled:
        print(f"No walk {'today' if kind == 'morning' else 'tomorrow'} in the schedule; "
              "nothing to send.")
    failed = []
    for walk in due:
        failed += send_forecast(rt, kind, walk, now, scheduled)
    if failed:
        raise PartialFailure(f"{kind} forecast not delivered to {', '.join(failed)}")
    return 0


def send_forecast(rt, kind, walk, now, scheduled):
    """Returns the people it couldn't reach (empty list if none or not sent)."""
    cfg = rt.cfg
    tz = walk_tz(walk)
    local_today = now.astimezone(tz).date()
    at_t, fresh_t, deadline_t = {
        "morning": (cfg.morning_at, cfg.morning_fresh_after, cfg.morning_deadline),
        "evening": (cfg.evening_at, cfg.evening_fresh_after, cfg.evening_deadline)}[kind]
    fresh_after = datetime.combine(local_today, fresh_t, tz)
    deadline = datetime.combine(local_today, deadline_t, tz)
    if scheduled and not (datetime.combine(local_today, at_t, tz) <= now
                          <= deadline + timedelta(hours=1)):
        return []

    with state(rt, "forecasts") as st:
        sent = st.setdefault("sent", {})
        done_key = f"{kind}:{walk.day.isoformat()}"
        if done_key in sent:
            if not scheduled:
                print(f"The {kind} forecast for {walk.day} was already sent; not sending it twice.")
            return []

        with rt.bom() as b:
            fc = bomlib.get_forecast(b, walk.state)
            place = fc.place(walk.place)
            if place is None:
                raise JobError(f"{walk.place!r} is not a BoM forecast place in "
                               f"{walk.state} (sheet row {walk.row})")
            fresh = fc.issued >= fresh_after
            if scheduled and not fresh and now < deadline:
                print(f"{now:%H:%M} {kind}: BoM's forecast is still the "
                      f"{fc.issued.astimezone(tz):%a %H:%M} issue; looking again next run.")
                return []
            with state(rt, "cache") as cache:
                warnings = scan_warnings(b, {walk.state}, now, cache)

        if not fresh:
            print(f"Note: sending BoM's {fc.issued.astimezone(tz):%a %H:%M} forecast; "
                  "no newer issue arrived.")
        names = active_warning_names(warnings, place.district)
        text = messages.forecast_sms(walk, place, fc.issued, tz, names)
        print(f"{now:%a %H:%M} {kind} message ({messages.length(text)} characters):\n{text}")
        failed = rt.send(text, cfg.group)
        sent[done_key] = {"at": now.isoformat(), "issued": fc.issued.isoformat()}
        prune(sent, now)
    return failed


# --------------------------------------------------------------------------
# check, places, test-sms
# --------------------------------------------------------------------------

def check(rt):
    cfg = rt.cfg
    ok = True
    print(f"Config: {cfg.path}")
    for note in cfg.warnings:
        print(f"  note: {note}")
    print(f"  admin (failure alerts): {cfg.admin['name']} {sms.mask(cfg.admin['number'])}")
    print(f"  group: {len(cfg.group)} people: "
          + ", ".join(f"{p['name']} {sms.mask(p['number'])}" for p in cfg.group))
    if not (cfg.username and cfg.api_key):
        print("  note: no ClickSend details yet; --dry-run works, real sending won't")

    walks, problems = load_walks(rt)
    today = rt.now().date()
    upcoming = sorted(d for d in walks if d >= today)
    print(f"\nSchedule: {len(walks)} walks, {len(upcoming)} from today on")
    for p in problems:
        print(f"  PROBLEM: {p}")
        ok = False
    if not upcoming:
        return 0 if ok else 1

    with rt.bom() as b:
        forecasts = {s: bomlib.get_forecast(b, s) for s in {walks[d].state for d in upcoming}}
    for d in upcoming:
        w = walks[d]
        fc = forecasts[w.state]
        p = fc.place(w.place)
        if p is None:
            close = difflib.get_close_matches(w.place.casefold(), list(fc.places), n=3)
            hint = (" Did you mean: " + ", ".join(fc.places[c].name for c in close) + "?") if close else ""
            print(f"  PROBLEM: {messages.day_label(d)} {w.state} {w.place!r} is not a BoM "
                  f"forecast place (row {w.row}).{hint}")
            ok = False
        else:
            print(f"  {messages.day_label(d):<11} {w.state:<4}{p.name:<24} "
                  f"{fc.district_name(p.district)} district ({p.aac})  {w.notes}")

    gaps = [upcoming[0] + timedelta(days=i) for i in range((upcoming[-1] - upcoming[0]).days + 1)]
    gaps = [d for d in gaps if d not in walks]
    if gaps:
        print("  No walk (no texts) on: " + ", ".join(messages.day_label(d) for d in gaps))

    now = rt.now()
    for label, days_ahead in (("This morning's text", 0), ("This evening's text", 1)):
        for w in walks_on(walks, now, days_ahead):
            p = forecasts[w.state].place(w.place) if w.state in forecasts else None
            if p:
                text = messages.forecast_sms(w, p, forecasts[w.state].issued, walk_tz(w), [])
                print(f"\n{label} would look like this (warnings not checked here):\n  {text}")
    print("\nAll good." if ok else "\nFix the problems above before you go.")
    return 0 if ok else 1


def places(rt, states):
    out = csv.writer(sys.stdout)
    out.writerow(["State", "BoM forecast place", "District"])
    with rt.bom() as b:
        for s in states:
            fc = bomlib.get_forecast(b, s)
            for p in sorted(fc.places.values(), key=lambda p: p.name):
                out.writerow([s, p.name, p.district])
    return 0


def test_sms(rt, everyone):
    people = rt.cfg.group if everyone else [rt.cfg.admin]
    failed = rt.send("walkwx test message: if you got this, weather texts will reach you.", people)
    if failed:
        raise PartialFailure("test not delivered to " + ", ".join(failed))
    print("Dry run: nothing was sent." if rt.dry_run else "Test sent.")
    return 0


def run_all(rt):
    """Everything that is due now. Cron (or Windows Task Scheduler) runs this
    every 10 minutes."""
    rc = 1
    try:
        # Read the sheet once; if that fails, report it once (not once per job).
        def read_schedule():
            load_walks(rt)
            return 0
        if run_job(rt, "schedule", read_schedule) != 0:
            return rc
        rc = 0
        rc |= run_job(rt, "morning forecast", lambda: forecast_job(rt, "morning", scheduled=True))
        rc |= run_job(rt, "evening forecast", lambda: forecast_job(rt, "evening", scheduled=True))
        rc |= run_job(rt, "warnings", lambda: warnings_job(rt, scheduled=True))
        return rc
    finally:
        record_run(rt, rc)


def record_run(rt, rc):
    """Note when `run` last ran and whether it went well (the setup window shows it)."""
    if rt.dry_run:
        return
    try:
        rt.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        save_json(rt.cfg.state_dir / LAST_RUN,
                  {"at": rt.now().isoformat(), "ok": rc == 0, "version": __version__})
    except OSError as e:
        print(f"could not note this run: {e}", file=sys.stderr)


def read_last_run(folder):
    """(when, ok) of the last `run`, or None if it hasn't run (or can't be read)."""
    try:
        data = json.loads((folder / LAST_RUN).read_text(encoding="utf-8"))
        return datetime.fromisoformat(data["at"]), bool(data["ok"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def selftest(online=False):
    """Check this computer has what walkwx needs. Prints a short report."""
    import platform
    import ssl
    ok = True
    print(f"walkwx {__version__}, Python {platform.python_version()}, {platform.platform()}")
    missing = []
    for name in sorted(set(bomlib.STATE_TIMEZONE.values())):
        try:
            ZoneInfo(name)
        except Exception:
            missing.append(name)
    if missing:
        ok = False
        print(f"Time zones: MISSING {', '.join(missing)}: {configlib.NO_TZ_DATA}")
    else:
        print("Time zones: OK")
    try:
        ssl.create_default_context()
        print("Secure connections: OK")
    except Exception as e:
        ok = False
        print(f"Secure connections: PROBLEM: {e}")
    try:
        import tkinter
        print(f"Setup window: available (Tk {tkinter.TkVersion})")
    except Exception as e:
        print(f"Setup window: not available ({e})")
    print(f"Settings file: {configlib.DEFAULT_PATH}")
    print(f"Memory and log folder: {files.state_dir()}")
    if online:
        try:
            with bomlib.Bom() as b:
                fc = bomlib.get_forecast(b, "TAS")
            print(f"BoM: OK ({len(fc.places)} Tasmanian places, issued {fc.issued:%a %d %b %H:%M})")
        except bomlib.BomError as e:
            ok = False
            print(f"BoM: PROBLEM: {e}")
        # Texts (ClickSend) and the sheet (Google) go over HTTPS. Asking ClickSend
        # without a key must be refused (401): getting any answer proves the
        # secure connection works.
        import urllib.error
        import urllib.request
        try:
            urllib.request.urlopen("https://rest.clicksend.com/v3/account", timeout=30)
            print("HTTPS (ClickSend): OK")
        except urllib.error.HTTPError as e:
            print(f"HTTPS (ClickSend): OK (answered {e.code} without a key, as expected)")
        except (urllib.error.URLError, OSError) as e:
            ok = False
            print(f"HTTPS (ClickSend): PROBLEM: {e}")
    print("All OK." if ok else "Something is missing (see above).")
    return 0 if ok else 1


def autorun(action):
    """Windows: turn the every-10-minutes scheduled task on or off."""
    from . import windows
    if not windows.AVAILABLE:
        print("On Linux, automatic runs use cron: see step 5 of the README.")
        return 1
    try:
        if action == "on":
            print(windows.turn_on())
        elif action == "off":
            print(windows.turn_off())
        print(windows.describe(*windows.status()))
    except windows.SchedulerError as e:
        print(f"autorun: {e}", file=sys.stderr)
        return 1
    return 0


# --------------------------------------------------------------------------

def alert_admin(rt, job, reason):
    """Tell the admin something went wrong: not in quiet hours, and at most
    once every 6 hours per job."""
    now = rt.now()
    if rt.dry_run:
        print(f"[dry run] would alert the admin: {messages.failure_sms(job, reason)}")
        return
    if in_quiet_hours(rt.cfg, now.time()):
        print("Quiet hours: no failure alert now.", file=sys.stderr)
        return
    try:
        with state(rt, "alerts") as st:
            last = st.get(job, {}).get("at")
            if last and now - datetime.fromisoformat(last) < ALERT_GAP:
                return
            rt.send(messages.failure_sms(job, reason), [rt.cfg.admin])
            st[job] = {"at": now.isoformat()}
    except Exception as e:  # the alert itself failed: nothing more we can do
        print(f"could not send the failure alert: {e}", file=sys.stderr)


# Problems that won't fix themselves by the next run: alert straight away.
LASTING = (JobError, PartialFailure, configlib.ConfigError)
# Everything else (network trouble, mostly) only once it has lasted ALERT_AFTER.
PASSING = (bomlib.BomError, schedlib.ScheduleError, sms.SmsError, OSError)


def run_job(rt, job, fn, alert=True):
    """Run one job. With alert=True (scheduled runs), failures are texted to
    the admin; run by hand, they're only printed (you're there to see them)."""
    try:
        result = fn()
    except LASTING + PASSING as e:
        print(f"{rt.now():%a %H:%M} {job}: {e}", file=sys.stderr)
        if alert:
            if isinstance(e, LASTING) or failing_since(rt, job) <= rt.now() - ALERT_AFTER:
                alert_admin(rt, job, str(e))
        result = 1
    else:
        if alert:
            failing_since(rt, job, ok=True)
    if alert and rt.problems:
        alert_admin(rt, "state", " ".join(rt.problems))
        rt.problems = []
    return result


def failing_since(rt, job, ok=False):
    """Note a failure (or with ok=True, a success) of a scheduled job; returns
    when its current run of failures began."""
    now = rt.now()
    if rt.dry_run:
        return now
    with state(rt, "failures") as st:
        if ok:
            st.pop(job, None)
            return now
        st.setdefault(job, now.isoformat())
        try:
            return datetime.fromisoformat(st[job])
        except (TypeError, ValueError):
            st[job] = now.isoformat()
            return now


def main(argv=None):
    parser = argparse.ArgumentParser(prog="walkwx", description=__doc__.split("\n")[0])
    parser.add_argument("--config", help=f"config file (default {configlib.DEFAULT_PATH})")
    parser.add_argument("--version", action="version", version=f"walkwx {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="open the setup window")
    p = sub.add_parser("selftest", help="check this computer has what walkwx needs")
    p.add_argument("--online", action="store_true", help="also try downloading from BoM")
    p = sub.add_parser("autorun", help="Windows: automatic runs every 10 minutes")
    p.add_argument("action", choices=["on", "off", "status"])
    sub.add_parser("check", help="check config, schedule and places; sends nothing")
    p = sub.add_parser("places", help="list BoM forecast places as CSV")
    p.add_argument("states", nargs="*", default=sorted(bomlib.PRECIS_PRODUCTS),
                   help="states to list (default: all known)")
    for name, help_text in (("run", "do whatever is due now (cron: every 10 minutes)"),
                            ("morning", "text today's walk forecast now"),
                            ("evening", "text tomorrow's walk forecast now"),
                            ("warnings", "text new or changed BoM warnings")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--dry-run", action="store_true", help="print instead of sending")
    p = sub.add_parser("test-sms", help="send a test message to the admin")
    p.add_argument("--group", action="store_true", help="send it to the whole group instead")
    p.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "selftest":
        return selftest(online=args.online)
    if args.command == "autorun":
        return autorun(args.action)
    if args.command == "setup":
        try:
            from . import gui
        except ImportError as e:
            print(f"The setup window needs tkinter, which this Python doesn't have ({e}).",
                  file=sys.stderr)
            return 1
        return gui.main(args.config)
    if args.command == "places":
        unknown = [s for s in args.states if s not in bomlib.PRECIS_PRODUCTS]
        if unknown:
            parser.error("unknown state(s): " + ", ".join(unknown))
        try:
            return places(Runtime(None), args.states)
        except bomlib.BomError as e:
            print(e, file=sys.stderr)
            return 1

    try:
        cfg = configlib.load(args.config)
    except configlib.ConfigError as e:
        print(f"config: {e}", file=sys.stderr)
        return 2
    dry = getattr(args, "dry_run", False)
    rt = Runtime(cfg, dry_run=dry)
    if args.command != "check":
        for note in cfg.warnings:
            print(f"note: {note}", file=sys.stderr)

    if args.command == "check":
        try:
            return check(rt)
        except (bomlib.BomError, schedlib.ScheduleError) as e:
            print(f"check: {e}", file=sys.stderr)
            return 1
    if args.command == "run":
        return run_all(rt)
    # Run by hand: errors are printed for you, not texted.
    if args.command == "test-sms":
        return run_job(rt, "test-sms", lambda: test_sms(rt, args.group), alert=False)
    if args.command == "warnings":
        return run_job(rt, "warnings", lambda: warnings_job(rt), alert=False)
    return run_job(rt, f"{args.command} forecast", lambda: forecast_job(rt, args.command),
                   alert=False)
