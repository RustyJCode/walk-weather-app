"""The walk schedule: which BoM forecast place to use on which day.

It comes from a CSV file: a Google Sheet's "Publish to web" CSV link, or a
local file. Columns (first row, any order, names matched loosely):

    Date | State | BoM forecast place | Notes

Dates may be 2027-01-10 or 10/01/2027 (day first, as Australian sheets show).
"""
import csv
import io
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date

TIMEOUT = 30
MAX_BYTES = 1_000_000
MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}
WEEKDAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}


class ScheduleError(Exception):
    """The schedule could not be read at all."""


@dataclass
class Walk:
    day: date
    state: str
    place: str
    notes: str
    row: int  # row number in the sheet, for messages


def read_source(source):
    """Text of the schedule CSV, from a URL or a file path."""
    if not source:
        raise ScheduleError("there's no schedule yet: add your Google Sheet's published "
                            "CSV link to the settings")
    if source.startswith(("https://", "http://")):
        req = urllib.request.Request(source, headers={"User-Agent": "walkwx"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                data = resp.read(MAX_BYTES + 1)
        except (urllib.error.URLError, OSError) as e:
            raise ScheduleError(f"cannot download the schedule: {e}") from None
        if len(data) > MAX_BYTES:
            raise ScheduleError("the schedule is larger than 1 MB; is the link right?")
    else:
        try:
            with open(source, "rb") as f:
                data = f.read(MAX_BYTES + 1)
        except OSError as e:
            raise ScheduleError(f"cannot read the schedule: {e}") from None
    text = data.decode("utf-8-sig", errors="replace")
    if text.lstrip().lower().startswith(("<!doctype html", "<html")):
        raise ScheduleError("the schedule link returned a web page, not CSV. "
                            "Use File > Share > Publish to web > CSV in Google Sheets.")
    return text


# Header names, matched after lower-casing and squeezing spaces. Exact names
# win, in this order of preference; otherwise a header containing the keyword
# is used, if only one does.
EXACT = {
    "date": ["date"],
    "state": ["state"],
    "place": ["bom forecast place", "forecast place", "bom place", "place", "location", "town"],
    "notes": ["notes", "walk / notes", "walk/notes", "walk notes", "note", "walk"],
}
KEYWORDS = {"date": ("date",), "state": ("state",), "place": ("place", "location", "town"),
            "notes": ("note",)}


def _norm(header):
    return " ".join(header.strip().lower().split())


def find_columns(headers):
    """{"date": index, ...} from the header row. Raises ScheduleError if a
    column is missing or could be either of two headers."""
    names = [_norm(h) for h in headers]
    columns = {}
    for field, preferred in EXACT.items():
        for wanted in preferred:
            if wanted in names:
                columns[field] = names.index(wanted)
                break
    taken = set(columns.values())
    for field, words in KEYWORDS.items():
        if field in columns:
            continue
        hits = [i for i, n in enumerate(names)
                if i not in taken and any(w in n for w in words)]
        if len(hits) > 1:
            raise ScheduleError(f"can't tell which column is the {field}: "
                                + " or ".join(repr(headers[i].strip()) for i in hits)
                                + f". Name one of them {field.title()!r}.")
        if hits:
            columns[field] = hits[0]
            taken.add(hits[0])
    missing = [c for c in ("date", "state", "place") if c not in columns]
    if missing:
        raise ScheduleError("the schedule's first row needs columns for: " + ", ".join(missing)
                            + f" (found: {', '.join(headers) or 'nothing'})")
    return columns


def parse_date(text):
    """Read a date however the sheet happens to show it, day first:
    21/12/2026, 21/12/26, 21-12-2026, 21.12.2026, 21 12 26, 21 Dec 2026,
    Mon 21/12/2026, or 2026-12-21. Returns None if it isn't a real date."""
    parts = [p for p in re.split(r"[\s/.,-]+", text.strip().lower()) if p]
    if parts and parts[0][:3] in WEEKDAYS:
        parts = parts[1:]
    if len(parts) != 3:
        return None
    if len(parts[0]) == 4 and parts[0].isdigit():
        y, m, d = parts
    else:
        d, m, y = parts
    month = int(m) if m.isdigit() else MONTHS.get(m[:3])
    if month is None or not d.isdigit() or not y.isdigit() or len(y) not in (2, 4):
        return None
    year = int(y) + (2000 if len(y) == 2 else 0)
    try:
        return date(year, month, int(d))
    except ValueError:
        return None


def parse(text, known_states):
    """Return ({date: Walk}, [problem, ...]). Problems don't stop the rest."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise ScheduleError("the schedule is empty")
    columns = find_columns(rows[0])

    def cell(row, name):
        i = columns.get(name)
        return row[i].strip() if i is not None and i < len(row) else ""

    walks, problems = {}, []
    for n, row in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in row):
            continue
        raw_date, state, place = cell(row, "date"), cell(row, "state").upper(), cell(row, "place")
        if not state and not place:
            continue                     # a date with nothing planned: a rest day
        day = parse_date(raw_date)
        if day is None:
            problems.append(f"row {n}: cannot read the date {raw_date!r}")
            continue
        if state not in known_states:
            problems.append(f"row {n} ({day}): state {state!r} is not one of "
                            + ", ".join(sorted(known_states)))
            continue
        if not place:
            problems.append(f"row {n} ({day}): no BoM forecast place")
            continue
        if day in walks:
            problems.append(f"row {n}: {day} is already on row {walks[day].row}; "
                            "only the first is used")
            continue
        walks[day] = Walk(day, state, place, cell(row, "notes"), n)
    return walks, problems
