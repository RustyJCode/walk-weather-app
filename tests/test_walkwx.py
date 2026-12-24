"""Tests for walkwx. Standard library only, no network: BoM, the sheet, the
clock and ClickSend are all replaced with stand-ins.

Run from the project folder:  python3 -m unittest -v
"""
import ftplib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from walkwx import app, bom, cli, config, files, messages, schedule, settings, sms  # noqa: E402
from walkwx import windows  # noqa: E402

TZ = ZoneInfo("Australia/Hobart")
D1 = date(2027, 1, 10)   # a Sunday
D2 = date(2027, 1, 11)


# --------------------------------------------------------------------------
# Building stand-in BoM files
# --------------------------------------------------------------------------

DISTRICT_NAMES = {"TAS_PW003": "Central Plateau", "TAS_PW009": "South East",
                  "NSW_PW005": "Sydney Metropolitan", "NSW_PW017": "Australian Capital Territory",
                  "WA_PW009": "Lower West"}


def forecast_xml(issued, places):
    """places: [(name, aac, district, {date: {precis, min, max, rain, amount}})]"""
    areas = [f'<area aac="{d}" description="{DISTRICT_NAMES[d]}" type="public-district"/>'
             for d in sorted({p[2] for p in places}) if d in DISTRICT_NAMES]
    for name, aac, district, periods in places:
        fps = []
        for i, (d, p) in enumerate(sorted(periods.items())):
            parts = []
            if p.get("min"):
                parts.append(f'<element type="air_temperature_minimum" units="Celsius">{p["min"]}</element>')
            if p.get("max"):
                parts.append(f'<element type="air_temperature_maximum" units="Celsius">{p["max"]}</element>')
            if p.get("amount"):
                parts.append(f'<element type="precipitation_range">{p["amount"]}</element>')
            if p.get("precis"):
                parts.append(f'<text type="precis">{p["precis"]}</text>')
            if p.get("rain"):
                parts.append(f'<text type="probability_of_precipitation">{p["rain"]}</text>')
            fps.append(f'<forecast-period index="{i}" start-time-local="{d}T00:00:00+11:00">'
                       + "".join(parts) + "</forecast-period>")
        areas.append(f'<area aac="{aac}" description="{name}" type="location" '
                     f'parent-aac="{district}">' + "".join(fps) + "</area>")
    return ('<?xml version="1.0" encoding="UTF-8"?><product><amoc><identifier>IDT16710</identifier>'
            f'<issue-time-local tz="EDT">{issued}</issue-time-local></amoc><forecast>'
            '<area aac="TAS_FA001" description="Tasmania" type="region"/>'
            + "".join(areas) + "</forecast></product>").encode()


def tas_forecast(issued="2027-01-10T16:16:00+11:00", precis="Showers.", d1=D1, d2=D2):
    return forecast_xml(issued, [
        ("Cradle Mountain", "TAS_PT100", "TAS_PW003", {
            d1: {"precis": precis, "max": "14", "rain": "80%"},
            d2: {"precis": precis, "min": "6", "max": "14", "rain": "80%", "amount": "2 to 5 mm"},
        }),
        ("Hobart", "TAS_PT200", "TAS_PW009", {
            d1: {"precis": "Sunny.", "max": "25"}, d2: {"precis": "Sunny.", "min": "12", "max": "26"},
        }),
    ])


def amoc_xml(ident, issued, hazards, expiry="2027-01-20T00:00:00Z", product_type="W"):
    """hazards: [(index, type, severity, urgency, phase, headline, [(aac, phase)])]"""
    hz = []
    for index, htype, severity, urgency, phase, headline, areas in hazards:
        area_xml = "".join(f'<area type="public-district" description="x" aac="{a}" phase="{p}"/>'
                           for a, p in areas)
        hz.append(f'<hazard index="{index}" type="{htype}" severity="{severity}" '
                  f'urgency="{urgency}" phase="{phase}"><area-list>{area_xml}</area-list>'
                  f'<headline>{headline}</headline></hazard>')
    return ('<?xml version="1.0" encoding="UTF-8"?><amoc>'
            f'<identifier>{ident}</identifier><issue-time-local tz="EDT">{issued}</issue-time-local>'
            f'<expiry-time>{expiry}</expiry-time><product-type>{product_type}</product-type>'
            + "".join(hz) + "</amoc>").encode()


HEAT = "Severe Heatwave Warning for the Central Plateau District."
STORM = "Severe Thunderstorm Warning for damaging winds for people in the Central Plateau District."

SCHEDULE_CSV = (
    "Date,State,BoM forecast place,Walk / notes\n"
    "10/01/2027,TAS,Cradle Mountain,Dove Lake circuit\n"
    "2027-01-11,tas,cradle mountain,Marions Lookout\n"
)


class FakeBom:
    def __init__(self, files):
        self.files = files
        self.fetched = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def fetch(self, name):
        self.fetched.append(name)
        if name not in self.files:
            raise bom.BomError(f"cannot download {name}: 550")
        return self.files[name]

    def list_names(self):
        return sorted(self.files)


class FakeRuntime(cli.Runtime):
    def __init__(self, cfg, now, files, schedule_csv=SCHEDULE_CSV, dry_run=False):
        super().__init__(cfg, dry_run=dry_run)
        self.clock = now
        self.files = dict(files)
        self.schedule_csv = schedule_csv
        self.sent = []          # (text, [names])
        self.fail_for = []      # names the fake ClickSend fails for
        self.boms = []
        self.bom_down = False   # True: BoM can't be reached at all

    def now(self):
        return self.clock

    def bom(self):
        if self.bom_down:
            raise bom.BomError("cannot connect to ftp.bom.gov.au: timed out")
        b = FakeBom(self.files)
        self.boms.append(b)
        return b

    def schedule_text(self):
        return self.schedule_csv

    def send(self, text, people):
        names = [p["name"] for p in people]
        self.sent.append((text, names))
        return [n for n in names if n in self.fail_for]


