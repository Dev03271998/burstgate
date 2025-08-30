# burstgate

[![CI](https://github.com/Dev03271998/burstgate/actions/workflows/ci.yml/badge.svg)](https://github.com/Dev03271998/burstgate/actions/workflows/ci.yml)

![burstgate](assets/hero.png)

burstgate sends weekly store P&L packs to managers as Excel attachments and refuses to send anything until it has re-opened every rendered file and proved that each recipient sees only the stores they were entitled to in the report week. Entitlements are effective-dated, packs are rendered from an analyst-maintained template, and delivery is exactly-once across crashes through a SQLite ledger. All bundled data is synthetic.

## The problem

A retail chain's finance operations team sends weekly P&L packs to 120 store managers, 9 regional managers and the executive team. An analyst filters sheets and attaches them to emails by hand, and leaks happen: a template saved with last week's all-store data in a hidden lookup sheet, a manager who moved store mid-week receiving both stores, a rerun after a crash emailing half the managers twice.

burstgate removes the filtering step and, more importantly, does not trust its own filtering: the gate reads the produced files back.

## How it works

```mermaid
flowchart LR
    F[P&L facts CSV] --> V[Validate<br/>duplicates, unknown stores]
    S[Store master] --> V
    R[Roster with<br/>effective-dated scopes] --> E[Resolve entitlements<br/>as of week end]
    V --> P[Render packs<br/>template + SUM formulas]
    E --> P
    P --> G[Gate: re-open every file,<br/>scan all cells, tie totals]
    G -->|any leak or mismatch| X[Abort: nothing sent]
    G -->|all clean| L[Ledger: verified]
    L --> T[Transport<br/>exactly once]
    T --> L2[Ledger: sent]
```

The run is two-phase. Phase one renders and verifies every pack; if any pack fails, the whole run stops before the first send. Phase two walks the ledger and sends each message once.

- `burstgate.data` loads the fact CSV as `Decimal` and rejects duplicate (store, week, line item) rows and unknown stores. The store master carries region, open and close dates.
- `burstgate.entitle` resolves each person's store set as of the end of the report week from the roster's scopes (store, region or all), merges roles that share an email into one recipient with the union, and reports recipients whose scope is empty.
- `burstgate.render` fills the Data sheet of the analyst's template, writes a per-store Summary with live `SUM` formulas, sets document properties and builds the HTML email with jinja2.
- `burstgate.gate` re-opens each workbook and scans every cell of every sheet (hidden and very hidden included), defined names, comments and headers/footers for any store code from the master (the search pattern is built from the master's own codes, whatever their format) that is outside the recipient's set. It also ties each pack's per-store totals to the source to the cent.
- `burstgate.ledger` keeps (run_id, recipient, attachment sha256) rows in the states rendered, verified, sent, with a deterministic Message-ID per (run_id, recipient).
- `burstgate.transport` has `FakeTransport` (records messages, can crash after k sends), `FileTransport` (writes one .eml per recipient and run, named from the recipient and the run id, so one directory can hold every week) and `SmtpTransport` (smtplib, configured from the environment, never used by tests).
- `burstgate.synth` generates the seeded chain: 120 stores in 9 regions, 52 weeks, 8 line items, a roster, and the planted cases.

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/burstgate demo
.venv/bin/pytest -q
```

A real run, with the roster, fact, store master and template files you maintain:

```bash
burstgate verify --week 2026-W47 --roster roster.csv --facts pnl.csv --template pack.xlsx
burstgate run --week 2026-W47 --roster roster.csv --facts pnl.csv --template pack.xlsx \
  --transport file:out/
burstgate status <run_id>
```

`verify` runs the gate only. `run` with the same inputs resumes an interrupted run: messages already recorded as sent are skipped, and a message the transport accepted before the process died is reconciled from the transport's sent log instead of being sent again (exact for `fake` and `file`; see the SMTP limit under Design decisions). The store master is read from `stores.csv` next to the roster unless `--stores` is given. `--transport smtp` reads its settings from the environment.

## Example output

Output of `burstgate demo` (seed 19, report week 2026-W47):

```text
== Recipients for 2026-W47 (2026-11-16 to 2026-11-22) ==
  executive             4 packs     476 store rows
  regional_manager      8 packs     105 store rows
  store_manager       119 packs     132 store rows
  total               131 packs
  no pack for m071@stores.example.com (M-071): no scope valid on 2026-11-22
  no pack for m099@stores.example.com (M-099): no scope valid on 2026-11-22
  no pack for rm3@regions.example.com (RM-3): no scope valid on 2026-11-22

== Run 0: fact file with a duplicated row ==
  validation failed: pnl_duplicate.csv line 49858: duplicate fact row for store S-005 week 2026-W47 line item labour (first seen on line 2036)
  nothing rendered

== Run 1: dirty template (hidden sheet 'lookup') ==
  GATE FAILED: 131 finding(s) across 131 packs
  LEAK sheet 'lookup' (hidden): 131 packs affected (e.g. exec1@hq.example.com: 1 location(s) name 1 store(s) outside the recipient's set, first: cell A99 holds S-099)
  0 sent

== Run 2: clean template, transport dies after 57 sends ==
  crash: simulated crash after 57 sends
  ledger after crash: rendered 0, verified 74, sent 57

== Run 3: resume the same run ==
  skipped 57 already sent, sent 74 remaining
  ledger after resume: rendered 0, verified 0, sent 131
  rerun of the completed run: sent 0, skipped 131

== Delivery ==
  131 messages, 131 distinct Message-IDs, max 1 per recipient
```

## Design decisions

- **Read the files back.** The gate checks the artefacts that would be attached, not the in-memory filter. A template with a hidden `lookup` sheet is caught by the same scan that would catch any other leak path, including defined names, comments and headers/footers. The cost is rendering everything before sending anything.
- **Two-phase run.** One failing pack blocks every send, including packs that were fine. That is deliberate: a leak in one pack means the template or roster is wrong for all of them.
- **Entitlements as of the week's end.** A manager who moves store on Wednesday gets the new store for that week, and rerunning an earlier week reproduces the earlier scope. Packs for the same email are merged so an acting manager receives one message with the union of stores.
- **Byte-stable packs.** openpyxl writes the wall-clock time on save, so the renderer pins the modified timestamp and zip entry times. Equal content then gives an equal sha256, which lets the ledger key on the hash and detect a pack that changed between runs.
- **Reconcile instead of retry blindly.** A crash after the transport accepted a message but before the ledger recorded it would send a duplicate. The resume asks the transport's sent log for the Message-ID first. SMTP is the exception: its sent log is a local file appended after the server accepts, so a crash in that window still sends the message again.
- **Run id covers the inputs.** The default run id hashes the roster, facts, store master and template with the week, so a corrected fact file for the same week gets a new run id and sends every pack again; pass `--run-id` to keep resuming the old run. Nothing locks a run id, so do not start two runs of the same id at once.
- **Summary totals are formulas without cached values.** openpyxl cannot compute them, so mail previewers and `data_only` readers show blanks until Excel recalculates; the gate evaluates the formulas itself.
- **Decimal throughout.** Totals are compared to the cent; no floating-point sums on the money path.

## Testing

123 tests, all offline, run with `pytest -q`. They cover the planted cases with exact recipient sets (131 packs, the mid-week transfer, the acting regional manager, the closed store), the dirty template, a pack tampered with after verification, crash-and-resume with 57 then 74 sends, reconciliation, Message-ID determinism, the `.eml` attachment hashes against the ledger, store codes in any format (`ST0042`, `S-1042`), a fixed rerun after a dirty-template attempt, and the CLI exit codes and demo narration.

## Project layout

```text
src/burstgate/
  cli.py        typer commands: run, verify, status, demo
  data.py       fact and store master loading and validation
  entitle.py    effective-dated roster resolution
  render.py     XLSX and HTML email rendering
  gate.py       re-read verification of rendered packs
  ledger.py     SQLite delivery ledger
  transport.py  fake, file and SMTP transports
  pipeline.py   two-phase run orchestration
  synth.py      seeded synthetic chain and planted cases
  demo.py       the demo scenarios
  weeks.py      ISO week handling
tests/          pytest suite
```

## License

MIT

## Maintainer

Maintained by **Dev Bhatt**, Senior Data Analyst, with 4+ years of experience in finance and business analytics. His work spans KPI design, reporting automation, Tableau deployment, and predictive modeling, using SQL, Python, and R to support financial forecasting and leadership decisions.

Contact: [bhatt.dev005@gmail.com](mailto:bhatt.dev005@gmail.com).