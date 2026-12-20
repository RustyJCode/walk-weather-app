"""Read the Bureau of Meteorology's public forecast and warning files.

BoM publishes its products as files on an anonymous FTP server. Two kinds are
used here:

* Precis forecasts, one XML file per state (for example IDT16710 for
  Tasmania). Each forecast place (type="location") belongs to a public weather
  district (its parent-aac, for example TAS_PW003) and has one forecast-period
  per day.
* Warnings. Every product has a small "<ID>.amoc.xml" metadata file. For a
  warning (product-type W) it lists each hazard, the districts it covers, how
  urgent it is, and its phase: NEW, REN (renewed), UPG (upgraded), CAN
  (cancelled) and so on.
"""
import ftplib
import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime

FTP_HOST = "ftp.bom.gov.au"
FWO_DIR = "/anon/gen/fwo"
TIMEOUT = 30  # seconds
MAX_BYTES = 5_000_000  # the NSW forecast is about 0.75 MB

# Precis forecast product for each state (checked against the server 2026-12-21).
# The ACT's places are in the NSW file, in their own district.
PRECIS_PRODUCTS = {"NSW": "IDN11060", "ACT": "IDN11060", "TAS": "IDT16710",
                   "SA": "IDS10044", "WA": "IDW14199"}
# BoM product IDs start with these letters for each state's office.
STATE_PREFIX = {"NSW": "IDN", "ACT": "IDN", "TAS": "IDT", "SA": "IDS", "WA": "IDW"}
# Each walk's times (6am, 4:30pm, "today") are its own state's local time.
STATE_TIMEZONE = {"NSW": "Australia/Sydney", "ACT": "Australia/Sydney",
                  "TAS": "Australia/Hobart", "SA": "Australia/Adelaide",
                  "WA": "Australia/Perth"}
ACT_DISTRICT = "NSW_PW017"   # "Australian Capital Territory" in the NSW file


class BomError(Exception):
    """Anything that stops us getting or reading BoM data."""


# --------------------------------------------------------------------------
# Downloading
# --------------------------------------------------------------------------

class _TooBig(Exception):
    pass


# Worth one more try: timeouts, dropped connections, and FTP's own
# "try again later" (4xx) replies. A 5xx reply (no such file) is not.
TRANSIENT = (OSError, EOFError, ftplib.error_temp, ftplib.error_reply)


class Bom:
    """One FTP session. Use as a context manager: `with Bom() as bom: ...`.

    Each download is tried twice: if the first try hits a temporary fault,
    the session is reconnected and the download tried once more."""

    def __init__(self, host=FTP_HOST):
        self.host = host
        self.ftp = None

    def _connect(self):
        try:
            self.ftp = ftplib.FTP(self.host, timeout=TIMEOUT)
            self.ftp.login()
        except (OSError, EOFError, ftplib.Error) as e:
            raise BomError(f"cannot connect to {self.host}: {e}") from None

    def _close(self):
        if self.ftp is None:
            return
        try:
            self.ftp.quit()
        except (OSError, EOFError, ftplib.Error):
            self.ftp.close()
        self.ftp = None

    def __enter__(self):
        self._connect()
        return self

    def __exit__(self, *exc):
        self._close()

    def _twice(self, what, action):
        for attempt in (1, 2):
            try:
                return action()
            except _TooBig:
                raise BomError(f"{what} is larger than {MAX_BYTES // 1_000_000} MB; "
                               "not what walkwx expects") from None
            except TRANSIENT as e:
                if attempt == 2:
                    raise BomError(f"{what} failed twice: {e}") from None
                self._close()
                self._connect()
            except ftplib.Error as e:
                raise BomError(f"{what} failed: {e}") from None

    def fetch(self, name):
        """Download one file from the forecast directory, as bytes."""
        def action():
            buf = io.BytesIO()

            def write(block):
                if buf.tell() + len(block) > MAX_BYTES:
                    raise _TooBig()
                buf.write(block)
            self.ftp.retrbinary(f"RETR {FWO_DIR}/{name}", write)
            if buf.tell() == 0:
                raise BomError(f"{name} was empty")
            return buf.getvalue()
        return self._twice(f"downloading {name}", action)

    def list_names(self):
        """File names (without directory) in the forecast directory."""
        return self._twice(f"listing {FWO_DIR}", lambda: [
            n.rsplit("/", 1)[-1] for n in self.ftp.nlst(FWO_DIR)])


def _parse_xml(data, what):
    try:
        return ET.fromstring(data)
    except ET.ParseError as e:
        raise BomError(f"{what} is not valid XML: {e}") from None


def _time(text, what):
    """BoM times look like 2026-12-20T21:54:56+11:00 or 2026-12-21T09:34:50Z."""
    if not text:
        raise BomError(f"{what}: missing time")
    try:
        return datetime.fromisoformat(text.strip())
    except ValueError:
        raise BomError(f"{what}: bad time {text!r}") from None


# --------------------------------------------------------------------------
# Forecasts
# --------------------------------------------------------------------------

@dataclass
class Period:
    day: date
    precis: str | None = None
    min_t: str | None = None
    max_t: str | None = None
    rain_chance: str | None = None   # "40%"
    rain_amount: str | None = None   # "0 to 2 mm"


@dataclass
class Place:
    name: str
    aac: str          # BoM's code for the place, e.g. TAS_PT045
    district: str     # public weather district, e.g. TAS_PW003
    periods: dict = field(default_factory=dict)  # date -> Period