CONFIG_TOML = """
timezone = "Australia/Hobart"
schedule = "schedule.csv"
state_dir = '{state}'
[clicksend]
username = "u"
api_key = "k"
[people]
admin = {{ name = "Admin", number = "0491 570 159" }}
group = [ {{ name = "Ann", number = "+61491570157" }}, {{ name = "Bob", number = "+61491570158" }} ]
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        path = self.dir / "config.toml"
        path.write_text(CONFIG_TOML.format(state=self.dir / "state"))
        os.chmod(path, 0o600)
        self.cfg = config.load(path)
        self.out = io.StringIO()
        self._redirects = [redirect_stdout(self.out), redirect_stderr(self.out)]
        for r in self._redirects:
            r.__enter__()

    def tearDown(self):
        for r in reversed(self._redirects):
            r.__exit__(None, None, None)
        self.tmp.cleanup()

    def rt(self, now, files, **kw):
        return FakeRuntime(self.cfg, now, files, **kw)

    def tick(self, rt, when):
        """One cron run of `walkwx run` at local time `when`."""
        rt.clock = when
        rt.walks = None
        return cli.run_all(rt)


def at(d, hh, mm=0):
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=TZ)


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

class ParsingTests(unittest.TestCase):
    def test_forecast_places_periods_and_lookup(self):
        fc = bom.parse_forecast(tas_forecast(), "IDT16710")
        self.assertEqual(fc.issued, datetime(2027, 1, 10, 16, 16, tzinfo=TZ))
        p = fc.place("  cradle MOUNTAIN ")
        self.assertEqual((p.aac, p.district), ("TAS_PT100", "TAS_PW003"))
        self.assertEqual(p.periods[D2].rain_amount, "2 to 5 mm")
        self.assertIsNone(p.periods[D1].min_t)
        self.assertIsNone(fc.place("Atlantis"))

    def test_nsw_and_act_share_a_file_but_not_places(self):
        data = forecast_xml("2027-01-10T16:00:00+11:00", [
            ("Sydney", "NSW_PT131", "NSW_PW005", {D1: {"precis": "Sunny."}}),
            ("Canberra", "NSW_PT027", "NSW_PW017", {D1: {"precis": "Hot."}})])
        b = FakeBom({"IDN11060.xml": data})
        nsw, act = bom.get_forecast(b, "NSW"), bom.get_forecast(b, "ACT")
        self.assertEqual((sorted(nsw.places), sorted(act.places)), (["sydney"], ["canberra"]))
        self.assertEqual(act.district_name("NSW_PW017"), "Australian Capital Territory")
        self.assertEqual(act.district_name("NSW_PW999"), "NSW_PW999")
        self.assertEqual(bom.STATE_PREFIX["ACT"], "IDN")

    def test_forecast_without_places_is_an_error(self):
        with self.assertRaises(bom.BomError):
            bom.parse_forecast(forecast_xml("2027-01-10T04:00:00+11:00", []))
        with self.assertRaises(bom.BomError):
            bom.parse_forecast(b"<not xml")

    def test_amoc_warning(self):
        w = bom.parse_amoc(amoc_xml("IDT21013", "2027-01-10T15:00:00+11:00", [
            ("1", "SWW", "SEV", "Future", "NEW", HEAT, [("TAS_PW003", "NEW"), ("TAS_PW004", "REN")]),
        ]))
        self.assertEqual(w.product_type, "W")
        self.assertEqual(w.expires, datetime(2027, 1, 20, tzinfo=ZoneInfo("UTC")))
        self.assertEqual(w.hazards[0].districts, {"TAS_PW003": "NEW", "TAS_PW004": "REN"})
        self.assertEqual(w.hazards[0].headline, HEAT)

    def test_shared_district_list_is_narrowed_by_headline(self):
        # As BoM sent it on 2026-12-20: two hazards, same district list.
        areas = "".join(f'<area type="public-district" description="{d}" aac="TAS_PW00{i}" phase="REN"/>'
                        for i, d in enumerate(["Furneaux Islands", "North East", "East Coast",
                                               "Western", "Lower Western"], 1))
        hz = ('<hazard index="{i}" type="SWW" severity="{s}" urgency="Future" phase="REN">'
              '<area-list>' + areas + '</area-list><headline>{h}</headline></hazard>')
        data = ('<amoc><identifier>IDT21013</identifier><issue-time-local>2027-01-10T15:00:00+11:00'
                '</issue-time-local><product-type>W</product-type>'
                + hz.format(i=1, s="EXT", h="Extreme Heatwave Warning for the Furneaux Islands, "
                                             "North East and East Coast Districts.")
                + hz.format(i=2, s="SEV", h="Severe Heatwave Warning for the Lower Western District.")
                + hz.format(i=3, s="SEV", h="Severe Thunderstorm Warning for people in parts of the state.")
                + "</amoc>").encode()
        w = bom.parse_amoc(data)
        self.assertEqual(sorted(w.hazards[0].districts), ["TAS_PW001", "TAS_PW002", "TAS_PW003"])
        self.assertEqual(sorted(w.hazards[1].districts), ["TAS_PW005"])   # not plain "Western"
        self.assertEqual(len(w.hazards[2].districts), 5)                   # names none: keep all

    def test_amoc_non_warning_and_marine_areas(self):
        self.assertEqual(bom.parse_amoc(amoc_xml("IDT16710", "2027-01-10T04:00:00+11:00", [],
                                                 product_type="F")).product_type, "F")
        marine = amoc_xml("IDT20100", "2027-01-10T22:00:00+11:00", [])
        marine = marine.replace(b"</amoc>", b'<hazard index="1" phase="NEW"><area-list>'
                                b'<area type="coast" aac="TAS_MW006" phase="NEW"/></area-list>'
                                b"<headline>Wind Warning</headline></hazard></amoc>")
        self.assertEqual(bom.parse_amoc(marine).hazards[0].districts, {})

    def test_amoc_names(self):
        names = ["IDT21013.amoc.xml", "IDT21013.xml", "IDN11060.amoc.xml", "IDS10044.amoc.xml",
                 "IDQ11295.amoc.xml", "IDT2101.amoc.xml", "IDT16710.amoc.xml"]
        self.assertEqual(bom.amoc_names(names, {"TAS", "NSW"}),
                         ["IDN11060.amoc.xml", "IDT16710.amoc.xml", "IDT21013.amoc.xml"])
        self.assertEqual(bom.amoc_names(names, set()), [])


class ScheduleTests(unittest.TestCase):
    def test_parse_good_and_bad_rows(self):
        text = ("Notes,DATE,State,Place\n"
                "Dove Lake,10/01/2027,TAS,Cradle Mountain\n"
                ",,,\n"
                "x,2027-01-11,QLD,Brisbane\n"
                "x,31/02/2027,TAS,Hobart\n"
                "x,2027-01-12,NSW,\n"
                "dup,2027-01-10,TAS,Hobart\n"
                "ok,13/01/27,nsw,Katoomba\n")
        walks, problems = schedule.parse(text, {"NSW", "TAS"})
        self.assertEqual(sorted(walks), [D1, date(2027, 1, 13)])
        self.assertEqual((walks[D1].place, walks[D1].notes, walks[D1].row),
                         ("Cradle Mountain", "Dove Lake", 2))
        self.assertEqual(walks[date(2027, 1, 13)].state, "NSW")
        self.assertEqual(len(problems), 4, problems)
        self.assertTrue(any("QLD" in p for p in problems))
        self.assertTrue(any("31/02/2027" in p for p in problems))
        self.assertTrue(any("already on row 2" in p for p in problems))

    def test_column_names(self):
        cols = schedule.find_columns
        self.assertEqual(cols(["Day", "Date", "State", "Parking place", "BoM forecast place", "Walk / notes"]),
                         {"date": 1, "state": 2, "place": 4, "notes": 5})
        self.assertEqual(cols(["When date", "STATE", "Town"]), {"date": 0, "state": 1, "place": 2})
        with self.assertRaisesRegex(schedule.ScheduleError, "can't tell which column is the place"):
            cols(["Date", "State", "Parking place", "Start place"])

    def test_date_formats(self):
        for text in ("21/12/2026", "21/12/26", "21-12-2026", "21.12.2026", "21 12 26",
                     " 21 Dec 2026 ", "21 December 2026", "Mon 21/12/2026", "2026-12-21"):
            self.assertEqual(schedule.parse_date(text), date(2026, 12, 21), text)
        for text in ("", "31/02/2027", "12/2026", "21 Foo 2026", "21/12/202", "#VALUE!", "x/y/z"):
            self.assertIsNone(schedule.parse_date(text), text)

    def test_dates_with_nothing_planned_are_rest_days(self):
        text = ("Date,Day,State,BoM forecast place,Walk / notes,Check\n"
                "10/01/2027,Sun,TAS,Cradle Mountain,Dove Lake,OK\n"
                "11/01/2027,Mon,,,,\n"
                "12/01/2027,Tue,TAS,,,\n")
        walks, problems = schedule.parse(text, {"TAS"})
        self.assertEqual(sorted(walks), [D1])
        self.assertEqual(len(problems), 1)
        self.assertIn("no BoM forecast place", problems[0])

    def test_missing_columns(self):
        with self.assertRaises(schedule.ScheduleError):
            schedule.parse("Date,Where\n2027-01-10,Hobart\n", {"TAS"})
        with self.assertRaises(schedule.ScheduleError):
            schedule.parse("", {"TAS"})

    def test_web_page_instead_of_csv(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write("<!DOCTYPE html><html>sign in</html>")
        try:
            with self.assertRaisesRegex(schedule.ScheduleError, "Publish to web"):
                schedule.read_source(f.name)
        finally:
            os.unlink(f.name)


class MessageTests(unittest.TestCase):
    def setUp(self):
        self.fc = bom.parse_forecast(tas_forecast(), "IDT16710")
        self.place = self.fc.place("Cradle Mountain")

    def walk(self, day=D2):
        return schedule.Walk(day, "TAS", "Cradle Mountain", "", 2)

    def test_forecast_sms_layout(self):
        text = messages.forecast_sms(self.walk(), self.place, self.fc.issued, TZ, [])
        self.assertEqual(text, "Mon 11 Jan Cradle Mountain (BoM Sun 4:16pm): Showers. 6-14C. "
                               "Rain 80%, 2 to 5 mm. Warnings: none.")
        text = messages.forecast_sms(self.walk(D1), self.place, self.fc.issued, TZ,
                                     ["Severe Heatwave Warning", "Severe Heatwave Warning"])
        self.assertTrue(text.endswith("Max 14C. Rain 80%. WARNING: Severe Heatwave Warning."), text)

    def test_forecast_sms_always_one_sms(self):
        long = "Cloudy with showers, " * 20 + "snow above 900 metres°."
        fc = bom.parse_forecast(tas_forecast(precis=long), "IDT16710")
        names = ["Severe Weather Warning", "Severe Heatwave Warning", "Flood Watch", "Bushfire Watch"]
        for warns in ([], names):
            text = messages.forecast_sms(self.walk(), fc.place("Cradle Mountain"), fc.issued, TZ, warns)
            self.assertLessEqual(messages.length(text), 160, text)
            self.assertEqual(messages.parts(text), 1)
            self.assertIn("6-14C", text)
            self.assertNotIn("°", text)
        self.assertIn("4 BoM warnings in force!", text)

    def test_no_forecast_for_day(self):
        text = messages.forecast_sms(self.walk(date(2027, 2, 1)), self.place, self.fc.issued, TZ, [])
        self.assertIn("No BoM forecast for this day yet.", text)

    def test_gsm(self):
        self.assertEqual(messages.to_gsm("It’s 30°C – “hot” 🔥"), "It's 30C - \"hot\" ?")
        self.assertEqual(messages.length("a€"), 3)
        self.assertEqual(messages.parts("x" * 160), 1)
        self.assertEqual(messages.parts("x" * 161), 2)
        self.assertEqual(messages.parts("x" * 307), 3)

    def test_shorten_counts_double_characters(self):
        for text in ("[" * 300, "a [b] " * 80, "€" + "x" * 600):
            for limit in (160, 459):
                cut = messages.shorten(text, limit)
                self.assertLessEqual(messages.length(cut), limit, (text[:10], limit))
                self.assertTrue(cut.endswith("..."))

    def test_warning_sms_is_at_most_three_parts(self):
        hz = bom.Hazard("1", "SWW", "SEV", "Immediate", "NEW", "Severe Thunderstorm " * 40, {})
        text = messages.warning_sms("NEW", hz, self.fc.issued, TZ, [self.walk()])
        self.assertLessEqual(messages.parts(text), 3)
        self.assertTrue(text.startswith("BoM WARNING (Sun 4:16pm): "))
        self.assertEqual(messages.short_warning_name(HEAT), "Severe Heatwave Warning")


class ConfigTests(unittest.TestCase):
    def write(self, text, mode=0o600):
        d = tempfile.mkdtemp()
        p = Path(d) / "c.toml"
        p.write_text(text)
        os.chmod(p, mode)
        return p

    def test_numbers_normalised_and_permissions_noted(self):
        p = self.write(CONFIG_TOML.format(state="/tmp/x"), mode=0o644)
        cfg = config.load(p)
        self.assertEqual(cfg.admin["number"], "+61491570159")
        # Linux warns; Windows keeps a user's AppData private, so there's nothing to warn about.
        self.assertEqual(any("chmod 600" in n for n in cfg.warnings), not files.WINDOWS)

    def test_bad_values(self):
        for bad in ('number = "12345"', 'number = "+61491570157"'):
            text = CONFIG_TOML.format(state="/tmp/x").replace('number = "+61491570158"', bad)
            with self.assertRaises(config.ConfigError):
                config.load(self.write(text))
        with self.assertRaises(config.ConfigError):
            config.load(self.write('schedule = "x"\n[people]\n'))
        text = CONFIG_TOML.format(state="/tmp/x").replace('name = "Bob"', 'name = "ann"')
        with self.assertRaisesRegex(config.ConfigError, "same name"):
            config.load(self.write(text))
        with self.assertRaises(config.ConfigError):
            config.load("/nonexistent/walkwx.toml")


# --------------------------------------------------------------------------
# Forecast jobs
# --------------------------------------------------------------------------

class ForecastJobTests(Base):
    def evening_files(self, issued):
        return {"IDT16710.xml": tas_forecast(issued=issued),
                "IDT21013.amoc.xml": amoc_xml("IDT21013", "2027-01-10T15:00:00+11:00", [
                    ("1", "SWW", "SEV", "Future", "NEW", HEAT, [("TAS_PW003", "NEW")])]),
                "IDT16710.amoc.xml": amoc_xml("IDT16710", "2027-01-10T04:00:00+11:00", [],
                                              product_type="F")}

    def test_run_sends_evening_text_once_after_afternoon_issue(self):
        rt = self.rt(at(D1, 16, 0), self.evening_files("2027-01-10T04:15:00+11:00"))
        for minute in (0, 10, 20):                      # before evening_at (16:30)
            self.tick(rt, at(D1, 16, minute))
        forecasts = [t for t, _ in rt.sent if not t.startswith("BoM WARNING")]
        self.assertEqual(forecasts, [])
        self.tick(rt, at(D1, 16, 30))                   # due, but BoM hasn't updated
        self.assertEqual([t for t, _ in rt.sent if not t.startswith("BoM WARNING")], [])
        rt.files["IDT16710.xml"] = tas_forecast(issued="2027-01-10T16:36:00+11:00")
        self.assertEqual(self.tick(rt, at(D1, 16, 40)), 0)
        forecasts = [(t, n) for t, n in rt.sent if not t.startswith("BoM WARNING")]
        self.assertEqual(len(forecasts), 1)
        text, names = forecasts[0]
        self.assertEqual(names, ["Ann", "Bob"])
        self.assertEqual(text, "Mon 11 Jan Cradle Mountain (BoM Sun 4:36pm): Showers. 6-14C. "
                               "Rain 80%, 2 to 5 mm. WARNING: Severe Heatwave Warning.")
        warnings = [t for t, _ in rt.sent if t.startswith("BoM WARNING")]
        self.assertEqual(len(warnings), 1)              # the heatwave, once
        for minute in (50, 60, 70):                     # later runs: nothing again
            self.tick(rt, at(D1, 16, 0) + timedelta(minutes=minute))
        self.tick(rt, at(D2, 6, 0) - timedelta(minutes=10))
        self.assertEqual(len(rt.sent), 2)

    def test_run_sends_latest_at_deadline_if_no_fresh_issue(self):
        rt = self.rt(at(D1, 16, 30), self.evening_files("2027-01-10T04:15:00+11:00"))
        for minute in range(30, 120, 10):
            self.tick(rt, at(D1, 16, 0) + timedelta(minutes=minute))
        self.assertEqual([t for t, _ in rt.sent if not t.startswith("BoM WARNING")], [])
        self.tick(rt, at(D1, 18, 0))
        texts = [t for t, _ in rt.sent if not t.startswith("BoM WARNING")]
        self.assertEqual(len(texts), 1)
        self.assertIn("(BoM Sun 4:15am): Showers.", texts[0])
        self.assertIn("no newer issue arrived", self.out.getvalue())

    def test_run_morning_text_and_missed_window(self):
        files = {"IDT16710.xml": tas_forecast(issued="2027-01-10T04:15:00+11:00")}
        rt = self.rt(at(D1, 5, 50), files)
        self.tick(rt, at(D1, 5, 50))
        self.assertEqual(rt.sent, [])
        self.tick(rt, at(D1, 6, 0))
        self.assertEqual(len(rt.sent), 1)
        self.assertTrue(rt.sent[0][0].startswith("Sun 10 Jan Cradle Mountain (BoM Sun 4:15am)"))
        # Computer off all morning: no stale "today" text later in the day.
        rt2 = self.rt(at(D2, 9, 0), {"IDT16710.xml": tas_forecast(issued="2027-01-11T04:15:00+11:00")})
        self.tick(rt2, at(D2, 9, 0))
        self.assertEqual(rt2.sent, [])

    def test_manual_morning_sends_now_and_dry_run_records_nothing(self):
        files = {"IDT16710.xml": tas_forecast(issued="2027-01-09T21:50:00+11:00")}
        rt = self.rt(at(D1, 2, 0), files, dry_run=True)
        cli.forecast_job(rt, "morning")
        cli.forecast_job(rt, "morning")
        self.assertEqual(len(rt.sent), 2)
        self.assertTrue(rt.sent[0][0].startswith("Sun 10 Jan Cradle Mountain (BoM Sat 9:50pm)"))
        self.assertFalse((self.cfg.state_dir / "forecasts.json").exists())

    def test_schedule_failure_alerts_once_after_half_an_hour(self):
        rt = self.rt(at(D1, 10, 0), {}, schedule_csv="")
        self.assertEqual(self.tick(rt, at(D1, 10, 0)), 1)
        for minute in (10, 20):
            self.tick(rt, at(D1, 10, minute))
        self.assertEqual(rt.sent, [])                   # could be a passing hiccup
        for minute in (30, 40, 50):
            self.tick(rt, at(D1, 10, minute))
        self.assertEqual(len(rt.sent), 1)               # then one alert, not one a run
        self.assertEqual(rt.sent[0][1], ["Admin"])
        self.assertIn("walkwx schedule problem: the schedule is empty", rt.sent[0][0])

    def test_passing_network_trouble_is_not_reported(self):
        rt = self.rt(at(D1, 10, 0), {"IDT16710.xml": tas_forecast()})
        rt.bom_down = True                              # BoM unreachable...
        for minute in (0, 10):
            self.tick(rt, at(D1, 10, minute))
        rt.bom_down = False                             # ...then fine again
        self.tick(rt, at(D1, 10, 20))
        rt.bom_down = True                              # a new outage starts the clock again
        for minute in (30, 40, 50):
            self.tick(rt, at(D1, 10, minute))
        self.assertEqual(rt.sent, [])
        self.tick(rt, at(D1, 11, 0))
        self.assertEqual(len(rt.sent), 1)
        self.assertIn("walkwx warnings problem: cannot connect", rt.sent[0][0])

    def test_damaged_state_file_is_kept_and_reported(self):
        self.cfg.state_dir.mkdir(parents=True)
        (self.cfg.state_dir / "warnings.json").write_text('{"sent": {"IDT21013/1/TAS_PW')
        files = {"IDT16710.xml": tas_forecast()}
        rt = self.rt(at(D1, 10, 0), files)
        self.assertEqual(self.tick(rt, at(D1, 10, 0)), 0)
        kept = list(self.cfg.state_dir.glob("warnings.damaged-*.json"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(), '{"sent": {"IDT21013/1/TAS_PW')
        self.assertEqual(json.loads((self.cfg.state_dir / "warnings.json").read_text())["sent"], {})
        self.assertEqual(len(rt.sent), 1)
        self.assertEqual(rt.sent[0][1], ["Admin"])
        self.assertIn("warnings.json was damaged", rt.sent[0][0])
        self.assertEqual(list(self.cfg.state_dir.glob("*.tmp")), [])

    def test_manual_commands_print_errors_but_dont_text(self):
        csv_text = "Date,State,Place\n2027-01-11,TAS,Cradel Mountain\n"
        rt = self.rt(at(D1, 9, 0), {"IDT16710.xml": tas_forecast()}, schedule_csv=csv_text)
        self.assertEqual(cli.run_job(rt, "evening forecast",
                                     lambda: cli.forecast_job(rt, "evening"), alert=False), 1)
        self.assertEqual(rt.sent, [])
        self.assertIn("is not a BoM forecast place", self.out.getvalue())

    def test_no_walk_no_text(self):
        rt = self.rt(at(D2, 16, 30), {"IDT16710.xml": tas_forecast()})
        self.assertEqual(cli.forecast_job(rt, "evening"), 0)
        self.assertEqual(rt.sent, [])

    def test_unknown_place_alerts_admin_once_per_six_hours(self):
        csv_text = "Date,State,Place\n2027-01-11,TAS,Cradel Mountain\n"
        rt = self.rt(at(D1, 9, 0), {"IDT16710.xml": tas_forecast()}, schedule_csv=csv_text)
        self.assertEqual(cli.run_job(rt, "evening forecast", lambda: cli.forecast_job(rt, "evening")), 1)
        self.assertEqual(len(rt.sent), 1)
        text, names = rt.sent[0]
        self.assertEqual(names, ["Admin"])
        self.assertIn("walkwx evening forecast problem: 'Cradel Mountain' is not a BoM", text)
        rt.clock += timedelta(hours=1)
        cli.run_job(rt, "evening forecast", lambda: cli.forecast_job(rt, "evening"))
        self.assertEqual(len(rt.sent), 1)
        rt.clock += timedelta(hours=6)
        cli.run_job(rt, "evening forecast", lambda: cli.forecast_job(rt, "evening"))
        self.assertEqual(len(rt.sent), 2)

    def test_partial_failure_alerts_admin(self):
        files = {"IDT16710.xml": tas_forecast()}
        rt = self.rt(at(D1, 16, 30), files)
        rt.fail_for = ["Bob"]
        cli.run_job(rt, "evening forecast", lambda: cli.forecast_job(rt, "evening"))
        self.assertEqual([n for _, n in rt.sent], [["Ann", "Bob"], ["Admin"]])
        self.assertIn("not delivered to Bob", rt.sent[1][0])

    def test_no_failure_alert_in_quiet_hours(self):
        rt = self.rt(at(D1, 23, 0), {}, schedule_csv="nonsense")
        cli.run_job(rt, "warnings", lambda: cli.warnings_job(rt))
        self.assertEqual(rt.sent, [])


# --------------------------------------------------------------------------
# Warnings job
# --------------------------------------------------------------------------

class LocalTimeTests(Base):
    """A WA walk keeps Perth time while the config's home is Hobart (3 hours ahead)."""
    CSV = "Date,State,Place\n2027-01-11,WA,Perth\n"

    def wa_files(self, issued="2027-01-10T13:00:00+08:00"):
        return {"IDW14199.xml": forecast_xml(issued, [
            ("Perth", "WA_PT053", "WA_PW009",
             {D1: {"precis": "Sunny.", "max": "33"}, D2: {"precis": "Hot.", "min": "20", "max": "39"}})])}

    def test_evening_text_at_half_past_four_perth_time(self):
        rt = self.rt(at(D1, 16, 30), self.wa_files(), schedule_csv=self.CSV)
        self.tick(rt, at(D1, 16, 30))          # 1:30pm in Perth
        self.assertEqual(rt.sent, [])
        self.tick(rt, at(D1, 19, 30))          # 4:30pm in Perth
        self.assertEqual(len(rt.sent), 1)
        self.assertEqual(rt.sent[0][0], "Mon 11 Jan Perth (BoM Sun 1:00pm): Hot. 20-39C. Warnings: none.")

    def test_quiet_hours_by_the_walks_clock(self):
        warning = amoc_xml("IDW21013", "2027-01-10T18:00:00+08:00", [
            ("1", "SWW", "SEV", "Future", "NEW", "Severe Heatwave Warning for the Lower West District.",
             [("WA_PW009", "NEW")])])
        files = self.wa_files() | {"IDW21013.amoc.xml": warning}
        rt = self.rt(at(D1, 22, 30), files, schedule_csv=self.CSV)   # 7:30pm in Perth
        cli.warnings_job(rt)
        self.assertEqual(len(rt.sent), 1)
        self.assertTrue(rt.sent[0][0].startswith("BoM WARNING (Sun 6:00pm): Severe Heatwave"), rt.sent[0][0])


