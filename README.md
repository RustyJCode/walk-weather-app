# walkwx

Bureau of Meteorology forecasts and warnings by SMS for a walking group.

You plan the trip in a Google Sheet: one row per day, with the BoM forecast
place nearest the walk. walkwx then texts everyone in the group:

- **the evening before** each walk, with BoM's afternoon forecast (issued
  about 4pm);
- **the morning of** each walk, with BoM's early forecast (issued about
  4:15am), sent at 6am;
- **BoM warnings** for the walk's district (today's and tomorrow's walks) as
  soon as they're new, upgraded or cancelled. Overnight (9pm to 6am) only
  urgent ones are sent at once: thunderstorms, severe weather, floods, and
  anything BoM marks Immediate or Expected. The rest wait until 6am.

Each forecast is a single SMS that shows when BoM issued it, so a text that
arrives late, after you walk back into coverage, is still clear:

```
Mon 11 Jan Cradle Valley (BoM Sun 4:36pm): Showers. 6-14C. Rain 80%, 2 to 5 mm. Warnings: none.
```

SMS needs very little signal (much less than mobile data), and the phone
network holds messages for a while when a phone is out of range.

If something goes wrong, the admin gets a text saying so: at once for problems
that won't fix themselves (a misspelt place, someone's text not delivered),
and after half an hour for network trouble (BoM, Google or ClickSend
unreachable), which is usually over by the next run. At most one alert every
6 hours per job, and none overnight.

It's plain Python 3.11+ with no extra packages. It runs on any always-on
Linux machine (a Raspberry Pi is plenty), or on Windows as `walkwx.exe`, with a
setup window instead of a config file: see **[WINDOWS.md](WINDOWS.md)** (test
version). Forecasts come from BoM's public FTP
server (`ftp.bom.gov.au`); texts go through [ClickSend](https://www.clicksend.com/).
New South Wales, the ACT, Tasmania, South Australia and Western Australia are
supported. Each walk keeps its own state's clock: the evening text goes at
4:30pm where the walk is, so 4:30pm in Perth for a WA walk. Other states need
their BoM product IDs adding to `walkwx/bom.py`.

**This is not an emergency warning service.** Keep using official apps and
alerts (Hazards Near Me, TasALERT, the BoM app), and check conditions before
you go.

## Setting up

0. **Get the code.**

   ```
   git clone https://github.com/RustyJCode/walk-weather-app.git ~/walkwx
   cd ~/walkwx
   ```

1. **The sheet.** Download [`sheet/walk-schedule.xlsx`](sheet/walk-schedule.xlsx),
   make a new Google Sheet, and choose File > Import > Upload > that file >
   Replace spreadsheet. Set File > Settings > Locale to Australia.

   On the Schedule tab, type the first date in the yellow cell; the next 13
   days fill in by themselves (drag the last date down for more). For each
   walking day pick the State and the BoM forecast place nearest the walk from
   the drop-downs, and leave rest days empty:

   | Date | Day | State | BoM forecast place | Walk / notes | Check | BoM district |
   |---|---|---|---|---|---|---|
   | 10/01/2027 | Sun | TAS | Cradle Valley | Dove Lake circuit | OK | Central Plateau |

   Check and BoM district fill themselves in; Check turns red if the place
   isn't in that state's list. The Places tab lists all of BoM's forecast
   places (about 390). If BoM adds or renames places, rebuild the file with
   `tools/make_sheet.py` (it needs the `openpyxl` package).

   Using your own sheet instead works too: walkwx needs columns named Date,
   State and BoM forecast place (Place, Location or Town also work), and
   Notes if you like. Dates can be `10/01/2027` (day first) or `2027-01-10`.

   Then choose File > Share > Publish to web, pick the Schedule tab and
   "Comma-separated values (.csv)", and publish. Anyone who has that link can
   read the sheet, so keep only dates, places and notes in it: phone numbers
   go in the config file below, never in the sheet.

2. **ClickSend.** Make an account and add some credit. Your username and API
   key are under Developers > API Credentials.

3. **The config file.**

   ```
   mkdir -p ~/.config/walkwx ~/.local/state/walkwx
   cp config.example.toml ~/.config/walkwx/config.toml
   chmod 600 ~/.config/walkwx/config.toml
   ```

   Fill in the sheet link, the ClickSend details, the admin and the group.
   Ask people before adding their number.

4. **Check it.**

   ```
   python3 -m walkwx check            # config, sheet and places; sends nothing
   python3 -m walkwx evening --dry-run
   python3 -m walkwx test-sms         # one real text, to the admin only
   ```

   `check` lists every walk with the BoM place and district it will use,
   suggests a fix for a misspelt place, lists days with no walk, and shows what
   the next texts will look like. Run it again after every change to the sheet,
   and before you leave.

5. **Schedule it.** Add one line to `crontab -e`:

   ```
   */10 * * * * cd $HOME/walkwx && python3 -m walkwx run >> $HOME/.local/state/walkwx/log.txt 2>&1
   ```

   `run` works out what's due in the config's time zone, whatever the
   computer's own clock is set to. (The log folder must exist before cron's
   first run, which is why step 3 makes it.)

   The log only grows by a few lines a day. To keep it small anyway, this
   second line starts a fresh log each month and keeps the previous one:

   ```
   0 4 1 * * mv -f $HOME/.local/state/walkwx/log.txt $HOME/.local/state/walkwx/log.previous.txt
   ```

