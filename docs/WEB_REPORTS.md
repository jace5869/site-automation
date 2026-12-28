# The report website

Every report job ([EMAIL_REPORTS.md](EMAIL_REPORTS.md), "Which jobs email") can also write its report as a
**web page**: the same report as the email, in the **atlas** look - made for a browser, light and dark ("The look", below) - with your logo. Each run gets its own page,
each template a `latest.html` that is always its newest run, and an `index.html` shows every report at a glance:
which runs need a look, each report's findings and its last runs, with a tab per area (VMware, Linux, Windows...). Older runs' pages are deleted. The report's data is written as JSON beside each page, so a web developer can build their own site
on it.

It works **without email**: set `report_web_dest` and leave `report_email_to` empty. With both set, the email
links to its page at the top and the bottom (**Open the full report**, 1.76.2); the text email has *Full report:*
and the address as its first line and its last.

Each report job writes its own pages. When some report templates run in an execution environment that cannot reach
the web server (a Windows server needs WinRM, and with NTLM blocked Kerberos, in the execution environment), let
**the copy job** write them instead: one template, in the execution environment your Windows jobs use, writes every
report job's pages ("The copy job", below).

The job prints the page's address, and keeps it as the job artifact `site_report_url`:

```
TASK [site_email : Email | the report's address]
ok: [localhost] => {
    "msg": "Report: https://reports.yoursite.mil/linux-certificate-trust-report/2026-10-23_0605_job-907.html"
}
```

## The look

The website has its own look, **atlas** (`report_web_theme: atlas`, the default) - or **brief** (0.92.0) or **ops**
(1.69.0), below; the emails keep theirs (`report_email_theme`: standard, command, portal or glass -
[EMAIL_REPORTS.md](EMAIL_REPORTS.md), "The look"). Atlas, brief and ops use what a browser draws and a mail program
does not, so none of them is ever an email's look:

Since 0.53.0:

- **Wide, and easy to read.** The page uses up to 1760 px, with side margins that grow with the window. Tables use
  all of it, while words stay at a length you can read (about 80 to 90 characters a line).
- **Columns sized by what they hold.** Each column is sized from its values:
  - **numbers:** right-aligned, every digit the same width (`1,200` lines up with `37`);
  - **short values** (hosts, dates, ids up to 24 characters): kept whole while the table fits (below);
  - **ids like `V-257800 (RHEL-09-412035)`:** broken at a space only, not at a hyphen, while the table fits;
  - **titles and findings:** given room to wrap;
  - **paths, addresses and hashes:** shown in a fixed-width font and broken after a `/` or `\`. A long path never runs
    off the edge, and nothing is added to what you copy.
  - **A table wider than its card fits anyway (1.21.0).** Nothing is cut off and no column is hidden. The page's
    script takes these steps, one at a time, only while the table still does not fit:
    1. Short values and long status chips wrap at their spaces and hyphens; long columns get smaller minimum widths.
    2. Cells get tighter, headings wrap at their spaces, and a word of over 12 characters in a text column (a long
       name inside a sentence) may break inside. A shorter word, and any word of a short value or a status chip, never
       does. A text column keeps 10 characters.
    3. Numbers wrap at their spaces (`12,050.0` / `GB`), never inside their digits; the table's type and its chips get
       smaller.
    4. Before the last step, the section rail is put away for this page, so the tables get its room. The rail's button
       brings it back; this is not kept for the next page. Then long chips get narrower (3 to 4 lines) and cells
       tighter.

    At every step these stay whole: a date, a time, an IP address (`2026-10-20`, `18:14`, `192.0.2.45`,
    `192.0.2.0/24`; a date and its time may sit on two lines), a number (`16,210`, `6338`, `59%`), a status chip of up
    to 12 characters (`3 of 4`) and every word of a heading. A longer chip wraps to 2 or 3 lines, not one word a line. A date inside a file name or a command
    (`app.2026-10-20.log`) is part of that name and may break with it.

    Whole values come first: a table that does not fit with them whole after the last step goes back one step, breaks no
    text word inside (a path or a command still breaks where it must), and scrolls sideways inside its card, with a
    shadow at the edge. The page itself never scrolls sideways. Which tables do that depends on the browser, the width
    and how long the values are: in the tests, with the rail put away, a few of the widest (ONTAP hardware's
    controllers, VM health's hosts, VM capacity's clusters) at 1280 px and, in Firefox, at 1366 px; with the rail
    brought back by its button, at some wider widths too. Without the script (a blocked script), a
    wide table keeps its normal widths and scrolls inside its card.
  - **Quick on big tables.** Each table remembers its card's width and its step: opening or closing a section, a
    filter or the search fits nothing again unless a card's width changed. A table of over 400 rows finds its step on
    its first 300 rows and checks once with all of them.
  - **On a phone** each row is a card: each value beside its column's name, in one piece; a long value with no space
    (a hash, a path) breaks inside its card.
- **A bar at the top that stays:**
  - the report's sections, with the one you are reading marked, and each table's row count;
  - **Compact / Comfortable** rows;
  - **Light / Auto / Dark**, which follows the reader's own setting on Auto;
  - **Print**.
  - The rows and light/dark choices are kept in that browser, for every page of the website.
  - The two switches work even where the page's script is blocked (a web server whose Content-Security-Policy allows
    no inline script - common on a hardened IIS or nginx); the choice is then for that page only. Print needs the
    script, so it is not shown then.
- **Headings that stay at the top** of a long table while you scroll it, rows striped, and the row under the
  pointer marked.
- **Status chips with icons and their word**, never colour alone: a check mark for OK, ! for a warning, x for
  critical, a down arrow for **Low** (1.56.0: worth knowing, nothing to do now - plum, between warning and info).
  - **Where they appear:** the tables' Severity and Status columns, a cell that says PASSED or FAILED, the sections' and
    the cards' status, and a coloured edge on the header and on each tile that needs a look.
  - **Contrast:** every text colour is at least 4.5:1 against what it is on, in light and in dark (most over 7:1).
- **Squares** (1.61.0, patch age): one square per host in one blue, the darker the more days, with a legend; hover a
  square for its host and value. The tables below have the same numbers.
- **The certificate timeline** (1.64.0, the certificate reports): the next `cert_timeline_days` (120) on one axis, a row
  per system, a mark at each expiry date with its level's icon, the bands Critical / Warning / Low / OK named above the
  axis. Hover a mark, or Tab to it, for the certificate. The list below it has every name. The other looks show the
  list without the timeline.
- **The outage time line** (1.66.0, the VM outage watch's review): four lanes - vCenter alarms, host events, ServiceNow,
  ACT - on one time axis, a mark per event with its level's icon, a band while a host was down. Hover a mark, or Tab
  to it, for the event. The events table below it is the source and has every row. The other looks show the table
  without the chart. [VM_OUTAGE_WATCH.md](VM_OUTAGE_WATCH.md#review-an-outage-the-time-line)
- **Start here cards** with a **Copy** button for their command. The health check's healthy hosts each get a check
  mark, under *Every check passed* and the checks run.
- **Copy** on every number tile (its line: *Completed: 3 (resolved or closed)*) and a split **Copy ▾** control (1.140.0: **Copy both** default, **Copy text**, **Copy picture**) on every standard section, every server row in report-by-server lists, and **Copy all shown** beside **Expand all** across the web looks (`atlas`, `brief`, `ops`):
  - **One server** copies its status, then all findings worst-first (each with its one-line *What to do*), then `Full report: <url>`.
  - **Row selection & Copy selected / Copy all shown:** every server row in report-by-server lists includes a checkbox (click or **Space** to toggle, **Shift+click** for a range), a live **`n selected`** count, **Clear**, and visible keyboard/click cues. With rows ticked, the button reads **Copy selected** (text / picture / both, same format and caps); with nothing ticked, it reads **Copy all shown** and copies only the rows the current filter/search shows: summary counts line, all **Critical** and **Not reached** servers, up to 10 **Warning** servers (`• ... n more`), OK servers counted only (`n servers OK`, never listed), and `Full report: <url>`, plus a compact ~700 px Teams picture card that stays bounded and readable at 50 servers.
  - **Standard sections** copy the section's visible content (lines, filtered/sorted table, cards, or chart) together with an embedded PNG snapshot in the `text/html` clipboard and plain text in `text/plain`.
  - Over HTTPS, **Copy both** pastes both text and the inline picture into Word, Outlook, or Teams and shows four states: **Copying…**, **Copied**, **Text only** (with why, e.g. unsupported browser, plain HTTP, or canvas blocked), and **Copy failed** (with why, e.g. clipboard permission denied or no `ClipboardItem`), alongside automatic **Save picture** and **Select text** fallback buttons. Over plain HTTP or from a saved `file://` copy, **Copy text** falls back cleanly when allowed and **Copy picture** / **Copy both** surface **Save picture** + **Select text** with a clear HTTPS explanation. Large HTML table copies cap at 500 rows (5,000 rows plain text) with a truncation notice directing to CSV export. Command/code copy blocks stay unchanged (raw command only), and email report templates are unchanged.
- Sections that fold, tables that sort when a heading is clicked and, past 8 rows, a box to filter them. On a phone,
  a table's rows become small cards, each value under its column's name.
  - Sorting (1.20.0): numbers as numbers (`1,234`, `4.5 %`, `-7`); IP addresses by their four parts (`192.0.2.5`
    before `192.0.2.45`); versions and names with a number in them in order (`8.0.2` before `8.0.10`, `vmx-9` before
    `vmx-21`, `host2` before `host10`). Numbers come before text. Empty cells and a lone dash (`-`, how a report
    writes a missing value) go last, either way.
  - A click anywhere in the heading's cell sorts. A first click on a column whose values are already in order, as the
    rows stand (the VM tables come sorted by VM), sorts it the other way, so the click always shows.
  - The arrows and the hand pointer appear only once the script runs: without it the headings are plain.
- **The index page** in the atlas colours, with the same switch ("The index page", below).
- **Printed:** white, landscape, every section open, each table's headings repeated on every page.
- **One file per page:** no fonts or scripts from elsewhere (system fonts: Segoe UI and Cascadia Mono on Windows), so
  a page opens from a share too. The page's script is in it, and since 0.63.0 also in **`site-report.js`** at the top
  of the website (below).

Since 0.63.0:

