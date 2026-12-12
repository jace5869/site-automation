# Portal Zero Trust Tracker

The **Zero Trust** tracker (`/portal/zta`, alias `/portal/zero-trust`, added in 1.152.0) brings executive briefing metrics, weekly pillar review, validator sign-off, immutable change history, and technology ownership into the Site portal. Live data lives in the portal's MySQL report database (`site_reports`); spreadsheets (`.xlsx` and `.csv`) are used only for import and export.

The tab is **off by default** (`portal_zero_trust: false`).

## 1. Setup

### Enable the tab

In `playbooks/group_vars/all.yml` (or extra vars on **Site portal - deploy**):

```yaml
portal_zero_trust: true
```

Attach the **Report database** credential to **Site portal - deploy** (`portal_report_db: auto`, the default) and run **Site portal - deploy**.

### Report database grants

When Zero Trust is off, the portal only needs read-only access (`report_reader`). When `portal_zero_trust: true`, the portal creates and maintains four tables idempotently at startup (`CREATE TABLE IF NOT EXISTS`):

| Table | Purpose |
|---|---|
| `zta_items` | Expected outcomes across the 7 Zero Trust pillars, normalized status + target date, evidence, owner, component tags, and validation fields |
| `zta_technology_owners` | Tools/technologies, service owner, organization, pillars to validate, and transition notes |
| `zta_item_notes` | Timestamped, card-CN-attributed review notes per outcome |
| `zta_audit_log` | Immutable append-only audit log (`INSERT` / `SELECT` only — never `UPDATE` or `DELETE`) |

Grant the portal's database account least-privilege access on those four tables (keep `zta_audit_log` append-only):

```sql
GRANT SELECT, INSERT, UPDATE, CREATE ON site_reports.zta_items TO 'portal_zta'@'%';
GRANT SELECT, INSERT, UPDATE, CREATE ON site_reports.zta_technology_owners TO 'portal_zta'@'%';
GRANT SELECT, INSERT, UPDATE, CREATE ON site_reports.zta_item_notes TO 'portal_zta'@'%';
GRANT SELECT, INSERT, CREATE ON site_reports.zta_audit_log TO 'portal_zta'@'%';
-- Keep read access to existing report tables (AD, NetApp, network map history):
GRANT SELECT, SHOW VIEW ON site_reports.* TO 'portal_zta'@'%';
FLUSH PRIVILEGES;
```

New tables include both workbook columns. For an existing installation, run the line for each missing column as a MySQL admin, then run **Site portal - deploy** and import the workbook again.

```sql
ALTER TABLE site_reports.zta_items ADD COLUMN workbook_notes TEXT NOT NULL DEFAULT ('');
ALTER TABLE site_reports.zta_technology_owners ADD COLUMN key_capabilities TEXT NOT NULL DEFAULT ('');
```

If the portal account cannot add a missing column, import preview lists the affected workbook header under **Not imported** with code **SA-ZTA-01**. The remaining fields still import.

## 2. Roles and security

Zero Trust reuses the existing Site portal card-login roles (`X-SSL-Client-Verify` + `X-SSL-Client-S-DN`) and enforces server-side role checks plus same-origin + `X-Portal-Token` CSRF checks on every `POST` action:

By default, portal viewers can read the tracker. Portal Users (Run) can edit, post notes and import. When both Run lists are empty, viewers can edit. Portal Approvers can validate or revoke independently of Run.