class WarningsJobTests(Base):
    def files(self, *amocs):
        f = {"IDT16710.xml": tas_forecast(),
             "IDT16710.amoc.xml": amoc_xml("IDT16710", "2027-01-10T04:00:00+11:00", [],
                                           product_type="F")}
        for a in amocs:
            f[a[0]] = a[1]
        return f

    def heat(self, issued, phase, severity="SEV", district="TAS_PW003", headline=HEAT):
        return ("IDT21013.amoc.xml", amoc_xml("IDT21013", issued, [
            ("1", "SWW", severity, "Future", phase, headline, [(district, phase)])]))

    def test_new_renewed_upgraded_cancelled(self):
        rt = self.rt(at(D1, 10, 0), self.files(self.heat("2027-01-10T09:00:00+11:00", "NEW")))
        cli.warnings_job(rt)
        self.assertEqual(len(rt.sent), 1)
        self.assertTrue(rt.sent[0][0].startswith("BoM WARNING (Sun 9:00am): Severe Heatwave"))
        self.assertIn("Affects: Sun 10 Jan Cradle Mountain, Mon 11 Jan cradle mountain.", rt.sent[0][0])

        cli.warnings_job(rt)                                   # same issue: nothing
        rt.files.update([self.heat("2027-01-10T15:00:00+11:00", "REN")])
        cli.warnings_job(rt)                                   # renewal: nothing
        self.assertEqual(len(rt.sent), 1)

        rt.files.update([self.heat("2027-01-10T17:00:00+11:00", "UPG", severity="EXT",
                                   headline="Extreme Heatwave Warning for the Central Plateau.")])
        cli.warnings_job(rt)
        self.assertTrue(rt.sent[1][0].startswith("BoM warning UPDATED (Sun 5:00pm): Extreme"))

        rt.clock = at(D1, 19, 0)
        rt.files.update([self.heat("2027-01-10T18:30:00+11:00", "CAN", severity="CAN",
                                   headline="Cancellation of Heatwave Warning.")])
        cli.warnings_job(rt)
        cli.warnings_job(rt)
        self.assertEqual(len(rt.sent), 3)
        self.assertTrue(rt.sent[2][0].startswith("BoM warning cancelled"))

    def test_reused_id_after_expiry_is_new_and_upgrade_marker_sent_once(self):
        first = ("IDT21013.amoc.xml", amoc_xml("IDT21013", "2027-01-10T09:00:00+11:00", [
            ("1", "SWW", "SEV", "Future", "NEW", HEAT, [("TAS_PW003", "NEW")])],
            expiry="2027-01-10T08:00:00Z"))                 # expires 7pm the same day
        rt = self.rt(at(D1, 10, 0), self.files(first))
        cli.warnings_job(rt)
        rt.clock = at(D1, 20, 0)
        rt.files.pop("IDT21013.amoc.xml")                  # expired and gone; no cancellation
        cli.warnings_job(rt)
        # The next morning BoM uses the same ID for a new heatwave.
        rt.clock = at(D2, 7, 0)
        rt.files.update([self.heat("2027-01-11T06:30:00+11:00", "NEW")])
        cli.warnings_job(rt)
        self.assertEqual(len(rt.sent), 2)
        self.assertTrue(rt.sent[1][0].startswith("BoM WARNING (Mon 6:30am)"), rt.sent[1][0])
        # An upgrade, then a reissue that still says UPG: one UPDATED text only.
        rt.files.update([self.heat("2027-01-11T09:00:00+11:00", "UPG")])
        cli.warnings_job(rt)
        rt.files.update([self.heat("2027-01-11T12:00:00+11:00", "UPG")])
        cli.warnings_job(rt)
        rt.files.update([self.heat("2027-01-11T15:00:00+11:00", "REN")])
        cli.warnings_job(rt)
        self.assertEqual([t.split(" (")[0] for t, _ in rt.sent],
                         ["BoM WARNING", "BoM WARNING", "BoM warning UPDATED"])

    def test_mixed_changes_in_one_issue_get_separate_texts(self):
        csv_text = "Date,State,Place\n2027-01-10,TAS,Cradle Mountain\n2027-01-11,TAS,Hobart\n"
        first = ("IDT21013.amoc.xml", amoc_xml("IDT21013", "2027-01-10T09:00:00+11:00", [
            ("1", "SWW", "SEV", "Future", "NEW", HEAT, [("TAS_PW003", "NEW")])]))
        rt = self.rt(at(D1, 10, 0), self.files(first), schedule_csv=csv_text)
        cli.warnings_job(rt)
        # Next issue: dropped for Cradle Mountain's district, added for Hobart's.
        rt.files.update([("IDT21013.amoc.xml", amoc_xml("IDT21013", "2027-01-10T15:00:00+11:00", [
            ("1", "SWW", "SEV", "Future", "REN", HEAT, [("TAS_PW003", "CAN"), ("TAS_PW009", "NEW")])]))])
        cli.warnings_job(rt)
        texts = [t for t, _ in rt.sent[1:]]
        self.assertEqual(len(texts), 2, texts)
        self.assertTrue(texts[0].startswith("BoM WARNING") and texts[0].endswith("Affects: Mon 11 Jan Hobart."))
        self.assertTrue(texts[1].startswith("BoM warning cancelled")
                        and texts[1].endswith("Affects: Sun 10 Jan Cradle Mountain."), texts[1])

    def test_other_districts_expired_and_cancelled_unseen_are_ignored(self):
        rt = self.rt(at(D1, 10, 0), self.files(
            self.heat("2027-01-10T09:00:00+11:00", "NEW", district="TAS_PW009"),
            ("IDT21037.amoc.xml", amoc_xml("IDT21037", "2027-01-09T09:00:00+11:00", [
                ("1", "STW", "SEV", "Immediate", "NEW", STORM, [("TAS_PW003", "NEW")])],
                expiry="2027-01-09T12:00:00Z")),
            ("IDT21033.amoc.xml", amoc_xml("IDT21033", "2027-01-10T09:00:00+11:00", [
                ("1", "SWW", "CAN", "UNK", "CAN", "Cancellation of x.", [("TAS_PW003", "CAN")])]))))
        cli.warnings_job(rt)
        self.assertEqual(rt.sent, [])

    def test_quiet_hours_hold_non_urgent_but_send_thunderstorms(self):
        storm = ("IDT21037.amoc.xml", amoc_xml("IDT21037", "2027-01-10T23:40:00+11:00", [
            ("1", "STW", "SEV", "Immediate", "NEW", STORM, [("TAS_PW003", "NEW")])]))
        rt = self.rt(at(D1, 23, 45), self.files(self.heat("2027-01-10T23:00:00+11:00", "NEW"), storm))
        cli.warnings_job(rt, scheduled=True)
        rt.clock = at(D2, 2, 0)
        cli.warnings_job(rt, scheduled=True)
        self.assertEqual(len(rt.sent), 1)
        self.assertIn("Severe Thunderstorm", rt.sent[0][0])
        self.assertEqual(self.out.getvalue().count("holding IDT21013"), 1)
        rt.clock = at(D2, 6, 0)                                # quiet hours over
        cli.warnings_job(rt, scheduled=True)
        self.assertEqual(len(rt.sent), 2)
        self.assertTrue(rt.sent[1][0].startswith("BoM WARNING (Sun 11:00pm): Severe Heatwave"),
                        rt.sent[1][0])

    def test_non_warning_products_fetched_once(self):
        rt = self.rt(at(D1, 10, 0), self.files())
        cli.warnings_job(rt)
        cli.warnings_job(rt)
        fetched = [n for b in rt.boms for n in b.fetched]
        self.assertEqual(fetched.count("IDT16710.amoc.xml"), 1)
        self.assertEqual(fetched.count("IDT16710.xml"), 1)    # place districts cached too

    def test_no_walks_no_bom(self):
        rt = self.rt(at(date(2027, 3, 1), 10, 0), {})
        self.assertEqual(cli.warnings_job(rt), 0)
        self.assertEqual(rt.boms, [])