## Updating

```
cd ~/walkwx
git pull
python3 -m unittest
python3 -m walkwx check
```

Your settings (`~/.config/walkwx/config.toml`) and what walkwx has already
sent (`~/.local/state/walkwx/`) live outside the code folder, so an update
keeps them. If walkwx ever finds one of its state files damaged, it keeps the
damaged copy next to it (`*.damaged-<date>.json`), starts that file afresh and
tells the admin; a text or two may repeat.

## Commands

| Command | What it does |
|---|---|
| `check` | Read the config and sheet and check every place against BoM. Sends nothing. |
| `places [STATE...]` | List BoM forecast places as CSV, for the sheet's drop-down. |
| `run` | Whatever is due now. Cron runs this every 10 minutes. |
| `morning`, `evening` | Send today's or tomorrow's walk forecast now. |
| `warnings` | Send new or changed warnings now. |
| `test-sms [--group]` | Send a test text to the admin, or to everyone with `--group`. |
| `setup` | Open the setup window (what double-clicking `walkwx.exe` does). Needs tkinter. |
| `autorun on\|off\|status` | Windows: automatic runs every 10 minutes, via Task Scheduler. |
| `selftest [--online]` | Check this computer has what walkwx needs (time zones, and so on). |

`--dry-run` prints what would be sent instead of sending it. Use
`--config PATH` for a config file somewhere else. Commands you run by hand
print their errors; only `run` (from cron) texts them to the admin.

## Windows

[WINDOWS.md](WINDOWS.md) is the guide for people using `walkwx.exe`. Underneath
it's the same code. Settings live in `%APPDATA%\walkwx\config.toml` and what's
been sent, plus the log, in `%LOCALAPPDATA%\walkwx\`. `walkwx.exe` has no
console window, so Task Scheduler's runs every 10 minutes don't flash one; its
output goes to that log (or to the file named in `WALKWX_LOG`).

To run from the source code on Windows instead, install Python 3.11+ and the
time zone data Windows lacks (`py -m pip install tzdata`), then use
`py -m walkwx setup` (or any command above).

`walkwx.exe` is built by GitHub on every change (`.github/workflows/build.yml`),
after the tests pass on Linux and Windows. The build also checks that the exe
starts, that the setup window opens and saves, and that Task Scheduler accepts
and runs the task. Each build's exe can be downloaded from its run's page
(Actions); a tag such as `v0.3.0` makes a release with the exe attached.

## How warnings are chosen

BoM lists each warning's hazards and the public weather districts they cover,
and each forecast place belongs to one district. A warning is sent when it
first covers the district of today's or tomorrow's walk, when it's upgraded
(or its severity or type changes), and when it's cancelled after being sent.
Routine reissues that change nothing aren't sent again. Warnings for coastal
waters (marine) are left out.

## Tests

```
python3 -m unittest -v
```

The tests use made-up BoM files, a fake clock and a fake ClickSend, so they
need no network and send nothing.

## Files

```
walkwx/bom.py        BoM FTP download and XML parsing
walkwx/schedule.py   the sheet (CSV)
walkwx/messages.py   SMS text, kept to GSM-7 and one SMS
walkwx/sms.py        ClickSend
walkwx/config.py     config.toml
walkwx/cli.py        the commands and the rules for when to send
walkwx/files.py      folders, file locking and safe saving (Linux and Windows)
walkwx/settings.py   what the setup window reads and saves
walkwx/gui.py        the setup window
walkwx/windows.py    Windows Task Scheduler
walkwx/app.py        walkwx.exe's starting point (output to the log)
```

Forecast data © Commonwealth of Australia, Bureau of Meteorology.
Code: MIT licence (see LICENSE).