Prepare grants on [Admin > Page access](SITE_PORTAL.md#page-access). To apply the following rules, set `portal_page_access_enforce: true` and run **Site portal - deploy**.

| Capability | Portal role | Settings |
|---|---|---|
| View dashboard, review grid, drawer, audit log, technology & owners, and download exports | **View** on Admin > Page access | Also granted by `portal_zta_read_groups` or Edit |
| Edit outcomes, post notes, and preview/apply `.xlsx` / `.csv` imports | **Edit** on Admin > Page access | Also granted by `portal_zta_write_groups` |
| **Mark as validated** and **Revoke validation** | **Edit** and **Portal Approver** | `portal_approvers` / `portal_approve_groups` |

With enforcement enabled, portal administrators have every tracker permission. For everyone else the tracker starts off until a page grant or settings group applies.

Every edit, note, validation, revocation, and import writes one or more immutable rows to `zta_audit_log` with the UTC timestamp, card CN, outcome ID, field name, old value, new value, and action (`Edit`, `Note`, `Validated`, `Validation revoked`, `Import`).

## 3. Importing spreadsheets (`.xlsx` / `.csv`)

1. Open **Zero Trust** → click **Spreadsheet ▾** → **Import .xlsx / .csv…** (requires Edit access).
2. Select a `.xlsx` workbook or `.csv` file. The portal parses `.xlsx` using Python's standard library (`zipfile` + XML, no extra container packages required) and shows a **Preview**:
   - Per-sheet counts of **New**, **Changed**, **Unchanged**, and **Errors**.
   - **Unmatched columns** (ignored safely).
   - **Bad statuses** with sheet name and row number (must be fixed before applying).
   - 1.157.0: the banner is **red** when 0 outcomes would be saved and **amber** when rows are left out; **Not imported** sheets and the reasons rows are left out (with counts, the most first) are at the top.
3. Click **Apply import** to commit changes transactionally. When no outcome was saved or rows were left out, a red/amber panel stays open with each sheet's counts and one line per reason (missing required columns, half-filled row, unknown pillar, invalid status or target level with example values).
4. An empty **Overview** says why: **No outcomes imported yet** (with an Import button) or **0 of N outcomes match this scope** (with Clear scope).

### Matching, status normalization, and preservation rules

- **Match key:** normalized `Operational Activity` + `Expected Outcome` (case-insensitive, collapsed whitespace). Re-importing the same file is idempotent (`0` new, `0` changed).
- **Sheets recognized:** `All_Pillars`, one sheet per pillar (`Users`, `Application & Workload`, `Device`, `Data`, `Automation & Orchestration`, `Network & Environment`, `Visibility & Analytics`), and `Technology_Owners`. A sheet or Pillar cell may add the word "Pillar" (`Users Pillar`), and a name Excel cut to 31 characters (`Automation & Orchestrat Pillar`) counts when it is the start of exactly one pillar's name. An `All Pillars` sheet needs a **Pillar** column. A target level with extra words counts when it names one level only (`Target ZT`, `T`, `Advanced ZT`, `A`).
- **Status normalization:** splits embedded target dates from base statuses — for example, `Planned (Q2 FY27)` becomes status `Planned` and target date `Q2 FY27`. Valid base statuses are `Fully Met`, `Partially Met`, `Planned`, `Not Implemented`, `Not Applicable`, or blank (`Unpopulated`).
- **Never overwritten by import:** `validated`, `validated_by`, `validated_at`, `validation_note`, and `zta_item_notes` are never altered by spreadsheet imports.

## 4. Exporting

Use **Spreadsheet ▾** (or the quick buttons above the review table):

- **Export full workbook (`.xlsx`)**: writes `All_Pillars`, all 7 per-pillar sheets, and `Technology_Owners` in the exact column layout that round-trips cleanly on re-import.
- **Export filtered view (`.xlsx` or `.csv`)**: exports only the outcomes matching the active Pillar review filters (pillar, status, target level, validation state, technology, service owner, component, and search query).

## 5. Views and drill-down

- **Overview:** 4 briefing-ready KPI cards (Expected outcomes, Populated %, Validated % = populated AND validated, Target vs Advanced completion) and a unified 7-pillar matrix showing each pillar's stacked status bar, validation coverage bar directly underneath, and validation gap link. Every card, bar segment, and gap pill opens **Pillar review** with those filters encoded in the URL.
- **Pillar review:** pillar tabs, instant client-side search and 6 facet filters across 300+ outcomes, and a slide-over detail drawer with inline editing, validation sign-off/revocation, notes feed, and per-item history tab. People with Edit access can edit **MJ Notes** in Details. Edits are audited and preserve validation sign-off.
- **Audit log:** global append-only history filterable by card identity, pillar, action, and UTC date range.
- **Technology & owners:** tool inventory with service owner/org, pillars to validate, **Key Capabilities to Validate**, dependent outcome drill-down links, and per-tool validation progress bar.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| The web server refuses the upload with HTTP 413. | Check the **Site portal - deploy** summary for [SA-PORTAL-49](SITE_PORTAL.md#sa-portal-49). Set `client_max_body_size 25m;` in the hand-written `/portal/` block. Restart the nginx container after editing a single-file mount. |
