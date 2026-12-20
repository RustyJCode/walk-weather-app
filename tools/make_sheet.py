"""Build the walk schedule spreadsheet (sheet/walk-schedule.xlsx).

Reads BoM's current forecast places for each state, then writes a workbook to
import into Google Sheets (File > Import > Upload > Replace spreadsheet):

  Schedule  one row per day: Date, Day, State, BoM forecast place, Walk / notes,
            plus Check and BoM district columns that fill themselves in.
            Drop-down lists for State and place. 14 days ready; to add more,
            drag the last date down.
  Places    every BoM forecast place, by state, with its weather district.
  How to    short instructions.

Needs openpyxl (the only non-standard package anywhere in walkwx):
    python3 -m venv .venv && .venv/bin/pip install openpyxl
    .venv/bin/python tools/make_sheet.py [output.xlsx]
"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openpyxl import Workbook  # noqa: E402
from openpyxl.comments import Comment  # noqa: E402
from openpyxl.formatting.rule import FormulaRule  # noqa: E402
from openpyxl.styles import Alignment, Font, PatternFill  # noqa: E402
from openpyxl.worksheet.datavalidation import DataValidation  # noqa: E402

from walkwx import bom  # noqa: E402

STATES = ["NSW", "ACT", "TAS", "SA", "WA"]
DAYS = 14          # rows with dates ready to go
ROWS = 200         # rows with drop-downs and formulas, so extending is just dragging dates
BOLD = Font(bold=True)
HEAD_FILL = PatternFill("solid", fgColor="DDEBF7")
START_FILL = PatternFill("solid", fgColor="FFF2CC")
RED = PatternFill("solid", fgColor="F8CBAD")
GREEN = PatternFill("solid", fgColor="C6EFCE")


def places_by_state():
    rows = []
    with bom.Bom() as b:
        for state in STATES:
            fc = bom.get_forecast(b, state)
            for p in sorted(fc.places.values(), key=lambda p: p.name):
                rows.append((state, p.name, fc.district_name(p.district), p.aac))
            print(f"{state}: {sum(1 for r in rows if r[0] == state)} places", file=sys.stderr)
    return rows


def build(rows, out):
    wb = Workbook()

    # --- Places -----------------------------------------------------------
    places = wb.active
    places.title = "Schedule"            # renamed below; Schedule must be the first tab
    sched = places
    places = wb.create_sheet("Places")
    places.append(["State", "BoM forecast place", "BoM district", "BoM code", "Key"])
    for state, name, district, aac in rows:
        places.append([state, name, district, aac, f"{state}|{name}"])
    last = len(rows) + 1
    for cell in places[1]:
        cell.font, cell.fill = BOLD, HEAD_FILL
    for col, width in zip("ABCD", (8, 28, 30, 12)):
        places.column_dimensions[col].width = width
    places.column_dimensions["E"].hidden = True      # lookup key for the Schedule formulas
    places.freeze_panes = "A2"
    places.auto_filter.ref = f"A1:D{last}"

    # --- Schedule ---------------------------------------------------------
    headers = ["Date", "Day", "State", "BoM forecast place", "Walk / notes", "Check", "BoM district"]
    sched.append(headers)
    for cell in sched[1]:
        cell.font, cell.fill = BOLD, HEAD_FILL
    for col, width in zip("ABCDEFG", (12, 6, 8, 28, 40, 18, 30)):
        sched.column_dimensions[col].width = width
    sched.freeze_panes = "A2"

    for r in range(2, ROWS + 2):
        if 3 <= r <= DAYS + 1:
            sched[f"A{r}"] = f'=IF(A{r-1}="","",A{r-1}+1)'
        sched[f"A{r}"].number_format = "dd/mm/yyyy"
        sched[f"A{r}"].alignment = Alignment(horizontal="left")
        sched[f"B{r}"] = f'=IF(A{r}="","",TEXT(A{r},"ddd"))'
        sched[f"F{r}"] = (
            f'=IF(AND(C{r}="",D{r}=""),"",IF(A{r}="","Add a date",IF(C{r}="","Pick a state",'
            f'IF(D{r}="","Pick a place",IF(COUNTIF(Places!$E$2:$E${last},C{r}&"|"&D{r})>0,'
            f'"OK","Not a "&C{r}&" place")))))')
        sched[f"G{r}"] = (
            f'=IF(F{r}="OK",IFERROR(INDEX(Places!$C$2:$C${last},'
            f'MATCH(C{r}&"|"&D{r},Places!$E$2:$E${last},0)),""),"")')
    sched["A2"].fill = START_FILL
    sched["A2"].comment = Comment("Type the first date here (day/month/year). "
                                  "The next 13 days fill in by themselves.", "walkwx")

    end = ROWS + 1
    state_list = DataValidation(type="list", formula1='"' + ",".join(STATES) + '"',
                                allow_blank=True, showErrorMessage=True,
                                errorTitle="State", error="Pick NSW, ACT, TAS, SA or WA.")
    place_list = DataValidation(type="list", formula1=f"Places!$B$2:$B${last}",
                                allow_blank=True, showErrorMessage=False)
    sched.add_data_validation(state_list)
    sched.add_data_validation(place_list)
    state_list.add(f"C2:C{end}")
    place_list.add(f"D2:D{end}")
    sched.conditional_formatting.add(
        f"F2:F{end}", FormulaRule(formula=['F2="OK"'], fill=GREEN))
    sched.conditional_formatting.add(
        f"F2:F{end}", FormulaRule(formula=['AND(F2<>"",F2<>"OK")'], fill=RED))

    # --- How to -----------------------------------------------------------
    how = wb.create_sheet("How to")
    how.column_dimensions["A"].width = 110
    lines = [
        ("walkwx walk schedule", True),
        ("", False),
        ("1. On the Schedule tab, type the first date in the yellow cell (day/month/year).", False),
        ("   The next 13 days fill in by themselves.", False),
        ("2. For each walking day, pick the State, then the BoM forecast place nearest the walk.", False),
        ("   Type a few letters in the place cell to find it quickly. Leave rest days empty.", False),
        ("3. Check should say OK (green). It turns red if the place isn't in that state's list.", False),
        ("   BoM district shows the weather district the forecast and warnings come from.", False),
        ("4. More than 14 days: select the last date and drag it down. Everything else is ready", False),
        (f"   down to row {end}.", False),
        ("", False),
        ("Publish (once): File > Share > Publish to web > Schedule > Comma-separated values (.csv)", False),
        ("> Publish. Put that link in walkwx's config. Anyone with the link can read the sheet,", False),
        ("so keep phone numbers out of it.", False),
        ("Settings: File > Settings > Locale: Australia, so dates read day first.", False),
        ("", False),
        (f"Places: BoM's forecast places as of {date.today():%d %B %Y}. "
         "Rebuild with tools/make_sheet.py if BoM adds or renames places.", False),
    ]
    for text, bold in lines:
        how.append([text])
        if bold:
            how.cell(row=how.max_row, column=1).font = Font(bold=True, size=13)

    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"wrote {out}", file=sys.stderr)


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        Path(__file__).resolve().parents[1] / "sheet" / "walk-schedule.xlsx")
    build(places_by_state(), target)