class CheckTests(Base):
    def test_check_reports_misspelt_place_with_suggestion(self):
        csv_text = ("Date,State,Place,Notes\n2027-01-10,TAS,Cradle Mountain,Dove Lake\n"
                    "2027-01-13,TAS,Hobarrt,\n")
        rt = self.rt(at(D1, 9, 0), {"IDT16710.xml": tas_forecast()}, schedule_csv=csv_text)
        self.assertEqual(cli.check(rt), 1)
        out = self.out.getvalue()
        self.assertIn("'Hobarrt' is not a BoM forecast place (row 3). Did you mean: Hobart?", out)
        self.assertIn("Central Plateau district (TAS_PT100)  Dove Lake", out)
        self.assertIn("No walk (no texts) on: Mon 11 Jan, Tue 12 Jan", out)
        self.assertIn("This morning's text would look like this", out)
        self.assertIn("+614*****157", out)
        self.assertNotIn("+61491570157", out)
        self.assertEqual(rt.sent, [])


# --------------------------------------------------------------------------
# ClickSend
# --------------------------------------------------------------------------

class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


PEOPLE = [{"name": "Ann", "number": "+61491570157"}, {"name": "Bob", "number": "+61491570158"}]


def clicksend_reply(*statuses, code="SUCCESS"):
    return FakeResponse(json.dumps({"response_code": code, "response_msg": "msg", "data": {
        "messages": [{"to": "61491570157", "status": s} for s in statuses]}}).encode())