- **A rail of the sections** beside the report on a wide screen (1200 px and up; on a narrower one, the bar's list of
  them, with the switches and Print as icons beside the search): each section with its status dot and row count, the
  one you are reading marked, *Top* to go back up.
  - **Put it away** (since 0.66.0): the **«** button at the top of the rail folds it to a narrow strip, so a wide
    table (the STIG recheck's, say) gets the whole width; the bar lists the sections again. **»** brings the rail
    back. It works without the script too; with it, this browser keeps the choice for the next report.
- **Search** in the bar, for the whole report: type a word, a host or an id and only the rows, lines and cards that
  have it stay, in every section; a section without any is put away (all of it stays when its title has the word).
  The rail shows how many each section has, the bar how many in all, and the words are marked where the browser can
  (Chrome and Edge 105 and newer). **/** or **Ctrl+K** goes to the box, **Enter** to the first section with a match,
  **Esc** clears it. The table's own filter box (past 8 rows) still works, with the search or alone.
- **Columns** above each table: tick the columns to see, *Show all* to have them back. It works without the script
  too, and what you take off is left out of Print, Copy and CSV as well. Your choice is kept in your browser (1.11.0)
  for every table with the same columns - on this page, and the next report's - and a report may start some hidden
  (the VM inventory's `vm_inventory_hidden_columns`). A column with a short header (`Enc`) shows its full name when you
  point at it, in the Columns menu and on a phone's cards.
  The wide hardware and capacity tables (ONTAP Controllers, UCS Servers, VM capacity, ESXi hosts, VM health Hosts and Clusters) start with their least-used columns hidden, so the main ones fit the card at 1280 px.
  Tick them in Columns to see them (Print, Copy and CSV follow what is shown); the workbook keeps every column.
- **Lists to choose from** (1.67.0) above a table that has them, next to the filter box: choose a host, a program ... and
  only the rows that have it stay. They work together with the box, and with sort, Columns and CSV. The fapolicyd denials
  report has a **Host** and a **Program** list.
- **A section can stay out of the rail** (`rail: false`) and start closed (`collapsed: true`): each host's ACT answer
  in the denials report is one, so the rail lists the sections and not every host.
- **CSV** above each table: the table **as shown** - its columns, the rows the search and the filter leave, in the order
  sorted - as a `.csv` file named after the report and the section, that opens in Excel (accents and all: it starts
  with a byte order mark). A value that Excel would read as a formula (`=`, `+`, `-` or `@` at its start, and not a
  number) gets a `'` before it, so a host name or log line can never run as one.
- **Copy beside every command** in a table (the *Look further*, *Command*, *Hint* and *Next step* columns), as on the
  Start here cards: it copies the command alone. Where the script is blocked, a click on a command selects all of it
  (then Ctrl+C).
- **`site-report.js`**: the job writes the pages' script beside the index too (into `report_web_dest`'s top folder,
  only when it changed - by the same login, the same way as the pages) and each page loads it from there. A web
  server whose Content-Security-Policy allows no inline script but scripts from the site itself (`script-src 'self'`,
  the usual hardening) runs it, so sorting, filtering, the search, CSV, Copy and Print work there now. The page
  still carries the script too, for a page saved or copied by itself; it runs once. The ticket insights pages have a
  script of their own: written the same way as **`site-insights.js`** (0.88.0), loaded by those pages only; the index
  never loads it.

**Where the page's script is blocked.**

| What you see | Why, and what to do |
|---|---|
| Everything works | The script ran - from `site-report.js` or from the page |
| No search box, no CSV, no Copy buttons, no sort arrows on the headings; the rail, Columns and Light / Auto / Dark work | No script runs on the site at all (`script-src 'none'`, or `site-report.js` not there yet: the next report run writes it). F12 > Console says which: *Loading the script ... violates the following Content Security Policy directive* - allow scripts from the site itself on the report site only: `script-src 'self'` |
| F12 > Console: *Executing inline script violates ... 'script-src 'self''* (twice) and everything works | Expected: the copy of the script in the page was blocked and `site-report.js` ran instead. Nothing to do |
| A click on a heading does nothing; F12 > Console: *This document requires 'TrustedHTML' assignment* | The site's policy has Trusted Types (`require-trusted-types-for 'script'`) and its `site-report.js` is older than 1.20.0. From 1.20.0 the script writes no HTML, so it sorts under that policy. The next report run writes the new `site-report.js`, and every page uses it, older pages too. The ticket insights pages' own `site-insights.js` still writes HTML for its chart tips and its sort arrows: under this policy those two fail there |

To see the policy the site sends (on any Linux box that reaches it; the site's own address in place of the example):

```bash
curl -skI --noproxy '*' https://reports.yoursite.mil/index.html | grep -i content-security
```

On Windows: F12 > Network > the page > Response Headers > `Content-Security-Policy`.

**Where the design comes from** - the guidance it follows, for anyone who wants to change it:

| Source | What it gave the look |
|---|---|
| [U.S. Web Design System - Table](https://designsystem.digital.gov/components/table/) | Headings that stay at the top, striped rows for dense data, rows as cards on a narrow screen |
| [U.S. Web Design System - Typography](https://designsystem.digital.gov/components/typography/) | Lines of 45 to 90 characters, line height of at least 1.5 for text |
| [GitHub Primer - DataTable guidelines](https://primer.style/product/components/data-table/guidelines/) | Columns that grow within limits; wrapping preferred over cutting text off; numbers right-aligned in tabular figures; density steps |
| [IBM Carbon - Data table](https://carbondesignsystem.com/components/data-table/usage/) | Row heights (the Compact and Comfortable steps); zebra stripes for reading across |
| [IBM Carbon - Status indicators](https://carbondesignsystem.com/patterns/status-indicator-pattern/) | Status shown with colour, shape and word together, so it still reads in grey |
| [GOV.UK Design System - Table](https://design-system.service.gov.uk/components/table/) | Numbers aligned right; headings marked as column headings |
| [Nielsen Norman Group - Data tables](https://www.nngroup.com/articles/data-tables/) | Frozen headings; a readable identifier first; row highlighting to keep your place |
| [WCAG 2.2 - Use of colour](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color.html), [Non-text contrast](https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html) | Never colour alone; 4.5:1 for text, 3:1 for icons and borders |
| [MDN - overflow-wrap](https://developer.mozilla.org/en-US/docs/Web/CSS/overflow-wrap), [text-wrap](https://developer.mozilla.org/en-US/docs/Web/CSS/text-wrap), [font-variant-numeric](https://developer.mozilla.org/en-US/docs/Web/CSS/font-variant-numeric), [position: sticky](https://developer.mozilla.org/en-US/docs/Web/CSS/position), [Printing](https://developer.mozilla.org/en-US/docs/Web/CSS/Guides/Media_queries/Printing) | How long paths break without widening a table, balanced headings, aligned digits, the headings that stay, the printed page |

Everything it uses works in Microsoft Edge and Chrome 2024 or later. An older Edge draws the page the same, without
the balanced headings.

### Hover and trend lines (1.57.0)

Hover and trend lines need the atlas or brief look (`report_web_theme`); the email looks show the same numbers in tables.

- **A tip on hover.** A tile, a chip or a bar that has more to say shows it in a small box: on hover, on keyboard focus
  (Tab) and on a tap. Esc, a tap elsewhere or scrolling closes it. A tip never holds anything the page does not show
  elsewhere.
- **Trend lines.** The VMware capacity report's runway board and the Trend columns (ONTAP capacity, the STIG scorecard,
  patch age) draw a history as a thin line, the last value marked. Move the mouse along it, or Tab to it and use the
  arrow keys: a guide and a dot follow, and the tip says the day and the value. The tables keep their numbers.
- **It works under a strict policy.** All of it is in `site-report.js`, the page's own script file (no inline script), so
  a web server with `Content-Security-Policy: script-src 'self'` runs it. Without the script the page reads the same: the
  lines are still drawn, and the tables have every value.

### The head of a report (1.82.0)

Every report's head, on the website in all three looks and in the email, is the same four things. The title is the report's
name alone ("VMware health", never "VMware health report: 5 critical, 7 warning(s) - 2 datacenter(s), ..."). Under it:

- **The counts**, a chip each with its icon and its words (never colour alone), the worst first: 2 to 4, never a 0 unless
  everything is 0, plural words (no "(s)"). In the email they are one plain line.
- **The scope**, one muted line: what was read, how many, when - what the old title and subtitle said besides the counts.
  Only the subtitle's first clause is kept, 80 characters at most; the rest (how it was read, the commands) is the
  report's method line at the end of the page (`head_method` sets it).
- **The subject** of the email (after `report_email_subject_prefix` and the banner): the name and the top counts, 60 characters at most.

The head is worked out from the title and subtitle a report already has (`plugins/module_utils/report_head.py`), so no
playbook changes. A report that knows better sets `head_name`, `head_counts` (`[[5, "critical", "critical"]]`),
`head_scope` (a list of lines) or `head_subject` in its document, and that one is used. The browser tab and the
report website's index carry the subject.

### The brief look (0.92.0; calm and soft since 0.94.0)

`report_web_theme: brief` draws the same pages read like a morning brief. Everything above stays - the bar, the rail,
search, Columns, CSV, Copy, the switches, Print, the cards on a phone, `site-report.js` (both looks share it) - and
the page is laid out to answer *what is wrong and what do I run* first, calmly - type at a reading size, nothing
poster-sized:

- **The verdict as a chip** at the top, with its icon: *All good*, *Needs attention* or *Action required*, then the
  report's title as the page's heading. A report that only informs (an inventory, status *For information*) leads
  with its title and its status chip.
- **The key figures as one ruled strip** of numbers, not a row of boxes; a figure that needs a look has its colour,
  its icon and a coloured rule above it.
- **Start here as numbered steps** (01, 02, ...) on a tinted band, each with its command and Copy.
- **The sections under a rule** rather than in a box, so the tables get the width.
- **Percentages as bars.** A column whose every value is a percentage (`87%`) gets a small bar beside each number;
  where the report marks that cell (the disk report's *Used* past 85 or 90%, say) the bar and the number take its
  colour and icon, never colour alone. Sorting, CSV and Copy use the number.
- **The index page** in the brief colours ("The index page", below).
- **The logo larger:** the site's logo (`report_logo_file`) up to 60 px tall on the index, 52 px on the report pages
  and ticket insights, 44 px on a phone - drawn from your own file, sized by the page.
- **The ticket insights pages** (they draw their own page) take the brief colours and type, their figures as one
  strip, and *Keeping up* or *Falling behind* as a chip at the top with the period's numbers.
- **Colour and type.** Light: a paper white with an ink near-black. Dark (0.94.0): soft neutral greys - the page
  #121212, cards a step lighter, text #e0e0e0 and #a3a3a3 - with the status colours desaturated so nothing glows.
  Both soft (0.94.0): the cards and lists translucent over a faint glow (a light blur behind them where the browser
  has it, solid where it does not), hairline borders, chips tinted with their colour, the run squares and bars
  quieter; the table headers and the tables stay solid. Never pure black or white; every text colour 4.5:1 or better
  on every surface it is drawn on, the translucent layers counted (tests/test_report_history.py checks it). The
  system's own fonts: Segoe UI Variable (Display for the headings, Text for the rest) and Cascadia Mono on Windows -
  nothing loaded from elsewhere.
- **Motion only to say where to look:** the header and the figures fade in once when the page opens. Never with the
  reader's *reduce motion* setting, never in print.

A page drawn before 0.92.0 keeps its look; the next run of each report draws its page in the new one (the index on the
next run of any report, the cards' first step as each report runs again). `report_web_theme: atlas` goes back.

### The ops look (1.69.0)

`report_web_theme: ops` draws the same pages as an operations console. It is opt-in: the default stays atlas, and the
emails and the workbook do not change. Everything in the atlas look stays - the bar, search, Columns, CSV, Copy, the
switches (Light / Auto / Dark, row height), Print, sorting and filtering, the fit steps, `site-report.js`. What
changes is how the page is laid out:

- **A header card.** What the report found, in one bold line (the report's title), its status as a small chip
  (*CRITICAL*, *WARNING*, *HEALTHY*, *NOT RATED*), one short line of what to do. On the right: one big number - the
  first key figure that is Critical, else Warning, else the first number - and its name. Under it, a thin strip
  with the report's second line and **SHOW**: the job, who ran it, when, and the last runs.
- **Status tiles**: a dot and the figure's name in small capitals, the number large, one line of what it means (its
  note, or *Critical - needs action*). The row is set by how many there are, so no tile is left alone on a row: 5 in
  one row, 6 as 3 + 3, 7 or 8 as 4 + 4, 9 or 10 as 5 + 5; two to a row at 800 px. Their names, numbers and lines stay
  on the same lines however a name wraps. The STIG scorecard keeps its CAT I, CAT II and CAT III tiles, each dot in its
  CAT colour.
- **Start here as up to three ranked cards** - *01 Up next*, *02*, *03* - each with its title, one sentence and two
  links: **Open item** (the section that has it) and **View details** (the host, the command with Copy). More steps:
  *Every step* shows the rest. A report with findings that gives no Start here cards of its own (the STIG scorecard,
  the AD and VM health reports) gets them from its own rows: its worst rows, Critical before Warning, in the order the
  report lists them - on the STIG scorecard its CAT I rules first, then CAT II, by hosts open. Each card: the row's
  name, the section it is in, one line (the values that are Critical or Warning - *RID pool left: 1.3%* - else its
  longest value, the rule's title), **Open item** (that row, marked) and **View details** (the row's other values).
- **The sections as cards**: the status chip at the top left, the row count at the top right, the title, then the
  content - a table, a bar list (a section of two columns whose second is numbers: the label, a violet bar, the
  number), or number cards. At the bottom: where it came from and when (the job template and the run time), a site
  portal button where the section has one (solid light blue), and **Explore**: the section's filter, Columns and CSV,
  and its whole text when it is longer than two lines.
- **The sections' rail stays in view** (1200 px and wider; the user's rule for every side index): it sits under the
  bar at the top and stays there as you scroll - as tall as the screen under the bar, with its own scroll, so a
  section is always one click away. Its two groups fold (*Needs attention*: the Critical and Warning sections; then
  *Everything else*). Its button puts the whole rail away and brings it back; the choice is kept in this browser. A
  section you pick lands just under the bar. Narrower than 1200 px, the bar's list of sections (it stays at the top).
- **The AD replication matrix** (the AD health and replication reports) is drawn as in atlas: the same cells, ages,
  icons, legend and hover tip, in the ops colours.
- **Short sections side by side**: a list, a bar list or a small table (4 columns at most, about 56 characters wide)
  sits in a row of cards - 2 or 3 to a row at 1280 px, one at 800 px. A wide table takes the whole row. The order of
  the sections never changes.
- **Colour.** Dark: the page deep navy (#0f1626), cards a step lighter (#141d30), 1 px edges (#24304a). Light: the page
  a pale grey-lavender (#eef0f6), white cards, edges #dde1ea, navy text (#14213d). Links and the primary button light
  blue. The bars violet: the first share #6d28d9 (dark #7d3df3), the second #9f7aea (dark #9780e7) - a percentage
  column draws its share in the first and the rest in the second. The pair is checked with the dataviz palette
  validator against the card in light and in dark (every check passes). Status colours (red, amber, green, grey) are
  for status only, always with their word or icon. Every text colour is 4.5:1 or better on the card and the page.
- **Type**: the system's own fonts (Segoe UI Variable on Windows), the small labels - section chips, tile names, table
  headings - upper case and letter-spaced in a mono face (Cascadia Mono), the numbers large with every digit the same
  width. Nothing is loaded from elsewhere.
- **The index page** in the ops colours ("The index page", below).
- **The ticket insights pages** (they draw their own page) take the ops colours and its small labels.
- SHOW, View details, Every step, Explore, the rail's groups and its button, and the tabs are HTML and CSS: they work
  without the page's script (it keeps the rail's choice for the next page).

To set up:

```yaml
# playbooks/group_vars/all.yml
report_web_theme: ops                        # the report website only; the default is atlas
```

The next run of each report draws its page in the ops look (the index on the next run of any report).
`report_web_theme: atlas` goes back. Checked at 1280 and 800 px wide, light and dark; no phone layout of its own (a
phone gets the page as at 800 px, its tables as in atlas).

### The dashboard: the first screen (1.71.0; all web looks since 1.139.0)

A report can open with a dashboard in `atlas`, `brief` and `ops`: everything at a glance on the first screen, the full detail one
click down. The STIG scorecard is the first report with one. The dashboard is the report's **At a glance** section:
its heading, its place in the rail and its link stay, and its short lines stay under the dashboard. The tile row and
Start here give way to it. The emails and the workbook do not change.

The STIG scorecard's dashboard, at 1280 px:

| Part | What it shows |
|---|---|
| The filter row | **Collection**, **Platform**, **CAT** and **Host** (a part of a host's name). On the right: when STIG Manager was read, the assets (for the filters chosen: *3 of 13 assets*), the run it is compared with, and **Details** (the sections below). |
| The tiles | **CORA risk**: a ring, the rating and its word, the change since last week in points (over the collections both runs have the counts of: a new collection counts in the score, not in the change), and what *Low* needs. **CAT I open**, **CAT II open**, **CAT III open**: each with its change since last week. **This week**: closed and opened. **Fixed on host, still open** when there are scans. |
| Open by collection | A bar for each collection, its CAT I, CAT II and CAT III stacked, the numbers beside it. A name opens its row in *By collection*. **Explore** goes to that section. |
| Open findings, N weeks | All open findings and CAT I, one point a week, on one axis, each line's last value at its end. A week with no run, or before a collection was there, is a gap. A platform with nothing open in a week it was counted is a 0. Hover (or the arrow keys) shows a week's numbers. **Table** shows them as a table. |
| Fix these first | The rules with the biggest weight (hosts open times 10, 4 or 1): rule, CAT, what it checks, hosts, weight. A rule opens its row in *Findings*, opened to its check, fix text and hosts. **All N** goes to *Findings*. |
| Worst hosts | The hosts with the biggest weight, their CAT I, II and III. A host opens its row in *Hosts*. **All N** goes to *Hosts*. |

**The filters drive every panel**: a collection, a platform, a CAT or a host changes the tiles, the bars, the line and
both lists, and the rows of the sections below. A part that cannot follow a filter says so in a short grey line:

- the weekly line keeps no host list (*Not by host*);
- CORA counts every CAT;
- a tile of another CAT shows a dash.

The numbers are the report's own: with no filter, the tiles are the same as the email's.

The trend has 12 weeks (`stigman_scorecard_weeks`, 12 since 1.71.0).

Without the page's script (a site whose policy blocks it), the dashboard shows every collection and the filters are
not shown. Checked at 1280 and 800 px (one panel per row), light and dark.

The CAT colours: light #e34948, #eda100, #6250d6; dark #d63d55, #c98500, #9085e9. Both are checked with the dataviz
palette validator on the card. In light, the CAT II amber is under 3:1 on white, so every bar has its numbers written
beside it, a legend and a table.

For a report's own dashboard (developers):

- `plugins/filter/report_dash_filters.py` builds it: `dash_fact`, `dash_tiles`, `dash_bars`, `dash_series`,
  `dash_top`, `dash_view` and `dash_finish`.
- `roles/site_email/templates/report_dash.html.j2` and `report_dash.css.j2` draw it.
- The `[data-dash]` block of `site-report.js` draws it again when a filter changes.

`report_web_theme: portal` (or standard, command, glass) gives the website an email's look again, as before 0.43.0;
the index page is then in the portal look.

```yaml
# playbooks/group_vars/all.yml
report_email_theme: command                  # the emails: standard, command, portal or glass
report_web_theme: atlas                      # the website (the default; brief, ops, or an email look)
report_logo_file: files/report_logo.png      # both
```

## Teams (1.86.0)

A health report's page (Linux and Windows health checks, and every report made from host findings) can show each
team its own part. The email does not change.

**What a team sees:**

- **A team picker** at the top: *Everyone*, each team, and *Unassigned*, each with its number of hosts. On a narrow
  screen, and with more than 7 teams, it is a list. The browser remembers the choice for every health report.
- **The team's view**, in place of *Start here*:
  - tiles: its hosts, how many are healthy (a ring), its critical and warning findings with the change since the
    last run (*2 fewer than last run*);
  - *What to do first*: its three worst findings, each with its command and a Copy button;
  - *Findings by severity, per team*: every team's bar, this team's in front;
  - *The last 5 runs*: critical and warning per run. Runs from before `report_teams` was set have no team numbers,
    and the chart says so.
- **The findings table**: the team's rows. The other teams' rows are folded behind one button,
  *Show the other teams' findings (N)*. Chips above the table show one severity at a time.

**Set it up** in `all.yml` (AAP's inventory Variables), never in the repository:

1. Name each team and how its hosts are found, in order:

   ```yaml
   report_teams:
     TEAM-A: [group:linux_web, group:linux_db]
     TEAM-B: ['host:app*.corp.example.mil', 'inventory:SITEA Windows']
     TEAM-C: [group:network]
   ```

   - `group:<name>`: the host is in that inventory group (the exact name). A bare word is a group too.
   - `host:<pattern>`: the host's name matches (`*` and `?`, any case). A pattern without a dot matches the short
     name too: `app*` matches `app01.corp.example.mil`.
   - `inventory:<name>`: the job runs on that AAP inventory.
2. Run the health check. Success: the page opens with the team picker, and the job output has no
   *report_teams - what to look at* task.

**How hosts are placed:**

- A host belongs to every team that matches it, in the setting's order. The first is its owner: *Everyone*'s
  numbers count each finding once.
- A host no team matches is in *Unassigned* (`report_team_other`). It is always shown with its count, so gaps show.
- The teams are worked out when the job runs, where the groups are known, and written into the page: the page needs
  no AAP call and works offline. The job's data carries them too: `site_health`'s and each `site_findings` entry's
  `teams` (the site portal and later workflow steps can read them).
- A setting the job cannot read never fails it. The job says what to fix: a part it cannot read, a team that matches
  no host of this run, a `group:` that is not in the inventory.
- A team's name is its words with single spaces. Two teams of one name (any case), or a team named as
  `report_team_other`: the first only, and the job says which was left out (rename it).
- `report_teams: {}` (the default): no teams, every page as before.

The ticket insights' pages have their own teams: the assignment groups. Chips over *At a glance* link to each group's
page, and the one last chosen is offered as *Your team* on the other pages.

## Server-first view (1.139.0)

**On by default on the report website (`atlas`, `brief`, `ops`, and `glass`).** Report pages lead with *At a glance* tiles on top and a server-first layout (or host rollup / chrome-only wrapper where the report is not server-keyed). Emails and Excel workbooks do not change.

To restore the byte-identical pre-1.139.0 layout in `playbooks/group_vars/all.yml` (or on one template's Variables):

```yaml
report_servers_view: false               # true (default since 1.139.0 step 16)
```

The default lives in `roles/site_findings/defaults/main.yml` and `roles/site_email/defaults/main.yml`.

**What each report family shows when enabled:**

- **Health checks, STIG drift, fapolicyd, Active Directory, and STIG Manager health**:
  - **At a glance** tiles strictly on top (above SolarWinds `first: true` sections and *Start here*), with hot critical/warning highlights and per-server coverage meters. When zero hosts report, tiles show *N not checked* with no zero counts.
  - **Servers**, worst first: server name (with IP, checklist pills on multi-checklist STIG hosts, or DC label), status chip (icon and word - never colour alone), counts for *Crit*, *Warn*, *Low* and *Info* (`low` keeps its own column and never turns a host amber; not-reached/unchecked hosts stay `unknown`), worst finding, and checked time (in `report_time_zone`, or UTC when unset).
  - **Click any server row** to open its findings in place: severity chip, summary, evidence, *What to do* prose (`fix`, NEVER given a Copy button), read-only check command (`hint`, with the Copy button), and Site portal action buttons. Capped hosts show an *and N more not listed* pill and detail note. STIG hosts open to per-rule `drift`/`new`/`disagree`/`fixed_open` cards with DISA check commands and fix text. AD folds DC-scoped findings (including `low`) under their lower-case inventory host and puts non-DC objects into *Domain & forest objects*.
- **Software inventory and SolarWinds (`sw_inventory`, `solarwinds_report`)**: list-only server view (no severity count columns; *Read* / *Not read* / *Not certain* / *Changed* chips). Skipped hosts note *N left out on purpose*; uncertain SolarWinds matches show *Not certain* (`unknown`, never green) and are kept out of matched counts.
- **Certificates (`cert_report`, `win_cert_report`, `net_certs`, `vmware_cert_report`)**: host rollup on top (*N certificates, worst D days*); clicking a host filters the certificate table below.
- **ONTAP and Cisco UCS**: chrome only — native cluster/volume/SVM and domain/chassis/blade/fault tables stay untouched, wrapped with *At a glance* tiles on top, unified search, severity chips, Expand/Collapse all, and sidebar counts/select.
- **Controls & no-script fallback**: search filter, severity chips, **Expand all / Collapse all**, **CSV**, sidebar section counts, and a narrow-screen jump `<select>` (`<= 900 px`). With scripts blocked, every server's findings remain openable by hand (`<details>`).

## Motion (1.86.0)

The report website's pages (atlas, brief and ops, and the ticket insights) move a little to show what changed and
where to look:

- the tiles' numbers count up;
- cards and sections come in as they scroll into view;
- chart lines draw in and bars grow;
- a line chart gets a crosshair;
- rows that a filter brings back fade in;
- once the top has scrolled away, a slim bar under the page's bar keeps the title, the status and the first tiles
  (wide screens).

`report_motion` sets it for every page:

| `report_motion` | What moves |
|---|---|
| `auto` (default) | all of it, unless the viewer's system asks for less motion |
| `always` | all of it, even then |
| `off` | nothing; the slim bar and the team picker still work |

Print is always still. Nothing comes from outside the page, and there is no inline script: a strict
Content-Security-Policy and an offline network are fine.

## The Christmas theme (1.115.0)

A festive look for the season, in 16-bit pixel art: a string of lights at the bottom of the bar that twinkle, a small tree
after the site's name, a red-and-green stripe under the active tab, and a few snowflakes in the page's side margins. Now and
then Santa's sleigh - two reindeer and Rudolph in front - flies along the string of lights, and a small snowman stands after
the report's title (not on the index, where the tree is). It is
on the atlas, brief and ops pages and their index (the email looks on the website - standard, command, portal, glass - and
the ticket insights pages have no decor). The Site portal follows the same setting.

Turn it on in your settings:

```yaml
report_theme_season: auto        # none (default) | christmas | auto (Dec 1 to Jan 6)
```

| Setting | Default | What it does |
|---|---|---|
| `report_theme_season` | `none` | `none`: off, the pages as always. `christmas`: on. `auto`: on from Dec 1 to Jan 6, by the day in `report_time_zone` |
| `report_theme_season_style` | `16bit` | `16bit` (shaded sprites) or `8bit` (flat colours, bigger pixels; no sleigh and no snowman) |
| `report_theme_season_lights` | `true` | the string of lights; `false` = off for everyone, and no *Lights* switch |
| `report_theme_season_twinkle` | `true` | the lights twinkle; `false` = steady lights for everyone, and no *Twinkle* switch |
| `report_theme_season_snow` | `true` | the snow; `false` = off for everyone, and no *Snow* switch |
| `report_theme_season_sleigh` | `true` | Santa's sleigh along the lights (16bit); `false` = off for everyone, and no *Sleigh* switch |

- **Each viewer** gets a **Festive** button in the bar (beside Light / Auto / Dark). It opens a small panel with
  **Festive** (all of it), **Lights**, **Twinkle** and **Sleigh** (both shown while Lights is on) and **Snow**, each On or Off. It works with
  the mouse and the keyboard (Enter opens it, Tab moves, Space switches, Esc closes). The choices are kept in that browser
  (the same on the website and the portal). The tree and the snowman have no switch: they are there while Festive is on.
- **The sleigh** flies inside the strip of lights at the bottom of the bar - where there is never text or a button, at
  any width - about 3 seconds after a page opens and then every 4 minutes, 18 seconds from left to right. It does not
  fly again on the next page if it flew less than 4 minutes ago (the time is kept in that browser). It takes no click.
  With Lights off there is no strip, so no sleigh. The **snowman** is beside the title, on its line, and waves now and then.
- **Less motion**: when the viewer's system asks for reduced motion, or with `report_motion: off` (quoted or not - YAML's
  `false` counts as off, on the report pages and the index alike), the lights do not
  twinkle and there is no snow (their switches are not offered), the sleigh stands still at the bar's right end and the
  snowman does not wave, whatever else is set.
- **The content never changes**: At a glance, the tables, the chips and the status colours are the same as with the
  theme off. The festive red and green are only in the bar and under the active tab, as pixel blocks.
- **Snow** falls only in the side margins of a window 1200 px wide or more - never over text, tables or tiles (under
  1200 px it is off; in 1.115.0 the flakes still fell there, now fixed).
- **Print, the PDF guides and the emails** never get it.
- **When it ends**: each page carries the season's last day (Jan 6). A page written in the season stops being festive
  after that day by itself, with no new run - at midnight where the site is (`report_time_zone`), the same moment for every viewer, also on a page left open.
- **Files**: the job writes `site-festive.css` and `site-festive.js` beside `site-report.js` (only when they changed,
  like it) and the pages load them from there. No inline script, nothing from outside: a strict
  Content-Security-Policy (`script-src 'self'`) and an offline network are fine. No script: no decor.

## The classification banner

In a classified enclave every page carries its banner at the top and bottom - each report's page, latest page, the
index, the ticket insights pages and the pages the copy job writes - and in print on every sheet (`site_enclave`,
`report_banner`; [ENCLAVES.md](ENCLAVES.md)).

The index lists many reports, so it carries the **highest** marking among the runs it lists (TOP SECRET, SECRET,
CONFIDENTIAL, CUI, UNCLASSIFIED; a text of no known classification counts as SECRET) - whichever job wrote it last. A
run without a banner never takes a classified report's banner off the index: each line of `index.json` keeps its runs'
banner (1.24.0), and `index.json` the index's own. On a site updated from an older release, the banner the index
already carries stays while any line or run from before is listed - until each of those runs has left its report's
last runs (`report_web_history`, 5): a report that was classified before the update and runs unclassified after it
still lists its classified run.

## What it writes

```
index.html                                  every report at a glance, and its last runs; a tab per area
index.json                                  the same as data
linux-certificate-trust-report/
  2026-10-23_0605_job-907.html              this run's page - the address the job prints
  2026-10-23_0605_job-907.json              this run's data
  latest.html                               always the newest run (a link that never changes)
  latest.json
  2026-10-22_0600_job-901.html              the 4 runs before it (report_web_history: 5)
  ...
vmware-snapshot-cleanup/
  ...
```

- **The folder** is the AAP template's name, lower case with dashes: `Linux - Certificate trust report` becomes
  `linux-certificate-trust-report`. Outside AAP (the command line), the play's name.
- **The file** is the time the job wrote it (UTC) and the AAP job number: listing a folder sorts the runs oldest
  to newest, and the number leads straight to the job in AAP.
- Renaming a template in AAP starts a new folder for its new runs (the old runs stay in the old one). The index
  shows each folder's line; one that stopped can be deleted on the server.
- Every page stands alone: the logo is inside it (no separate image file), no scripts, no outside fonts or styles.

### Back to the list (1.87.2)

- **All reports**, with a small arrow, is at the top of every page on the website: first in the top bar (atlas, brief, ops, the ticket
  insights), or on a line above the report's card (the other looks). It leads to the index, from wherever the page is
  (`report_web_page` can put a page several folders down).
- It is put in when the page is written to the website, so the email never has it. A page written with no index (`report_web_index`
  empty) has no link; the page says so in `data-site-index` on its first tag.
- A link to a place on the same page (a section in the rail, *Open item*, a dashboard's drill link, the insights' *On this page*) goes
  there and shows it in the address, but adds no step to the browser's history. The tabs, filters, *Columns*, the search and the
  insights' period and view add none either. So **Back** leaves the report in one click.
- The page scrolls there smoothly (the ticket insights at once, as before), unless the system asks for reduced motion (or `?motion=off`).

### The Site portal link and look (1.118.0; updated 1.145.0)

**← Site portal** in the index's top bar (between *Updated* and Light / Auto / Dark), and *‹ All reports · ← Site portal* on each report page. `report_portal_link` (role defaults, all.yml) and `report_portal_look` (`auto` = `portal_look` when set, else `metro-atlas`):

| Value | The link |
|---|---|
| `auto` (default) | `report_portal_url` when set; else `portal_url`, else `portal_path` when the inventory sets it (the portal on the website's own server: `/portal/`); else none |
| an address or a path | that: `https://stigman.yoursite.mil/portal/`, or `/portal/` (from the server's root - the portal's nginx serves the reports at `/portal/reports/`, and STIG Manager's nginx can serve them at `/reports/`) |
| `""` | no link |

From 1.145.0, report web pages (`atlas`, `brief`, `ops`) and the index board also share the portal's looks and fonts (`report_portal_look` and live browser choice `site-portal-look` / `site-report-theme`, plus same-origin portal font loading). The link only: the pages' **Ask ACT**, **Recheck** and **Import checklists** buttons stay with `report_portal_url`. It is written into the page (no script); a value that is not an `http(s)://` address or a path from the root is left out.

From 1.192.0, plain published report pages (when `report_portal_link` resolves to a valid address and `site_act_enabled` is true) also show an **Ask ACT in the portal** link right after the heading, pointing to `<portal>/reports/<page path>` with each path part URL-encoded. It is never shown when the page is served by the portal (`data-portal-url` or `#ask-act`, hidden immediately by CSS with no flash), on the index page, in `*-files/` pages, in email or attachments, or when printing.

### The index page: tabs, and each report's last runs

Since 1.72.0 the index is calm: red only when a run needs a look. Findings are counts in plain ink, so a report with
critical findings that did not go up is not an alarm. It is the same page in atlas, brief and ops, each in its own
colours. With an email look (`report_web_theme: portal` and the others) the index stays as before.

- **At a glance**: four tiles. *Runs ok* (of all reports), *Not checked* (the last run could not check: its status is
  unknown), *Critical up since last run* (with the counts, e.g. *AD health: 1 → 3 critical*), *Didn't run on time*.
- **Findings in the newest runs**: the critical, warning and low findings of every report's last run, added up.
- **Look at these first** (1.118.0): **Got worse** - one line per report: its name, *+2 critical 5 → 7* (or *Not
  checked*), what it says now (cut with …, the whole text in its tooltip) and **Open**. The most critical added first,
  the reports that could not check last. Then **one** line for the late reports: *5 reports are late: A, B, C +2* -
  **Show list** opens one row each (last ran, expected by, every N hours). At most 5 lines show (the late line is one
  of them), then **Show N more** - never *Show 1 more*: that row shows instead. Red only on the critical counts; the
  late clock is amber; the box has a thin red top only when something got worse. Not there when there is none.
- **A card per area**, in the tabs' order. An area of five reports or more takes the whole row.
- **Each report's line**: its state (an icon and a word), its name (a link to its `latest.html`), **Copy link**, what
  it said, the change since the previous run, its counts and its last run's time. On the right, a small line of its
  critical and warning findings over its last 12 runs, the newest right, with the last count beside it. A gap is a
  run that was not counted.

"Since the previous run: +2 critical" compares the counts of the last two runs. It never says "new findings": one
fixed and one new read 0. A drop is said in plain ink (*−3 critical*).

*Didn't run on time* is judged by the page's script when the page is read: the last run is older than twice the
report's usual gap, at least 26 hours. Since 1.118.0 only these reports can be late:
- its newest run was started by an **AAP schedule** - AAP's `awx_job_launch_type` is `scheduled` (or `awx_schedule_id`
  is set), or it is a step of a workflow a schedule started (`awx_parent_job_schedule_id`,
  `awx_workflow_job_launch_type`);
- or it has a **steady cadence**: at least 5 gaps between its runs, each within 25 % of their median.

A report started by hand, or as a step of a workflow someone started, is late only when it runs on such a steady cadence
all the same. A line written before 1.118.0 has no launch on
its runs: only the steady rule applies until its next run. Without the script (a strict web server, or a page saved alone) it says nothing
about it. **Copy link** needs the script too: it copies the address of the report's latest page (`report_web_url`
and the page, or the page's own address when that is not set).

The tabs: **All**, then one per area - Certificates, VMware, Horizon, Windows, Network and storage, Linux,
ServiceNow and AAP - each shown only when it has a report. A report is on the first tab whose names its AAP
template's name matches (`report_web_tabs`, any case, `*` = anything): the names this guide gives the templates
(docs/JOB_TEMPLATES.md) are all in it - `VM - health report` is on **VMware**, `Certificate report` and
`VMware - certificate report` on **Certificates**, `Health check` on **Linux**. A name it does not know goes on the
tab of its name up to ` - ` (`Backup - nightly`: **Backup**), else on **Other**. A new template gets its line - and
its tab, when the tab is new - the first time it runs. A tab with a report that needs a look has a red dot.

Your own names, or your own tabs: `report_web_tabs` in `all.yml` (for every template alike - the index is one page),
in the order the tabs are shown:

```yaml
report_web_tabs:
  - {tab: Certificates, match: ["*certificate*", "*trust store*", "PKI *"]}
  - {tab: VMware, match: ["VM *", "VMware*", "ESXi*", "AB01 VM*"]}
  - {tab: Patching, match: ["*patch*"]}
```

The defaults are in `roles/site_email/defaults/main.yml`; yours replace them whole.

Click a report's line to open its last runs: each with its time (a link to that run's page; the AAP job when you
point at it), its state, its findings and what it said. The tabs, the lines and light or dark work without scripts,
opened from a share or from a web server.

- **How many runs**: `report_web_history` (`5`). The index lists them, and when a run falls off a report's list
  its page and JSON are **deleted** - only pages the index listed for that report, never its `latest.html`, the
  index, or anything else in the folder. An email's link to a run that old no longer opens; its `latest.html`
  still does.
- **Keep every page**: `report_web_delete_old: false` - the index still lists the last `report_web_history` runs,
  and the older pages stay in the folder until you delete them (to keep, say, 90 days, a nightly job on the web
  server: `find /srv/reports -name '20??-*_job-*.*' -mtime +90 -delete`).
- **Only with a `latest.html`** (`report_web_latest`, set by default): a report's line is then one template's. With
  `report_web_latest: ""`, templates whose pages start with the same folder (`{site}/{template}/...`) can share a
  line, so nothing is deleted - the index still lists the last runs.
- **Deleting needs** the right to delete: Modify on the folder (a share, or `report_web_host`), `DELETE` on an
  upload address (nginx: `dav_methods PUT DELETE MKCOL;`). A page that cannot be deleted is a warning in the job's
  output, never a failure, and stays in the folder.
- **A report's folder deleted by hand**: the next report that writes the index takes that report's line off it
  (its `latest.html` is not there any more) and says so in its output (`taken off the index: ...`).
  `report_web_index_prune: false` keeps every line. Not with `report_web_host` (that server's folder is not read
  from the AAP side): there, delete the line from `index.json` by hand.
- **Pages from before 0.34.0** are not in the index's lists (it knew only each report's last run then): their
  pages stay. Delete them on the server once if you like - every run before your upgrade.
- **The page open in a browser** while a job writes it (Edge, from a share - `STATUS_ACCESS_DENIED`): the job
  writes it again a moment later, for up to about 10 seconds. `index.html` or a `latest.html` still open after that
  is a warning, not a failure - the run's own page and `index.json` are written, and the next run writes the index
  page again. Edge may hold a page from a share for as long as its tab is open: close the tab if the warning comes
  back.
- Per template: `report_web_history: 30` on one template's Variables keeps 30 runs of that report only - with the
  copy job too (the report job's setting is kept with its report).

### A report's files (1.79.8)

A report that hands over files puts them on the website too, beside the run's page. Examples are the STIG answer
keys' answer files (`.xml`) and a report's workbook (`.xlsx`). Each file then has a plain Download link on the page,
so no email is needed to get them.

- **Which files**: the email's attachments (`_report_attachments`) and the workbook, when the report makes one. A
  playbook can give its own list instead: `_report_files: [{path, filename}]`.
- **Where**: a folder beside the run's page, named after it: `stig-answer-keys/2026-11-20_0605_job-4901-files/`. File
  names are made safe: letters, digits, `.`, `_` and `-` only.
- **On the page**: a **Files** line under the header, with each file's name, size and what it is (1.118.1: the report's own words -
  the ticket insights' workbook: every incident of the period, then a sheet each for the issues, requests ... - else its
  type's: *Excel workbook - the tables of this page, one sheet each*). In every look, and on the ticket insights' pages in
  their main column. The STIG answer keys' "the answer
  file" sections also get **Download answer-keys-<STIG>-<release>.xml** beside their Copy button. These are plain
  links (`<a href download>`), so they work without the page's script and under any Content-Security-Policy. A file
  that is not hosted is named there, with why.
- **The latest page** links to the newest run's folder. That folder stays while it is the latest.
- **Never on the index**: the index page does not list files. Its foot shows one line with the space they take and
  the limits, and each report job prints the same line.
- **Only with an index** (`report_web_index`, set by default): `index.json` keeps the list of hosted files
  (`"files"`) that the cleanup works from. Without an index, no files are hosted (the job says so).

| Setting | Default | |
|---|---|---|
| `report_web_files` | `true` | `false` = no files on the website; the email still attaches them |
| `report_web_files_max_mb` | `20` | each file, and one run's files together; a bigger one is not hosted, and the page says why |
| `report_web_files_types` | `[.xml, .docx, .xlsx, .csv, .md, .txt, .pdf]` | any other type is not hosted (1.122.2: a report may add its own types - the Windows local groups job adds .json, .yml, .ps1) |
| `report_web_files_total_max_mb` | `500` | all reports' files together (below) |
| `report_web_files_keep_days` | `30` | a run's files are removed after this many days; `0` = only with their page |

**The cleanup**, at every publish of any report, so the website never fills up:

1. **With its page**: a run that falls off its report's list (`report_web_history`) loses its page and its files.
2. **Age**: files older than `report_web_files_keep_days` are removed, even when the report keeps more runs. The page
   stays, and its Files line and Download links say "removed after 30 days".
3. **The total**: when the files would pass `report_web_files_total_max_mb`, the oldest runs' files are removed first.
   Their pages say so. A latest page's files are never removed this way. A run whose files cannot fit even then is
   published without them, and its page and the job say why: raise the setting.
4. **Orphans**: a run's folder whose page is gone (deleted by hand) is removed. Only folders in that list are ever
   removed; any other folder in the report folder is left alone.

Each job's output lists what was removed and why. A dry run (Check) lists what it would host and remove, and writes
nothing.

**On each transport**: a folder, a share over SMB, an upload (`PUT`, with `DELETE` and `MKCOL`), a Windows server,
and the copy job all host and clean up the same way.

- **A Windows server** (`report_web_host`): the script writes each file from hex, in pieces, which Constrained Language
  Mode allows. That takes about 1.3 seconds per MB on the server.
- **The copy job** (`report_web_copy`): the files travel with the kept report, within `report_web_copy_max_kb` (the
  report's tables first). A file that does not fit is named on the page as not hosted: raise
  `report_web_copy_max_kb`, or let the template write its own pages.

**Saved, not shown.** A Download link saves its file in Edge, Chrome and Firefox, whatever the server sends. A file's
address opened by itself follows the server: an `.xml` may be shown in the browser.

- The site portal's `/portal/reports/` sends every file in a `-files/` folder as an attachment. Nothing to set up.
- **To set up, on your own nginx only** (the upload example below has it): add this block to the `server` that
  serves the report folder.

```nginx
    location ~ "-files/[^/]+$" {         # a run's files (1.79.8): saved, never shown in the browser
        types { }
        default_type application/octet-stream;
        add_header Content-Disposition attachment always;
        add_header X-Content-Type-Options nosniff always;
        # an add_header here replaces the server's own: repeat your Content-Security-Policy line here if you have one
    }
```

If the same `server` takes the jobs' uploads, write that location as `location ^~ /upload/` (as below). Otherwise
nginx sends an upload into a `-files/` folder to this block, which does not take `PUT`, and the job fails with HTTP 405.

IIS serves `.xml` and `.docx` with their own types. The links still save them.

1.122.2: the Windows local groups job also hosts `local-groups.json`, `approved-list.yml` and `check-local-admins.ps1`
(a report's own extra types, beside `report_web_files_types`). nginx and the site portal serve them as above. **IIS**
serves no `.yml` or `.ps1` until it knows their type: in IIS Manager, *MIME Types*, add `.yml` and `.ps1` as
`text/plain` (and `.json` as `application/json` if it is not there). Without that, those links answer 404.

### Two jobs at once (1.79.14)

Every report job reads `index.json`, adds its own line and its hosted files' list, and writes it back. Two jobs doing
that at the same moment could lose one job's line or its files' entries, and then those files would never be cleaned
up. Since 1.79.14 a job takes the index's lock first:

- **The lock** is a small file beside the index, `index.json.lock`, with the job's name and the time. A job waits for
  it up to `report_web_index_lock_wait` seconds (`120`; `0` = no lock), re-reads the index under it, and writes
  `index.json` and `index.html`. A lock older than 10 minutes belongs to a job that died, and is taken over. You may
  see the file in the folder for a moment; leave it.
- **Just before it writes**, the job checks the lock is still its own. If it is not (taken over, or another job's
  made over it), it writes nothing and the publish is tried again (`report_web_retries`).
- **A lock not had in time**: the job writes no index; the publish is tried again, and the files it hosted are taken
  away again.
- **A share and a folder**: the lock file is made only if it is not there (the server does it in one step).
- **An upload (WebDAV)**: nginx's `dav` module makes the file whether or not it is there, so the job makes it, waits
  2 seconds, reads it back, and checks it again just before it writes. That closes almost every overlap, but on nginx
  it is not a hard guarantee. A server that honours `If-Match` (Apache, IIS) also refuses a write over an index that
  changed since it was read (HTTP 412), and the job tries again: there it is one.

**Known limits (a Windows server, `report_web_host`)**: the script takes the same lock there and writes the index only
when it is as the job read it. If another job wrote it in between, this run's line and files go to a file beside it
(`index.pending-<job>-<time>.json`), and the next publish puts them in and deletes the file. Two things stay as they
were in 1.79.8 on that transport only:

- A hosted file the script could not delete (open, no right) is not kept in the list for another try: delete it by
  hand when the job output lists it.
- The run a latest page shows keeps its files one publish longer, even when its latest page was written.

### Times in your time zone

Out of the box every time on the website is UTC: `2026-11-13 04:37 UTC`. To show your own time zone, set
`report_time_zone` in `all.yml` (1.49.0; the same setting the VMware and ServiceNow reports already use):

```yaml
report_time_zone: Europe/Berlin        # a name as `timedatectl list-timezones` prints it
```

From the next run of any report, the website shows that time zone with its abbreviation:

| Where | Before | With `report_time_zone: Europe/Berlin` |
|---|---|---|
| the index: each report's last run, and its runs (in full when you point at the time) | `2026-11-13 04:37 UTC` | `2026-11-13 05:37 CET` |
| the index: *Updated* | `2026-11-13 04:38 UTC` | `2026-11-13 05:38 CET` |
| a report page: the strip of past runs | `2026-11-12 04:36` | `2026-11-12 05:36 CET` |
| a report page and its email: the footer line | the execution environment's clock | `2026-11-13 05:37 CET` |

- **Summer time is per date.** A run in July shows `CEST`, one in November `CET`, side by side in one list.
- **Older runs change too.** The index is drawn again by every run, so the runs written before you set it show
  your time zone from the next run on. Nothing has to be converted.
- **What is stored stays UTC:** `index.json`, each run's `.json`, the file names (`2026-11-13_0437_job-4651.html`)
  and the order of the runs. Your own tools that read them need no change.
- **A report page shows what its own run wrote.** Pages written before the setting keep their footer line; the
  index's list of them is in your time zone.
- **The copy job** (below) draws the index too: `report_time_zone` in `all.yml` reaches it and the report jobs
  alike. Set on one template only, the next job without it draws the index in UTC again.
- **A name the execution environment does not know** (misspelt, or no `tzdata` package in the image): the times
  stay UTC and the job says so once - `report_time_zone ... is not a time zone this execution environment knows`.
  The job never fails for it.
- `report_time_zone: ""` (the default) or `UTC`: every page exactly as before.

**Inside the reports (1.54.0).** The reports that printed their own UTC times follow the setting too, on the web
page and in the email: the "Read ..." line under the title, the times in the tables and the sentences. A column
that said `(UTC)` loses it, and each time in it says its own zone, so a July row reads `CEST` next to a November
row's `CET`.

| Report | What follows the zone |
|---|---|
| AD health (admin and reader mode) | the "Read" line; every time in the tables |
| Account lockout | the "Read" line; "locked out since", the lockouts and unlocks, the sources' first and last |
| VMware capacity, VM outage watch | the "Read" line |
| ONTAP health | the "Read" line; Since, Last, Last transfer, Expires |
| Log analysis | the window; First seen, Last seen |
| VM snapshots, snapshot cleanup, VMs created | Taken; Created, Deleted, the window (By day stays UTC days) |
| Horizon (health, events, sessions, logon times, broken desktops, image check, push plan), FSLogix profiles | the times in the tables and the problems |
| ServiceNow nodes, mail relay unused addresses, network performance (OCSP), vCenter SSO | the times in the tables |

Stays UTC: what is stored (artifacts, JSON), the job output, ticket text, and the times you type in:
`log_analysis_since` / `log_analysis_until` and `horizon_push_start` are UTC, and the report shows them in both.

### Changing the names

Every name is a setting, with `{names}` filled in (`roles/site_email/defaults/main.yml`):

| Setting | Default |
|---|---|
| `report_web_page` | `{template}/{date}_{time}_job-{job}.html` - each run's page |
| `report_web_latest` | `{template}/latest.html` - `""` for none |
| `report_web_index` | `index.html` - `""` for none |
| `report_web_index_prune` | `true` - a line whose `latest.html` is gone (its folder deleted) is taken off the index |
| `report_web_names` | `{}` - your own names, e.g. `{site: hq}` for `{site}/{template}/...` |

The names: `{template}`, `{template_id}`, `{job}` (`local` outside AAP), `{status}` (`ok`, `warning`, `critical`,
`info`), `{date}` (`2026-10-23`), `{time}` (`0605`), `{year}`, `{month}`, `{day}`, and your own. For example a
folder per site and per month:

```yaml
report_web_names: {site: hq}
report_web_page: "{site}/{template}/{year}-{month}/{date}_{time}_job-{job}.html"
report_web_latest: "{site}/{template}/latest.html"
```

**One fixed file per report** (a dashboard tile, a bookmark): `latest.html` is that already, one per template -
`vm-health-report/latest.html`, `linux-log-analysis/latest.html`. To have them side by side at the top of the folder
instead, as `vm-health-report.html`, `linux-log-analysis.html` ... (the template's name, lower case with dashes):

```yaml
report_web_latest: "{template}.html"
```

A name must end in `.html` and stay inside the report folder (no leading `/`, no `..`); a value is made safe for
a file name (letters, digits, `.`, `-`, `_`; the rest becomes `-`). A name that does not exist stops the job and
lists the ones that do.

### The JSON (for your own site)

Each run's `.json` (and `latest.json`):

```json
{
  "report": {"title": "...", "subtitle": "...", "status": "warning",
             "summary": [{"label": "Hosts", "value": 34}, {"label": "Findings", "value": 752, "status": "warning"}],
             "sections": [{"title": "...", "status": "...", "columns": ["Host", "..."], "rows": [["web01", "..."]],
                           "row_status": ["critical"], "cell_status": [["critical", ""]]},
                          {"title": "Notes", "lines": ["..."]}],
             "footer": "..."},
  "job": 907, "template": "Linux - Certificate trust report", "template_id": 71,
  "when": "2026-10-23 06:05 UTC",
  "runs": [{"status": "ok", "value": 3, "label": "Findings", "when": "...", "ago": "2 days ago", "current": false}],
  "page": "linux-certificate-trust-report/2026-10-23_0605_job-907.html",
  "url": "https://reports.yoursite.mil/linux-certificate-trust-report/2026-10-23_0605_job-907.html",
  "latest": "linux-certificate-trust-report/latest.html", "index": "index.html"
}
```

`report` is the layout every report uses ([EMAIL_REPORTS.md](EMAIL_REPORTS.md), "Emailing a report from another
playbook"). Since 1.90.0 it may carry `status_prefix`, for example `"Now: "`. The website looks write it before their verdict
word. The outage review uses it, because its verdict is the watch's state now. `runs` is the strip of last runs (with an AAP credential on the template). `index.json`:
`{"generated": "...", "reports": [{"key", "name", "title", "status", "when", "job", "page", "latest", "runs"}, ...]}`,
worst first; `runs` is that report's last runs on the website, newest first: `[{"page", "status", "when", "job", "title"}]`
(`report_web_history` of them). Since 1.72.0 each line also has:

- `counts`: the last run's findings, `{"critical", "warning", "low"}`. A report can give its own as `report.counts`.
  Without that they are its rows' `row_status`. A report with no `row_status` only informs and has none.
- `trend`: the last 12 runs, newest first: `[{"when", "status", "job", "counts"}]`. It keeps 12 whatever
  `report_web_history` keeps.
- `latest_url`: the address of its latest page, with `report_web_url` set.

The index compares the last two runs' `counts` ("since the previous run: +2 critical"). A report is late when its last
run is older than twice its usual gap, at least 26 hours. The page judges that when it is read, so the index needs no
job of its own. Every `when` and `generated` here is UTC, also with `report_time_zone` set (only the
pages show your time zone); the strip's `runs[].when` is the text the page shows.

## Where the files go

Four ways; the pages are the same in each.

### A Windows file share, over SMB

```yaml
report_web_dest: '\\fileserver.yourdomain.mil\its\aap\reports'   # the share's folder - there already (single quotes)
```

The job writes the pages straight onto the share over SMB 2/3, logged in as the account of the **Report website**
credential (`user@YOURDOMAIN.MIL`, Modify on that folder) - no mount on the execution nodes, no AAP setting, no web server
that takes uploads. The execution environment needs `smbprotocol` (in the all-in-one EE since 0.33.0), or only the
copy job's does (`report_web_copy`). A dry run (Check) logs in and checks the folder, and writes nothing.
`report_web_smb_auth` (`negotiate` - Kerberos first, FIPS too; `ntlm`; `kerberos`), `report_web_smb_encrypt`,
`report_web_smb_port`. The whole setup, step by step: [REPORT_SHARE.md](REPORT_SHARE.md) (also a PDF).

### A Windows server, over WinRM

```yaml
report_web_host: web01.yoursite.mil       # the Windows server (a file server, or the IIS server itself)
report_web_dest: 'D:\reports'             # the folder on it - there already
report_web_url: https://reports.yoursite.mil
```

The job makes the pages on the AAP side, as always, and writes them on that server over WinRM - the way the
Windows jobs reach your servers. Nothing to mount on the execution nodes, no WebDAV, no share. Two steps there
per run: one reads the folder's `index.json` back (to add this template's line), one PowerShell script writes
the run's files (each to a temporary name, then over the old one). Both work in Windows PowerShell 5.1 and 7, and
in Constrained Language Mode; the pages are written as ASCII (every other character as an HTML character
reference, e.g. `&#233;`), so no byte-order mark and no code page gets in the way.

1. **The folder**: e.g. `D:\reports`, made once by hand. The job makes the folders inside it.
2. **The account**: one that may use WinRM on that server (a local administrator, or a member of
   **Remote Management Users**) with **Modify** on the folder. A service account for it alone is best.
3. **The login**: create the **Report website** credential type (`aap/credential_types/report_web.yml`), a
   credential of it with that account (`DOMAIN\user` and its password), and attach it to each report template.
   It is a credential type of its own, so it goes beside the template's Machine credential (a Linux job's SSH
   key, say). Without it, the job logs in with the template's Machine credential.
4. **The connection**, as your Windows inventory's (docs/WINDOWS.md, step 4) - the defaults:

   | Setting | Default | |
   |---|---|---|
   | `report_web_host_connection` | `winrm` | or `psrp` |
   | `report_web_host_port` | `5986` | |
   | `report_web_host_scheme` | `https` | `http` with Kerberos or NTLM (they encrypt each message then) |
   | `report_web_host_transport` | `ntlm` | `kerberos` (needs Kerberos in the execution environment), `credssp`, `basic` |
   | `report_web_host_cert_validation` | `validate` | `ignore` only to try it; `report_web_ca_path` is the CA that signed the WinRM certificate |

   The execution environments from Red Hat do not trust DoD certificate authorities: with `validate`, set
   `report_web_ca_path` to your CA file inside the EE (as `ansible_winrm_ca_trust_path` in docs/WINDOWS.md), or
   the job stops with `certificate verify failed`.
5. **The website**: IIS on that server (or any web server reading the folder) serves `D:\reports` at
   `report_web_url`. Only reading - nothing is uploaded to IIS.

The server does not have to be in the job's inventory: the report jobs use many inventories, and the settings
above are all it needs. Every report template must then run in an execution environment with WinRM (and Kerberos,
if you use it) - or let the copy job write the pages ("The copy job", below). `report_web_dest` is a folder **on** that server (`D:\reports`), not a share
(`\\fileserver\reports`): over WinRM that would be a second hop, which NTLM does not allow.

### A web server that takes uploads (HTTP PUT)

`report_web_dest: https://reports.yoursite.mil/upload` - the job uploads each file with `PUT` (WebDAV), from the
AAP side. Nothing to mount, nothing on the execution nodes. The job reads `index.json` back from the same address
(`GET`) to add its line. A redirect (`301`, `302` ... to a login page, another host or `http://`) is never followed -
the login is never sent on: the job stops and names the address it pointed to; set `report_web_dest` to the address
that takes the upload itself. nginx, for example (the web developer's part):

```nginx
server {
    listen 443 ssl;
    server_name reports.yoursite.mil;
    # ssl_certificate ... ;
    root /srv/reports;
    charset utf-8;

    location / {                         # reading: the pages
        index index.html;
        try_files $uri $uri/ =404;
    }
    location ~ "-files/[^/]+$" {         # a run's files (1.79.8): saved, never shown in the browser
        types { }
        default_type application/octet-stream;
        add_header Content-Disposition attachment always;
        add_header X-Content-Type-Options nosniff always;
    }
    location ^~ /upload/ {               # writing: the jobs (^~: before the -files/ block above, 1.79.8)
        alias /srv/reports/;
        dav_methods PUT DELETE MKCOL;    # DELETE: older runs' pages (report_web_history)
        create_full_put_path on;
        client_max_body_size 50m;
        limit_except GET {               # GET (reading index.json back) open; PUT and DELETE need the login
            auth_basic "report uploads";
            auth_basic_user_file /etc/nginx/reports.htpasswd;   # htpasswd -c ... aap-reports
        }
    }
}
```

`/srv/reports` must be writable by nginx (`chown nginx: /srv/reports`; with SELinux
`semanage fcontext -a -t httpd_sys_rw_content_t '/srv/reports(/.*)?'` and `restorecon -R /srv/reports`). IIS
works too, with the WebDAV Publishing feature and a login on the upload path; so does Apache with `mod_dav`, or any
endpoint of your own that takes `PUT` (answering 409 when a folder is not there makes the job create it with
`MKCOL`).

The upload's login: create the **Report website** credential type (`aap/credential_types/report_web.yml`), a
credential of it (a user name and password - sent as basic authentication - or a token, sent as
`Authorization: Bearer ...`), and attach it to each report template. Never put it in Variables.

```yaml
report_web_dest: https://reports.yoursite.mil/upload
report_web_url: https://reports.yoursite.mil          # what people open; the job prints addresses under it
report_web_ca_path: /etc/pki/ca-trust/source/anchors/yoursite-ca.pem   # only if the EE does not trust the server's CA
```

The report folder itself (`/upload/` here) must exist; the job makes only the folders inside it.

### A folder: a share mounted on the execution nodes

`report_web_dest: /mnt/reports` - the job writes the files there, from the AAP side, so the folder must be
visible inside the job's container:

1. Mount the share on **every execution node** that runs these jobs (the same path on each), writable by the
   user AAP runs jobs as (`awx`). An SMB share, e.g. in `/etc/fstab`:
   `//fileserver/reports /mnt/reports cifs credentials=/etc/reports.cred,uid=awx,gid=awx,file_mode=0664,dir_mode=0775,_netdev 0 0`
   (with SELinux add `context=system_u:object_r:container_file_t:s0`).
   An NFS export, e.g. in `/etc/fstab`:
   `nfs01.yoursite.mil:/export/reports /mnt/reports nfs4 rw,hard,_netdev,context="system_u:object_r:container_file_t:s0" 0 0`.
   NFS has no `uid=` option: on the NFS server, give the export's folder to the `awx` user's number (`id awx` on a
   node - the same on every node), or map every writer to it in `/etc/exports`
   (`/export/reports aapnode*.yoursite.mil(rw,all_squash,anonuid=<that uid>,anongid=<its gid>)`). With SELinux, the
   `context=` above, or `setsebool -P virt_use_nfs 1` on each node.
2. In AAP: **Settings > Job settings > Paths to expose to isolated jobs**: `/mnt/reports:/mnt/reports:rw`.
3. The web server serves the same share (IIS on the file server, or nginx with the share mounted).

A folder that is not there stops the job with "is the share mounted?" - the job never creates it, so a share that
failed to mount does not fill the node's own disk. No credential is needed.

## Turning it on

For every report job, in `playbooks/group_vars/all.yml` (the address is the same for all of them):

```yaml
report_web_host: web01.yoursite.mil                     # a Windows server - or leave it out for an upload or a folder
report_web_dest: 'D:\reports'                           # (https://reports.yoursite.mil/upload, /mnt/reports)
report_web_url: https://reports.yoursite.mil
report_logo_file: files/report_logo.png                 # your logo, in your repository
```

Or on one template's Variables to try it on one job first. Like the email, not in an inventory group's Variables:
the page is written by the AAP side of the job, which never gets a group's variables.

| Setting | Default | |
|---|---|---|
| `report_web_dest` | `""` (off) | the folder on `report_web_host` (`D:\reports`), the upload address (`https://...`) or the folder (`/mnt/...`) |
| `report_web_host` | `""` | a Windows server to write the pages on, over WinRM; `report_web_host_*` for the connection ("A Windows server") |
| `report_web_url` | `""` | the address people open; `""` = `report_web_dest` when it is `https://` (else the job prints where the page is: `web01:D:\reports\...`) |
| `report_web_theme` | `atlas` | the website's look ("The look"): `atlas`, `brief` (0.92.0, "The brief look"), or an email look - `standard`, `command`, `portal` or `glass` (`glass` with the blur behind the cards, icons and a plain print) |
| `report_web_json` | `true` | the JSON beside each page |
| `report_web_history` | `5` | the runs each report keeps: listed under its line of the index, older runs' pages deleted |
| `report_web_delete_old` | `true` | `false` = older runs' pages stay in the folder (the index lists only the last `report_web_history`) |
| `report_web_tabs` | the guide's areas | the index's tabs: `[{tab, match: [names]}]`, in `all.yml` ("The index page") |
| `report_web_ca_path` | `""` | a CA file for an `https://` upload address, or for `report_web_host`'s WinRM certificate |
| `report_web_retries` | `3` | a failure that passes (Kerberos `Message stream modified`, no KDC reached, a connection reset or timed out, an SMB session gone, HTTP 502/503/504, a stale mount) is tried again from the start - a new login, a new SMB session, a fresh Kerberos ticket - this many times; a real error (password, access, no such share or folder) is not. Each retry is one warning line. Not `report_web_host` (WinRM) |
| `report_web_retry_delay` | `30` | seconds between two tries |
| `report_web_required` | `false` | `false` = still not published after the retries: a warning in the job output, the email says it at the top ("The report website copy failed: ...; the email is the full report"), the job goes on (green). `true` = the job fails, as before 0.98.1 |
| `report_web_page`, `_latest`, `_index`, `_names` | see "Changing the names" | |

A dry run (Check) writes nothing and prints the address it would have used.

## The copy job: report templates in any execution environment

With `report_web_copy: true` the report jobs **write nothing** on the web server and connect to nothing there. Each
keeps its report in AAP, as part of the job (the job artifact `site_report_page`: the report, its strip of past runs,
the file names and the address, compressed - a 750-row certificate report is about 12 to 40 KB). One job template,
**Report website - copy** (`playbooks/report_web_copy.yml`), in an execution environment that reaches the server,
then writes those pages - the same pages, at the same address. So:

- the report templates keep their own execution environments and credentials: no WinRM, no Kerberos, no Report
  website credential on each one;
- the copy job is the only template that knows the server. When `report_web_host` is a host of **its** inventory
  (by the same name), it reaches it the way your Windows jobs do - that host's connection settings
  (`ansible_port`, `ansible_winrm_transport` ...) and the template's Machine credential. The `report_web_host_*`
  settings are not needed then;
- each report job still prints the page's address, keeps it as `site_report_url`, and its email gets the link at the
  top and the bottom (**Open the full report**) - the page is there once the copy job has run, so a
  link opened before that answers *not found*.

**A report's own piece of its page** (the AD replication map): the copy job writes it too. The report job keeps
the map's data with its report (the map's script and style are read again from the copy job's own repository) and
the copied page has the map and `site-admap.js` beside the index. A map that does not fit `report_web_copy_max_kb`
is left out, and the report job says so.

### Setting it up

1. **The settings**, in `playbooks/group_vars/all.yml` (the report jobs and the copy job both read them):

   ```yaml
   report_web_copy: true
   report_web_host: web01.yoursite.mil      # the server's name as the copy job's inventory has it
   report_web_dest: 'D:\reports'
   report_web_url: https://web01.yoursite.mil/reports
   report_web_theme: atlas                  # the pages' look (the default) - the copy job draws them
   report_logo_file: files/report_logo.png
   ```

   Hold on to `report_web_copy: true` until step 3 has passed. To try it, put it on one report template's Variables
   first, run that template (Run, not Check), and look at that job in AAP: **Jobs >** the job **> Details >
   Artifacts** has `site_report_page`.
2. **The template** *Report website - copy*: playbook `playbooks/report_web_copy.yml`; the **execution environment
   your Windows jobs work with**; the **inventory that has the web server** (your Windows inventory), no Limit; its
   **Machine credential** - an account with **Modify** on the folder; and a **Red Hat Ansible Automation Platform**
   credential whose user has **Organization Auditor** on the organizations of the report templates (the one of the
   strip of past runs works). Leave *Concurrent jobs* off: one copy at a time, so the index is never written twice at
   once.
3. **Launch it with Job type Check**: it lists each report job it would copy (`Would copy: job 907 ...`) and writes
   nothing. Then **Run**: `job 907 'Linux - Certificate trust report': https://...` for each page written, and how
   the server was reached:
   `web01.yoursite.mil (winrm, port 5985, from this job's inventory): its connection settings in this job's inventory`.
4. **A schedule**: every 15 minutes, say (*Templates >* the template *> Schedules*). Or add it as the last step of a
   workflow that runs reports, so their pages are there when the workflow ends - or both.

### What each run copies

The report jobs that finished since the run before (a few minutes before it, leaving out those it already copied),
oldest first, whatever their template or how they ended. Where a run got to is its own job artifact
`site_report_copied`; a **Check** run, and a run with `report_web_copy_jobs`, keep none, so they never move it on. The
first run (no run before it) copies the report jobs of the last `report_web_copy_hours` (24). A run copies at most
`report_web_copy_max_pages` (50) pages and says when there are more: the next run copies the rest.

`report_web_copy_jobs: [907, 908]` (on the template's Variables, or a survey) copies those jobs' pages again,
whatever was copied before - a page deleted on the server, say.

**A page that fails** (HTTP 413 for one big page, a path too long on the server, no Modify on one folder) is a
warning that names the job and why - `WARNING - job 907 'Linux - Certificate trust report': its page ... was not
copied: ...` - and the run goes on with the next page; at the end `Not copied: ...` lists each one. Where the run got
to still moves on, and `site_report_copied` keeps those jobs (`failed`): the next run tries them again first and says
so (`[WARNING]: The report website copy: job 907: its page was not copied by the last copy (...) - tried again now`),
every run until the page is written. One page that always fails never holds back the reports after it. A job AAP has
no more (deleted) is said once and not tried again.

**File names**: the copy job writes a kept report only at names inside `report_web_dest` - a path below the folder,
`/` between its parts, ending in `.html` (no leading `/` or `\`, no drive or `:`, no backslash, no `.` or `..` part),
as `report_web_files` makes them. A kept report with any other page, latest or index name is not copied:
`job 907 (...): its page ... is not copied - ...: not a file name inside report_web_dest`, and the run goes on. The
module checks the same before it writes anything, for a folder, a share, an upload and the Windows script alike.

An older run never takes the place of a newer one: the template's `latest.html` and its line in the index are only
written over by a run at least as new as the one there (by its time); the older run gets its own page.

A report too big to keep (more than `report_web_copy_max_kb`, 256 KB, compressed) has its longest tables cut until
it fits - the page says *This page shows the first N of M rows* - and the email always has the whole report.

| Setting | Default | |
|---|---|---|
| `report_web_copy` | `false` | `true` = the report jobs keep their report for the copy job instead of writing their pages |
| `report_web_copy_max_kb` | `256` | the kept report's greatest size, compressed |
| `report_web_copy_jobs` | `[]` | the copy job: these job IDs only |
| `report_web_copy_hours` | `24` | the copy job's first run: the report jobs of the last hours |
| `report_web_copy_max_pages` | `50` | the copy job: pages a run writes at most |

Good to know:

- The copy job sees only the jobs its AAP user may see: **Organization Auditor** on every organization that has
  report templates. A report template in another organization is left out, without a word.
- Per-template settings of the website (`report_web_dest`, `report_web_url` on one template's Variables) are the
  copy job's own: it writes everything into its own `report_web_dest`. The file names (`report_web_page`,
  `report_web_names`) are the report job's - they are kept with the report.
- A template with `report_web_copy: false` on its Variables writes its pages itself, as before. It then shares the
  index with the copy job, and the index has no lock: each job reads `index.json`, puts its own line in and writes it
  back. Into a folder, a share or an upload address the job reads it again just before it writes it (1.24.0) and keeps
  every other line as it is then, so only two writes in the same moment can lose one. On `report_web_host` (a
  Windows server) the index is read over WinRM before the pages are made and written by the second WinRM step, and the
  copy job carries it from page to page through its whole run: a job that writes the index in that time can lose its
  line, or put back a line the other took off. What that looks like: a report not listed (its page is there, but no
  line links it, and it is not deleted with the older runs) or a link to a run whose page was deleted - until that
  template's next run writes its line again.
- Two runs of the **same template** at once (its Concurrent jobs on): the one that finishes last writes its line,
  `latest.html` and the index - the older run can win, and the newer run's page then stays in the folder, not listed
  and not deleted, until that template's next run. Leave Concurrent jobs off on report templates that write the
  website.
- `report_web_host` not a host of the copy job's inventory (or under another name there, a short name, say): the
  copy job reaches it with the `report_web_host_*` settings and the Report website credential (else its Machine
  credential), as a report job would. The job says which it did.

## Using the address in a workflow or another job

The job keeps the page's address as the artifact `site_report_url`. In a workflow, the next step gets it as a
variable (`{{ site_report_url }}`) - for a Teams post or a ServiceNow work note. From AAP's API:
`GET /api/controller/v2/jobs/<id>/` - `artifacts.site_report_url`. From the job output, the line
`Report: https://...`.

## Troubleshooting

| The job says | Why, and what to do |
|---|---|
| `the folder /mnt/reports is not there - is the share mounted, and the path exposed to the job` | The share is not mounted on the execution node that ran the job, or not in "Paths to expose to isolated jobs" |
| `writing /mnt/reports/...: Permission denied` | The share is not writable by `awx` (the mount's `uid` / `file_mode`), or SELinux (`context=` on the mount) |
| `the folder https://.../upload is not there on the website` | The upload's own folder is missing on the server (`alias` / its directory) |
| `uploading ...: HTTP 401` or `403` ... `check the login` | Attach the Report website credential; check its user name and password or token |
| `uploading ...: HTTP 405` | The server does not take `PUT` at that address (nginx: `dav_methods PUT DELETE MKCOL;` in that location) |
| `[WARNING]: The report website: an older run's ... could not be deleted` | The account may write but not delete there: Modify on the folder, `DELETE` on an upload address - or `report_web_delete_old: false` |
| `[WARNING]: The report website: index.html was not written - it stayed open somewhere` | The index (or a `latest.html`) was open in a browser - Edge, from the share - the whole time; the next run writes it. Close that tab; a file open for longer: an editor, or a backup holding it |
| `[WARNING]: The report website: report_time_zone ... is not a time zone this execution environment knows` | A misspelt name (`timedatectl list-timezones` prints them: `Europe/Berlin`, `America/New_York`), or an execution environment without the `tzdata` package. The website shows UTC until it is fixed; nothing else changes |
| `uploading ...: HTTP 413` | The page is bigger than the server allows (nginx: `client_max_body_size`) |
| `Message stream modified` on a share, now and then | Kerberos's KRB_AP_ERR_MODIFIED - most often a file server's machine password that just changed (a NetApp SVM rotates it) while AD replicates: tried again by itself (`report_web_retries`). Every time: an alias or address in `report_web_dest`, or a duplicate SPN - [REPORT_SHARE.md](REPORT_SHARE.md#when-something-fails) |
| `WARNING - The report website copy failed: ...` (the job green) | Not published after the retries, or a real error: the email carries the same line at the top. The reason's own row here; `report_web_required: true` makes it fail the job |
| `certificate verify failed` | Set `report_web_ca_path` to the CA that signed the server's certificate |
| `could not reach report_web_host web01... (winrm, port 5986): ...` - `the specified credentials were rejected` | The login: the Report website credential (`DOMAIN\user`), or the account is locked; without that credential, the template's Machine credential is used |
| `could not reach report_web_host ...: ... certificate verify failed` | `report_web_ca_path` (the CA of the server's WinRM certificate), or `report_web_host_cert_validation: ignore` to try it |
| `could not reach report_web_host ...: ... Connection refused` or timed out | WinRM is not on that port (`report_web_host_port`, `_scheme`), or a firewall between AAP and the server |
| `the folder D:\reports is not there on WEB01 (report_web_dest)` | Make the folder on that server; the job makes only the folders inside it |
| `The report website: Access to the path 'D:\reports\...' is denied` | The account has no Modify on the folder (NTFS) |
| `winrm or requests is not installed` | The execution environment has no `pywinrm` (docs/WINDOWS.md, step 2) |
| `report_web_page '...': there is no {x}` | A name that does not exist; the message lists the ones that do |
| A report missing from the index, or a link to a page that is gone | Two jobs wrote the index at the same time and one line was lost (on `report_web_host`, the copy job's whole run counts - "The copy job"); it is back after that template's next run |
| `HTTP 302 Found - the address answers with a redirect to https://...` | The upload address sends the job elsewhere (a login page, another host, `http://`): never followed, so the login is never sent on. Set `report_web_dest` to the address that takes `PUT` itself |
| `'../x.html': not a file name inside report_web_dest` | A page, latest or index name outside the folder (a hand-set `_web_files`, or a kept report): nothing written. The copy job skips that report and goes on |
| The copy job: `WARNING - job 907 '...': its page ... was not copied: ...` | That page failed (the reason's own row here); the other pages are written, and the next run tries the job again first, every run until it works |
| The copy job: `Nothing to copy: no report job kept its report for this job since ...` | No report job finished with `report_web_copy: true` since then: is it in `all.yml`, did the project sync? A report run with Check keeps nothing |
| The copy job: `AAP refused the list of jobs (HTTP 403)` | Its AAP credential's user needs Organization Auditor on the report templates' organizations |
| The copy job: `could not reach report_web_host web01..., a host of this job's inventory` | The template's Machine credential, and that host's connection settings in the inventory - as for your other Windows jobs |
| The copy job: `job 907 (...): its report cannot be read` | The report job's project is newer or older than the copy job's (sync both), or the artifact was cut; the other reports are still copied |
| The report job: `No web page for this run: its report is bigger than report_web_copy_max_kb` | Raise `report_web_copy_max_kb`, or let that template write its pages itself (`report_web_copy: false` on its Variables) |
| The email's button answers *not found* | The copy job has not run since that report: it runs on its schedule (or launch it) |
