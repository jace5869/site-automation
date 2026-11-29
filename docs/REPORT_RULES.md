# Report Layout & Behaviour Rules (`site-automation`)

Short, enforceable rules for **all** web and email reports produced by `site_email` and report filter plugins (`plugins/filter/*`).

---

## R1 — Fixed Section Order
Every report renders in the exact same top-to-bottom order:
1. **At a glance** (`.srv-glance` / `.tiles`) — KPI summary strip on top, never buried below tables or narrative.
2. **Servers** (`details.srv-sec` with `table.srv-tbl` — or `[data-cert-rollup]` / `[data-chrome-bar]` for certificate rollup and native cluster/network views).
3. **Cross-server summaries** (`details.sec[data-role="summary"]`) — aggregated across servers only.
4. **Notes & footer** (`details.sec[data-role="notes"]` -> `<footer>`) — scope, caveats, and job metadata.

No `Start here`, `Not read`, or `How this was read` section may appear above `At a glance` or `Servers`.

- **Render test (HTML markers):** Inside `<main>`, verify DOM index order: `.srv-glance` (or `.tiles`) < `details.srv-sec` (or `[data-cert-rollup]` / `[data-chrome-bar]`) < all `details.sec[data-role="summary"]` < all `details.sec[data-role="notes"]` < `footer`. Fail if any section appears out of order or if `Start here` / `Not read` precedes `Servers`.

---

## R2 — Per-Server Facts Live Inside That Server's Expand Row
All per-host facts belong inside that host's `tr.xr > td.srv-xd`, grouped under small sub-headings (`<section class="srv-sub"><h4 class="srv-sub-h">... <span class="count">N</span></h4>...`):
- `Findings` (blocks/denials, drift, service faults)
- `Changes to approve` (with inline `Why`, `What it does`, and `Approve makes this` badge)
- `Held back for a person` (and `For a person`)
- `Kept: needed by Ansible`
- `Trust database` / service state (`active`, `mode`, `enabled`, `version`, `auditd`, `db_max_size`, `estimate`)
- `Journal` / `Not read` / `ACT old copies`

Never emit per-host flat sections or duplicate per-host tables below `Servers` (`The hosts`, `The trust database`, `Not read`, `Approve makes these`, `<host>: fapolicyd's journal`, or `<host>: ...` bullet lists).

- **Render test (HTML markers):** Inside `tr.xr td.srv-xd`, verify grouped blocks use `<section class="srv-sub"><h4 class="srv-sub-h">`. Below `details.srv-sec`, fail if any `details.sec > summary h2` matches per-host dump titles (`The hosts`, `The trust database`, `Not read`, `Approve makes these`, `*: fapolicyd's journal`), or if `>= 50%` of `ul.lines > li` entries start with `<hostname>:` or `<hostname> -`.

---

## R3 — Never an Empty Expand Row
Every row in `table.srv-tbl` obeys one of three strict states:
1. **Clean `OK` server** (`0` findings, `0` changes, `0` held/kept/notes): **one single table line, NO expand arrow**, and NO `tr.xr` sibling.
2. **`Not reached` / `Not checked` server** (`status="unknown"`, never green or amber): has expand arrow opening to **Why** (exact reachability/auth/module error) **+ Fix** (`What to do:` concrete remediation, optional read-only check command with `Copy`). Never "No findings".
3. **Server with any finding, change, held-back, kept, or note item**: has expand arrow (`button.xb`) opening to its grouped `.srv-sub` / `.srv-finding` items — never `.srv-ok` ("No findings recorded.").

- **Render test (HTML markers):**
  - Every `tr` containing `button.xb` must have an immediately following `tr.xr` containing `>= 1` `.srv-finding`, `.srv-sub`, or `.srv-unreached` block and **zero** `.srv-ok` or `"No findings"` text.
  - Every clean row `tr.r-ok[data-expandable="0"]` must have **no** `button.xb` and **no** `tr.xr` sibling.
  - Every `tr.r-unknown` expand row must contain both `.srv-ev` (Why) and `.srv-fix` (Fix).

---

## R4 — Below `Servers`: Cross-Server Summaries Only, Grouped by Item, Collapsed With a Count
Sections below `Servers` exist solely for cross-server aggregation (e.g., `Changes to approve`, `Held back for a person`, `For a person`, `Kept: needed by Ansible`, `Trust database summary`, `ACT old copies`):
- Every summary `<summary>` shows a numeric count pill (`<span class="count">N</span>`) inside `h2`.
- Repeated items across hosts are **grouped by item/rule/reason** with a host count badge and collapsed expand to affected hosts (`<details class="grp-item"><summary>... <span class="grp-cnt">N servers &#9656;</span></summary>...</details>`), never repeated flat per host.
- Only the primary actionable summary (e.g. `Changes to approve` when `N > 0`) may start `open`; all secondary/informational summaries and `Notes` start **collapsed** (`<details class="card sec">` without `open`).

- **Render test (HTML markers):**
  - Every `details.sec` after `details.srv-sec` has `summary h2 .count` with an integer.
  - Secondary summary sections and `Notes` (`[data-role="notes"]`) do **not** carry the `open` attribute.
  - Grouped items use `<details class="grp-item">` (without `open` by default), containing `.grp-cnt` and `.grp-hosts`.

---

## R5 — Any List Over 5 Items = Table or Collapsed Group
Never render a flat uncollapsed bullet list (`<ul class="lines">` or plain `<ul>`/`<ol>` in `.body`) with more than **5** `<li>` items. Lists of 6+ items must be rendered as either:
- a sortable/filterable `.tw > table` (with column kinds and `Filter` input past 8 rows), or
- collapsed `<details class="grp-item">` groups (each with item title + count).