class SmsTests(unittest.TestCase):
    def test_success_and_request_contents(self):
        with mock.patch("urllib.request.urlopen", return_value=clicksend_reply("SUCCESS", "SUCCESS")) as m:
            self.assertEqual(sms.send("hi", PEOPLE, "user", "key"), [])
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, sms.CLICKSEND_URL)
        self.assertEqual(req.get_header("Authorization"), "Basic dXNlcjprZXk=")
        body = json.loads(req.data)
        self.assertEqual([x["to"] for x in body["messages"]], ["+61491570157", "+61491570158"])

    def test_partial_and_total_failure(self):
        with mock.patch("urllib.request.urlopen", return_value=clicksend_reply("SUCCESS", "INVALID_RECIPIENT")):
            self.assertEqual(sms.send("hi", PEOPLE, "u", "k"), ["Bob (INVALID_RECIPIENT)"])
        with mock.patch("urllib.request.urlopen", return_value=clicksend_reply("X", "Y")):
            with self.assertRaises(sms.SmsError):
                sms.send("hi", PEOPLE, "u", "k")
        with mock.patch("urllib.request.urlopen", return_value=clicksend_reply(code="INSUFFICIENT_CREDIT")):
            with self.assertRaisesRegex(sms.SmsError, "refused"):
                sms.send("hi", PEOPLE, "u", "k")
        with mock.patch("urllib.request.urlopen", side_effect=OSError("no route")):
            with self.assertRaisesRegex(sms.SmsError, "cannot reach"):
                sms.send("hi", PEOPLE, "u", "k")

    def test_dry_run_sends_nothing(self):
        with mock.patch("urllib.request.urlopen") as m, redirect_stdout(io.StringIO()):
            self.assertEqual(sms.send("hi", PEOPLE, "", "", dry_run=True), [])
        m.assert_not_called()

    def test_mask(self):
        self.assertEqual(sms.mask("+61491570006"), "+614*****006")