@dataclass
class Forecast:
    product: str
    issued: datetime  # timezone-aware
    places: dict      # name.casefold() -> Place
    districts: dict = field(default_factory=dict)  # district aac -> name, e.g. "Illawarra"

    def place(self, name):
        return self.places.get(name.strip().casefold())

    def district_name(self, aac):
        return self.districts.get(aac, aac)


def in_state(place, state):
    """NSW and the ACT share a forecast file; tell their places apart."""
    if state == "ACT":
        return place.district == ACT_DISTRICT
    if state == "NSW":
        return place.district != ACT_DISTRICT
    return True


def _text(node, tag, kind):
    value = node.findtext(f"{tag}[@type='{kind}']")
    value = value.strip() if value else ""
    return value or None


def parse_forecast(data, product="forecast"):
    root = _parse_xml(data, product)
    issued = _time(root.findtext("amoc/issue-time-local"), product)
    places, districts = {}, {}
    for area in root.iter("area"):
        aac = area.get("aac", "")
        if re.search(r"_PW\d+$", aac) and area.get("description"):
            districts[aac] = area.get("description").strip()
        if area.get("type") != "location":
            continue
        place = Place(name=area.get("description", "").strip(),
                      aac=area.get("aac", ""), district=area.get("parent-aac", ""))
        for fp in area.findall("forecast-period"):
            start = fp.get("start-time-local", "")
            try:
                day = date.fromisoformat(start[:10])
            except ValueError:
                continue
            place.periods[day] = Period(
                day=day,
                precis=_text(fp, "text", "precis"),
                min_t=_text(fp, "element", "air_temperature_minimum"),
                max_t=_text(fp, "element", "air_temperature_maximum"),
                rain_chance=_text(fp, "text", "probability_of_precipitation"),
                rain_amount=_text(fp, "element", "precipitation_range"),
            )
        if place.name:
            places[place.name.casefold()] = place
    if not places:
        raise BomError(f"{product}: no forecast places found")
    return Forecast(product=product, issued=issued, places=places, districts=districts)


def get_forecast(bom, state):
    """The forecast for one state's places."""
    try:
        product = PRECIS_PRODUCTS[state]
    except KeyError:
        raise BomError(f"no forecast product known for state {state!r}") from None
    fc = parse_forecast(bom.fetch(f"{product}.xml"), product)
    fc.places = {k: p for k, p in fc.places.items() if in_state(p, state)}
    return fc


# --------------------------------------------------------------------------
# Warnings
# --------------------------------------------------------------------------

@dataclass
class Hazard:
    index: str
    type: str
    severity: str
    urgency: str
    phase: str
    headline: str
    districts: dict   # district aac -> that district's phase (NEW, REN, UPG, CAN...)


@dataclass
class BomWarning:
    id: str
    product_type: str
    issued: datetime
    expires: datetime | None
    hazards: list


def parse_amoc(data, name="amoc"):
    root = _parse_xml(data, name)
    product_type = (root.findtext("product-type") or "").strip()
    ident = (root.findtext("identifier") or name).strip()
    if product_type != "W":
        return BomWarning(ident, product_type, None, None, [])
    issued = _time(root.findtext("issue-time-local"), ident)
    expiry = root.findtext("expiry-time")
    expires = _time(expiry, ident) if expiry else None
    hazards = []
    for hz in root.findall("hazard"):
        listed = [(a.get("aac"), (a.get("description") or "").strip(),
                   (a.get("phase") or hz.get("phase") or "").upper())
                  for a in hz.iter("area")
                  if a.get("type") == "public-district" and a.get("aac")]
        headline = " ".join((hz.findtext("headline") or "").split())
        hazards.append(Hazard(
            index=hz.get("index", "1"),
            type=hz.get("type", ""),
            severity=hz.get("severity", ""),
            urgency=hz.get("urgency", ""),
            phase=(hz.get("phase") or "").upper(),
            headline=headline,
            districts=covered_districts(listed, headline),
        ))
    return BomWarning(ident, product_type, issued, expires, hazards)


def covered_districts(listed, headline):
    """The districts a hazard really covers: {aac: phase}.

    BoM can give every hazard in a product the same district list (seen
    2026-12-20: one Tasmanian heatwave product with an Extreme and a Severe
    hazard, both listing all ten districts), while each headline names only its
    own. So keep the listed districts whose names appear in the headline. If the
    headline names none of them, keep them all: better a warning too many than
    one missed."""
    text = headline.casefold()
    named = {}
    # Longest names first, blanked out once found, so "Western" can't match
    # inside "Lower Western".
    for aac, desc, phase in sorted(listed, key=lambda x: -len(x[1])):
        if not desc:
            continue
        pattern = re.compile(rf"\b{re.escape(desc.casefold())}\b")
        if pattern.search(text):
            named[aac] = phase
            text = pattern.sub(" ", text)
    if named:
        return named
    return {aac: phase for aac, _, phase in listed}


def amoc_names(names, states):
    """The metadata files of the given states' products, e.g. IDT21013.amoc.xml."""
    prefixes = "|".join(sorted(STATE_PREFIX[s] for s in states if s in STATE_PREFIX))
    if not prefixes:
        return []
    pattern = re.compile(rf"^(?:{prefixes})\d{{5}}\.amoc\.xml$")
    return sorted(n for n in names if pattern.match(n))
