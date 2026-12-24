# walkwx on Windows

walkwx texts your walking group the Bureau of Meteorology forecast for each
walk (the evening before, and at 6am on the day), plus any BoM warnings for
the walk's area. You plan the walks in a Google Sheet; walkwx does the rest.

**This is a test version.** If something doesn't work or doesn't make sense,
please say so (on GitHub: Issues > New issue), so it can be fixed.

**It is not an emergency warning service.** Keep using the official apps and
alerts (the BoM app, Hazards Near Me, TasALERT, Alert SA, Emergency WA), and
check conditions before you go.

## What you need

- A Windows 10 or 11 computer that **stays on and signed in** while you're
  away walking. walkwx runs on it every 10 minutes; texts only go out while
  it's awake. A desktop PC or a laptop left plugged in at home is ideal.
- A **ClickSend** account with some credit (clicksend.com). ClickSend sends
  the texts; each text costs a few cents.
- A **Google** account, for the walk sheet.

## Setting up (about 20 minutes)

1. **Download walkwx.exe** from the project's Releases page:
   https://github.com/RustyJCode/walk-weather-app/releases (under *Assets*).
   Your browser may say it *isn't commonly downloaded*: choose **Keep** (in
   Edge: click the three dots, then **Keep**, **Show more**, **Keep anyway**).

2. **Give it a permanent home.** Open Documents, make a new folder called
   `walkwx`, and move `walkwx.exe` into it. Automatic texts use this copy, so
   if it's moved or deleted later, they stop.

3. **Open it** by double-clicking. Windows may say *"Windows protected your
   PC"*: click **More info**, then **Run anyway**. It says that about new
   programs from small projects that haven't bought a signing certificate.
   (walkwx's code is public on GitHub for anyone to check.) Some antivirus
   programs ask about it too.

4. **Box 1, ClickSend.** In your ClickSend account, go to Developers > API
   Credentials. Copy your username and API key into box 1.

5. **Box 2, you.** Your name, your mobile, and your home time zone. You get
   a text if something goes wrong. Tick *"Send me the weather texts too"*
   if you're walking.

6. **Box 3, the group.** Add each person's name and mobile, then click *Add
   to the group*. Ask them first. Their numbers stay on your computer.

7. **Box 4, the walk sheet.**
   - Click **Get the sheet template** to download it.
   - In Google Sheets, start a blank spreadsheet, then File > Import > Upload,
     choose the template, and pick **Replace spreadsheet**.
   - File > Settings > Locale: **Australia** (so dates read day first).
   - On the Schedule tab, type the first date in the yellow cell. For each
     walking day, pick the State and the BoM forecast place nearest the walk.
     Leave rest days empty. The Check column should turn green.
   - File > Share > **Publish to web** > choose **Schedule** and
     **Comma-separated values (.csv)** > Publish. Copy the link it shows and
     paste it into box 4.
   - Anyone with that link can read the sheet, so keep phone numbers out of it.

8. **Save**, then **Send me a test text** (it can take a minute or two to
   arrive), then **Check my sheet**. The check lists every walk with the BoM
   place and district it will use, and says what to fix if anything's wrong.

9. **Turn on** automatic texts.

10. **Keep the computer awake while you're away**: Settings > System > Power
    (or Power & battery) > Screen and sleep: set *"When plugged in, put my
    device to sleep after"* to **Never**. Stay signed in: locking the screen
    is fine. After a restart, sign in again.

## What gets sent, and when

Times are the local time where each walk is (Perth time for a WA walk).

- **About 4:30pm the day before** each walk, once BoM's afternoon forecast is
  out: `Mon 11 Jan Cradle Valley (BoM Sun 4:36pm): Showers. 6-14C. Rain 80%, 2 to 5 mm. Warnings: none.`
- **6am on the day**, with BoM's early-morning forecast.
- **BoM warnings** for the walk's district, as soon as they're new, upgraded
  or cancelled. Overnight (9pm to 6am) only urgent ones go straight away:
  thunderstorms, severe weather, floods. The rest wait until 6am.
- Each forecast fits in one SMS and shows when BoM issued it, so a text that
  arrives late (after walking back into coverage) still makes sense.

States with walks: NSW, ACT, Tasmania, South Australia and Western Australia.

## If something seems wrong

- Open walkwx: the bottom box shows whether automatic texts are on, and when
  walkwx last ran and whether all was fine.
- **Open the log** shows what walkwx sent and any problems.
- If something keeps going wrong (BoM unreachable, a misspelt place, ClickSend
  out of credit), you get a text about it, at most every 6 hours and not
  overnight.

## Where walkwx keeps things

- Your settings (ClickSend key, names and numbers): `%APPDATA%\walkwx\config.toml`
- What's been sent, and the log: `%LOCALAPPDATA%\walkwx\`

(Paste those into the File Explorer address bar to open them.) walkwx only
talks to BoM (forecasts), Google (your sheet) and ClickSend (the texts).

## Removing it

Open walkwx and click **Turn off**. Then delete the `walkwx` folder in
Documents, and the two folders above if you want your settings gone too.