if __name__ == "__main__":
    unittest.main()


class TestSmsTests(Base):
    def test_dry_run_says_nothing_was_sent(self):
        rt = self.rt(at(D1, 10, 0), {}, dry_run=True)
        cli.test_sms(rt, everyone=False)
        self.assertIn("Dry run: nothing was sent.", self.out.getvalue())
        self.assertNotIn("Test sent.", self.out.getvalue())
        rt = self.rt(at(D1, 10, 0), {})
        cli.test_sms(rt, everyone=False)
        self.assertIn("Test sent.", self.out.getvalue())
        self.assertEqual(rt.sent[-1][1], ["Admin"])


class StateTests(Base):
    def test_prune_skips_unreadable_entries(self):
        now = at(D1, 10, 0)
        entries = {"old": {"at": (now - timedelta(days=30)).isoformat()},
                   "new": {"at": now.isoformat()}, "no-time": {}, "bad": {"at": "yesterday"},
                   "odd": "text"}
        cli.prune(entries, now)
        self.assertEqual(sorted(entries), ["bad", "new", "no-time", "odd"])


class FakeFTP:
    """Stands in for ftplib.FTP. `plan` is a list of what each RETR does, in order."""
    plan = []
    connections = 0

    def __init__(self, host, timeout):
        FakeFTP.connections += 1

    def login(self):
        pass

    def quit(self):
        pass

    def close(self):
        pass

    def retrbinary(self, cmd, callback):
        step = FakeFTP.plan.pop(0)
        if isinstance(step, Exception):
            raise step
        for i in range(0, len(step), 1000):
            callback(step[i:i + 1000])