- **Render test (HTML markers):** For every `<ul class="lines">` (and every direct `ul`/`ol` inside `.body` other than `.passed`, `.glance`, `.nav`, `.grp-hosts`), assert `len(li) <= 5`. Fail on any flat `ul.lines` with `> 5` items.

---

## R6 — One-Line Explanation, Long Text Behind `▸ details`
Lead prose (`.body > p`), why/effect descriptions, and inline notes stay to **one concise line** (`<= 160` characters, single line, no multi-sentence walls of text). Extended guidance, workflow instructions, or caveats live behind a closed `<details class="more-det"><summary>&#9656; details</summary>...</details>` (or `.snm`).

- **Render test (HTML markers):** For every visible `<p>` directly inside `.body` or `.snote > p` / `.srv-note` (excluding content inside a closed `<details>`), assert `len(stripped_text) <= 160` and `"\n" not in stripped_text`. Long instructions (`> 160` chars) must reside inside a closed `<details class="more-det">` or `<details class="snm">`.

---

## R7 — Consistent Semantics Across Reports, Looks, and Email
- Multi-host web reports use unified `server_view` (or `cert_rollup` / `chrome_view`) with icon + word status chips, `low` never styled amber (`warning`), `unknown` never styled green (`ok`) or amber (`warning`), and `At a glance` counts matching `tr[data-sev]` counts.
- `Copy` buttons (`.code .copy`) appear **only** on read-only check commands — never on `.srv-fix` prose or unapproved change/rule proposals.
- Email templates (`report.html.j2`, `report_command.html.j2`, `report_portal.html.j2`, `report_glass.html.j2` email mode) obey the same R1 order, R5 `<= 5` bullet cap, and R6 one-line explanation rule (using static tables/summaries without JS).

- **Render test (HTML markers):** Assert presence of `.srv-glance` + `table.srv-tbl` (or `[data-cert-rollup]` / `[data-chrome-bar]`) in web looks; assert **zero** `button.copy` inside `.srv-fix` or unapproved rule blocks; assert `At a glance` totals match `tbody tr[data-sev]` counts; in email HTML, verify R1 section sequence and `len(li) <= 5`.

---

## R8 — Look, Theme, Responsive & No-JS Parity
- Every report renders cleanly in **atlas** and **brief** (and `ops`/`glass`), **light** and **dark** (`?theme=light|dark`, `data-theme`, `prefers-color-scheme`), at **1280 px** and **800 px** with **zero horizontal page overflow**.
- Expandable server rows, grouped summary items, and `▸ details` blocks operate natively via `<details>`/`<summary>` even when JavaScript is disabled.

- **Render test (HTML markers & headless browser):** In headless Chrome at `1280px` and `800px` (`light` and `dark`), assert `document.documentElement.scrollWidth <= document.documentElement.clientWidth`. With JS stripped or `:not(.js)`, verify `<details class="srv-det">`, `<details class="grp-item">`, and `<details class="more-det">` remain accessible in DOM.

---

## Render-Test Verification Summary

| Rule | HTML Marker / Selector | Pass Condition | Fail Trigger |
| :--- | :--- | :--- | :--- |
| **R1** | `<main>` child order | `.srv-glance` < `details.srv-sec` < `[data-role="summary"]` < `[data-role="notes"]` < `footer` | Summary/notes/`Start here`/`Not read` before servers; missing `At a glance` |
| **R2** | `tr.xr td.srv-xd .srv-sub`, `details.sec` below `Servers` | Host facts in `.srv-sub > h4.srv-sub-h`; summaries cross-server only | `The hosts`, `The trust database`, `Not read`, `Approve makes these`, or `>=50%` `host: ...` lines below `Servers` |
| **R3** | `tr[data-expandable]`, `button.xb`, `tr.xr` | Clean `OK` has no `.xb` & no `tr.xr`; `Not reached` has `.srv-ev` + `.srv-fix`; no `.srv-ok` inside `tr.xr` | Empty expand, `"No findings recorded."` inside `tr.xr`, or `Not reached` lacking `.srv-fix` |
| **R4** | `details.sec` after `Servers`, `details.grp-item` | Every summary `h2` has `.count`; secondary summaries & `Notes` lack `open`; items use closed `details.grp-item` | Secondary/info sections `open` by default, missing `.count`, or ungrouped host-repeated rows |
| **R5** | `ul.lines > li` (and `.body > ul > li`) | `count(li) <= 5` | Any flat list with `6+` items |
| **R6** | `.body > p`, `.snote > p`, `.srv-note`, `details.more-det` | Visible intro `p` `<= 160` chars, single line; long text inside closed `details.more-det`/`snm` | Multi-sentence or `> 160` char visible paragraph without fold |
| **R7** | `.srv-glance`, `.code .copy`, `.srv-fix`, `tr[data-sev]` | Zero `.copy` on `.srv-fix`/proposals; tile totals match `tr[data-sev]`; `low` != `warning` | `Copy` on fix/proposal, mismatched counts, or missing `server_view` on multi-host web report |
| **R8** | `scrollWidth <= clientWidth`, `<details>` | Zero overflow at `1280` & `800` light/dark; native `<details>` works without JS | `scrollWidth > clientWidth` or JS-only inaccessible content |
- R9 (test): a server row says OK / no findings while any section of the report lists an item for that host = FAIL (field: STIG recheck 11/29).
