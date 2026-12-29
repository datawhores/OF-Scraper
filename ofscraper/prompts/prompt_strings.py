# both names: the keyboard can be a Mac's when the app runs elsewhere
ALT = "Alt/Option"

_WT_NOTE = "(In Windows Terminal, Ctrl+V pastes instead — use Alt+V.)"

CHECKLISTINSTRUCTIONS = f"""\
Selection help (minimum: 1, maximum: 1)
  Select:   END | HOME | PAGEUP | PAGEDOWN | SPACE | ENTER | Shift+Right
  Move:     TAB | Shift+Tab (selects and moves cursor)
  Back:     Esc (no effect at top level)
  {_WT_NOTE}
Press Enter to return"""

_FUZZY_BODY = """\
Selection help (minimum: 1, maximum: all; parentheses show selected count)
  Confirm:          ENTER
  Select:           END | HOME | PAGEUP | PAGEDOWN | Shift+Right
  Select & move:    TAB | Shift+Tab
  Select all/none:  CTRL+A (select all, or clear if all selected)
  Select all:       CTRL+S
  Clear all:        CTRL+D"""

_FUZZY_FOOTER = f"""\
  Back:             Esc (no effect at top level)
  {_WT_NOTE}
Press Enter to return"""

FUZZY_INSTRUCTION = f"{_FUZZY_BODY}\n{_FUZZY_FOOTER}"

MODEL_FUZZY = (
    f"{_FUZZY_BODY}\n"
    f"  Filter/sort:      {ALT}+X | Ctrl+B\n"
    f"{_FUZZY_FOOTER}"
)

SCRAPE_PAID = f"""\
Intended mainly for scraping paid content from deleted/banned models.
This can greatly increase scrape time and isn't needed on every run.
Help: [{ALT}+V] / [Ctrl+V] (Windows Terminal: Alt+V)"""

SINGLE_LINE = f"""\
Input help
  Submit: END | HOME | PAGEUP | PAGEDOWN | SPACE | ENTER | Shift+Right
  Back:   Esc (no effect at top level)
  {_WT_NOTE}
Press Enter to return"""

TEXT_INPUT = f"""\
Text input help
  HIT ENTER to submit text.
  Spaces are kept; HOME and END move the cursor.
  Back: Esc (no effect at top level)
  {_WT_NOTE}
Press Enter to return"""

KEY_BOARD = f"Help: [{ALT}+V] / [Ctrl+V] (Windows Terminal: Alt+V)"

NUMBER = f"Help: [{ALT}+V] / [Ctrl+V] (Windows Terminal: Alt+V)"

MODEL_SELECT = (
    f"Sort/filter: [{ALT}+X] or [Ctrl+B] | Details: [{ALT}+D] | Range: [{ALT}+B]"
)
PRICE_DETAILS = f"Price info: [{ALT}+D]"
FILTER_DETAILS = f"Current filters/sorting: [{ALT}+D]"
LIST_PROMPT_INFO = (
    "Lists are case-insensitive; separate with commas or newlines.\n"
    "Leave empty to use defaults."
)

SORT_DETAILS = f"Current sorting: [{ALT}+D]"

MULTI_LINE = f"""\
Multiline editing help
  Submit: END+ENTER | HOME+ENTER | PAGEUP+ENTER | PAGEDOWN+ENTER | SPACE+ENTER
  Back:   Esc (no effect at top level)
  {_WT_NOTE}
Press Enter to return"""

SELECT_HINT = "TAB: SELECT ||| CTRL+A: SELECT ALL ||| ENTER: CONTINUE"
SUBMIT_HINT = "SPACE, THEN ENTER: SUBMIT ||| ENTER: NEW LINE"

AUTH_MULTI = f"""\
Auth editing help
  Submit when done: END+ENTER | HOME+ENTER | PAGEUP+ENTER | PAGEDOWN+ENTER | SPACE+ENTER
  Back: Esc (no effect at top level)
  {_WT_NOTE}
Press Enter to return"""

CONFIG_MULTI = f"""\
Config editing help
  Submit when done: END+ENTER | HOME+ENTER | PAGEUP+ENTER | PAGEDOWN+ENTER | SPACE+ENTER
  Back: Esc (no effect at top level)
  {_WT_NOTE}
Press Enter to return"""

CONFIG_MENU = f"Section help: [{ALT}+X]"