class BomDownloadTests(unittest.TestCase):
    def fetch(self, *plan):
        FakeFTP.plan, FakeFTP.connections = list(plan), 0
        with mock.patch("ftplib.FTP", FakeFTP), bom.Bom() as b:
            return b.fetch("IDT16710.xml")

    def test_one_retry_after_a_dropped_connection(self):
        self.assertEqual(self.fetch(ConnectionResetError("reset"), b"<xml/>"), b"<xml/>")
        self.assertEqual(FakeFTP.connections, 2)
        with self.assertRaisesRegex(bom.BomError, "failed twice"):
            self.fetch(TimeoutError("slow"), TimeoutError("slow"))

    def test_no_retry_for_missing_file_and_checks_size(self):
        with self.assertRaisesRegex(bom.BomError, "550"):
            self.fetch(ftplib.error_perm("550 Failed to open file."), b"<xml/>")
        self.assertEqual(FakeFTP.connections, 1)
        with self.assertRaisesRegex(bom.BomError, "was empty"):
            self.fetch(b"")
        with mock.patch.object(bom, "MAX_BYTES", 5000):
            with self.assertRaisesRegex(bom.BomError, "larger than"):
                self.fetch(b"x" * 6000)


# --------------------------------------------------------------------------
# Files, settings window logic, Windows scheduling, walkwx.exe output
# --------------------------------------------------------------------------

class FilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_lock_is_exclusive(self):
        import threading
        import time
        lock = self.dir / "x.lock"
        order = []
        holding = threading.Event()

        def hold():
            with files.locked(lock):
                holding.set()
                time.sleep(0.6)
                order.append("first done")
        t = threading.Thread(target=hold)
        t.start()
        holding.wait(5)
        with files.locked(lock):
            order.append("second in")
        t.join()
        self.assertEqual(order, ["first done", "second in"])

    def test_write_text_safely(self):
        target = self.dir / "a.json"
        files.save_json(target, {"b": 1, "a": [1, 2]})
        files.write_text_safely(self.dir / "secret.toml", "key = 1\n", private=True)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"a": [1, 2], "b": 1})
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["a.json", "secret.toml"])
        self.assertFalse(files.readable_by_others(self.dir / "secret.toml"))
        if not files.WINDOWS:
            os.chmod(target, 0o644)
            self.assertTrue(files.readable_by_others(target))

    def test_folders_follow_the_system(self):
        if files.WINDOWS:
            with mock.patch.dict(os.environ, {"APPDATA": r"C:\A", "LOCALAPPDATA": r"C:\L"}):
                self.assertEqual(files.config_dir(), Path(r"C:\A") / "walkwx")
                self.assertEqual(files.log_path(), Path(r"C:\L") / "walkwx" / "log.txt")
        else:
            self.assertEqual(files.config_dir(), Path.home() / ".config" / "walkwx")
            self.assertEqual(files.log_path(), Path.home() / ".local" / "state" / "walkwx" / "log.txt")
        self.assertEqual(config.DEFAULT_PATH, files.config_dir() / "config.toml")


class SettingsFormTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "walkwx" / "config.toml"

    def tearDown(self):
        self.tmp.cleanup()

    def form(self, **kw):
        base = dict(username="me@example.com", api_key='ab"c\\d', organiser_name="Rusty",
                    organiser_number="0491 570 156", organiser_gets_texts=True,
                    others=[("Carl", "0491570157"), ("Tony", "+61 491 570 158")],
                    schedule="https://docs.google.com/x/pub?output=csv",
                    timezone="Australia/Hobart")
        base.update(kw)
        return settings.Form(**base)

    def test_save_and_load_round_trip(self):
        self.assertEqual(settings.save_form(self.path, self.form()), [])
        cfg = config.load(self.path)
        self.assertEqual(cfg.api_key, 'ab"c\\d')
        self.assertEqual(cfg.admin, {"name": "Rusty", "number": "+61491570156"})
        self.assertEqual([(p["name"], p["number"]) for p in cfg.group],
                         [("Rusty", "+61491570156"), ("Carl", "+61491570157"), ("Tony", "+61491570158")])
        self.assertEqual(str(cfg.timezone), "Australia/Hobart")
        back = settings.load_form(self.path)
        self.assertEqual((back.organiser_name, back.organiser_gets_texts, back.others),
                         ("Rusty", True, [("Carl", "+61491570157"), ("Tony", "+61491570158")]))
        self.assertFalse(files.readable_by_others(self.path))
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["config.toml"])

    def test_organiser_can_get_alerts_only(self):
        settings.save_form(self.path, self.form(organiser_gets_texts=False))
        cfg = config.load(self.path)
        self.assertEqual([p["name"] for p in cfg.group], ["Carl", "Tony"])
        self.assertFalse(settings.load_form(self.path).organiser_gets_texts)

    def test_problems_are_reported_and_good_settings_kept(self):
        self.assertEqual(settings.save_form(self.path, self.form()), [])
        before = self.path.read_text(encoding="utf-8")
        for bad, expect in ((dict(organiser_number="12345"), "doesn't look right"),
                            (dict(organiser_name=" "), "Type your name"),
                            (dict(others=[("Carl", "0491570157"), ("carl", "0491570158")]), "Two people"),
                            (dict(others=[("Carl", "0491570156")]), "same mobile number"),
                            (dict(timezone="Mars/Olympus"), "time zone")):
            found = settings.save_form(self.path, self.form(**bad))
            self.assertTrue(any(expect in f for f in found), (bad, found))
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["config.toml"])

    def test_keeps_settings_the_window_doesnt_show(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('schedule = "x"\nstate_dir = \'C:\\Walk\\state\'\n'
                             '[people]\nadmin = { name = "Rusty", number = "+614XXXXXXXX" }\n'
                             '[times]\nevening_at = 17:00:00\nquiet_hours = ["22:00", "06:30"]\n',
                             encoding="utf-8")
        form = settings.load_form(self.path)          # half-finished file: still loads
        self.assertEqual((form.organiser_name, form.organiser_number), ("Rusty", "+614XXXXXXXX"))
        self.assertTrue(settings.save_form(self.path, form))     # placeholder number: refused
        form.organiser_number = "0491570156"
        self.assertEqual(settings.save_form(self.path, form), [])
        cfg = config.load(self.path)
        self.assertEqual(str(cfg.state_dir), str(Path(r"C:\Walk\state")))
        self.assertEqual((cfg.evening_at.hour, cfg.quiet_start.hour, cfg.quiet_end.minute), (17, 22, 30))

    def test_no_sheet_yet_is_allowed_and_explained(self):
        self.assertEqual(settings.save_form(self.path, self.form(schedule="")), [])
        cfg = config.load(self.path)
        self.assertTrue(any("no schedule yet" in n for n in cfg.warnings))
        with self.assertRaisesRegex(schedule.ScheduleError, "no schedule yet"):
            schedule.read_source(cfg.schedule)

    def test_missing_file_gives_empty_form(self):
        form = settings.load_form(self.path)
        self.assertEqual((form.organiser_name, form.others, form.timezone), ("", [], "Australia/Sydney"))


class WindowsTaskTests(unittest.TestCase):
    def test_task_definition(self):
        xml = windows.task_xml(r"C:\Walk & Talk\walkwx.exe", "run", r"C:\Walk & Talk",
                               start=datetime(2026, 12, 24, 10, 41, 37))
        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml.encode("utf-16"))
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        text = lambda path: root.find(path, ns).text
        self.assertEqual(text("t:Triggers/t:TimeTrigger/t:Repetition/t:Interval"), "PT10M")
        self.assertEqual(text("t:Triggers/t:TimeTrigger/t:StartBoundary"), "2026-12-24T10:41:00")
        self.assertEqual(text("t:Settings/t:DisallowStartIfOnBatteries"), "false")
        self.assertEqual(text("t:Settings/t:StopIfGoingOnBatteries"), "false")
        self.assertEqual(text("t:Settings/t:MultipleInstancesPolicy"), "IgnoreNew")
        self.assertEqual(text("t:Actions/t:Exec/t:Command"), r"C:\Walk & Talk\walkwx.exe")
        self.assertEqual(text("t:Actions/t:Exec/t:Arguments"), "run")
        self.assertEqual(windows.parse_task(xml), (True, r"C:\Walk & Talk\walkwx.exe"))
        self.assertEqual(windows.parse_task(xml.replace("<Enabled>true</Enabled>\n    <Hidden>",
                                                        "<Enabled>false</Enabled>\n    <Hidden>"))[0], False)
        self.assertEqual(windows.parse_task("not xml"), (None, None))

    def test_run_command(self):
        command, arguments, _ = windows.run_command()
        self.assertIn("python", Path(command).name.lower())
        self.assertEqual(arguments, "-m walkwx run")
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", r"C:\Tools\walkwx.exe"):
            command, arguments, workdir = windows.run_command()
        self.assertEqual((command, arguments), (r"C:\Tools\walkwx.exe", "run"))

    def test_risky_locations(self):
        with mock.patch.dict(os.environ, {"TEMP": r"C:\Users\Ann\AppData\Local\Temp"}):
            self.assertEqual(windows.risky_location(r"C:\Users\Ann\Downloads\walkwx.exe"),
                             "your Downloads folder")
            self.assertIn("temporary", windows.risky_location(
                r"C:\Users\Ann\AppData\Local\Temp\Temp1_walkwx.zip\walkwx.exe"))
            self.assertIsNone(windows.risky_location(r"C:\Users\Ann\Documents\walkwx\walkwx.exe"))

    def test_describe(self):
        self.assertIn("ON", windows.describe("on"))
        self.assertIn("not set up", windows.describe("missing"))
        self.assertIn("older copy", windows.describe("moved", r"D:\old\walkwx.exe"))


class AppOutputTests(unittest.TestCase):
    def test_output_goes_to_the_log_and_the_log_is_kept_small(self):
        tmp = tempfile.TemporaryDirectory()
        log = Path(tmp.name) / "log.txt"
        log.write_text("x" * 50, encoding="utf-8")
        saved = sys.stdout, sys.stderr
        try:
            with mock.patch.dict(os.environ, {"WALKWX_LOG": str(log)}), \
                    mock.patch.object(app, "MAX_LOG", 10):
                self.assertEqual(app.send_output_to_log(), log)
                print("hello log")
                self.assertEqual(app.main(["--version"]), 0)
            sys.stdout.close()
        finally:
            sys.stdout, sys.stderr = saved
        self.assertEqual((Path(tmp.name) / "log.previous.txt").read_text(encoding="utf-8"), "x" * 50)
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["hello log", f"walkwx {__import__('walkwx').__version__}"])
        tmp.cleanup()

    def test_nothing_changes_with_a_console(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WALKWX_LOG", None)
            self.assertIsNone(app.send_output_to_log())


class RunRecordTests(Base):
    def test_run_records_when_it_ran(self):
        rt = self.rt(at(D1, 10, 0), {"IDT16710.xml": tas_forecast()})
        self.assertEqual(self.tick(rt, at(D1, 10, 0)), 0)
        self.assertEqual(cli.read_last_run(self.cfg.state_dir), (at(D1, 10, 0), True))
        rt.bom_down = True
        rt.schedule_csv = ""
        self.tick(rt, at(D1, 10, 10))
        self.assertEqual(cli.read_last_run(self.cfg.state_dir), (at(D1, 10, 10), False))
        self.assertIsNone(cli.read_last_run(self.cfg.state_dir / "nowhere"))

    def test_selftest_and_autorun_report(self):
        self.assertEqual(cli.selftest(), 0)
        out = self.out.getvalue()
        self.assertIn("Time zones: OK", out)
        self.assertIn("Settings file:", out)
        if not windows.AVAILABLE:
            self.assertEqual(cli.autorun("status"), 1)
            self.assertIn("cron", self.out.getvalue())
