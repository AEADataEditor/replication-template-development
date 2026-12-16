# Design: Python PII scan at ingest, macro triage, and conditional AI PII check

Date: 2026-12-16

## Intent

The ingest runs a Stata PII scanner (`PII_stata_scan.do`, adapted from
J-PAL) that often fails on large files and takes a long time. The
LLM-based check (`p-pii-checker`, on the self-hosted Ollama runner) is
started by hand today and is expensive. For macroeconomic papers, the
only variables the scanner flags are almost always geographic, and in
macro data geography is aggregated (countries, states), so the
AI check adds nothing.

So:

1. Replace the Stata scanner with a faster Python scanner that does the
   same job (variable names and labels, plus string values).
2. Classify the paper from its manuscript as `macro` or `other`, without
   AI, and record it in `config.yml`.
3. Once both the scan and the classification exist, decide: a macro paper
   whose flagged variables are all aggregate-geographic gets an
   "automated (not AI) assessment" and no AI check; everything else
   starts `p-pii-checker` automatically.
4. Keep the PII text in the report and appendix current as results arrive.

## Goals

- The ingest's PII scan no longer needs Stata, does not fail on large
  files, and covers the common data formats, not only `.dta`.
- The AI PII check runs automatically, except when the automated
  assessment clears the deposit.
- The PII section of `REPLICATION.md` and the appendix always show the
  latest result, without merge conflicts and without manual steps.
- Jira gets a comment for each PII result, whatever it is.

## Non-goals

- Changing the general PII disclaimer in `REPLICATION.md` (the `[NOTE]`,
  J-PAL recommendation and "You remain ultimately responsible" lines).
  Only the generated inclusion text (`{{ pii-summary.md }}` and the
  appendix fragment) changes.
- Changing pii-checker itself (the external `AEADataEditor/pii-checker`
  repository) or the LLM model.
- Any classification beyond `macro` / `other` for now.
- Using AI anywhere in the scan, the classification or the decision.

## Anti-goals

- Skipping the AI check when the case is not clearly macro. Every
  uncertain case (no manuscript, no JEL codes, any non-geographic or
  fine-grained-geographic flag, any value-pattern hit) goes to the AI
  check.
- Committing data values that might be PII to the repository (see
  "Values in committed output").
- Labelling as "not AI" any assessment that used an LLM.

## Current state (what this touches)

- `1-populate-from-icpsr`: parallel step "Run Stata PII scanner" (Stata
  image) runs `automations/16_run_pii_scanner.sh`, which runs
  `PII_stata_scan.do` and writes `generated/pii_stata_output.csv`,
  `generated/PII_stata_scan.log`, `generated/PII_stata_scan_summary.txt`,
  `generated/pii_stata_output.md` (first 20 rows). Skipped when
  `ProcessPii=no`. `w-big-populate-from-icpsr` has no PII step.
- `automations/24_amend_report.sh` builds `generated/pii-summary.md` from
  `PII_stata_scan_summary.txt` ("POTENTIAL PII = 0" → no PII sentence;
  otherwise the `[REQUIRED] {{ CRITICAL }}` sentence; missing → "Check not
  run or no PII found."), fills `REPLICATION.md` through
  `tools/replace_placeholders.py`, and fills
  `template/REPLICATION_appendix.md` (`{{ pii_stata_output.md }}`) into
  `generated/REPLICATION_appendix.md`.
- `tools/replace_placeholders.py` wraps each filled fragment in
  `BEGIN/END GENERATED` markers and on later runs replaces only the text
  between them. `generated/` is committed by `30_cleanup_aux.sh`.
- Sign-off (`aeaready` in `editor-scripts`) re-runs
  `replace_placeholders.py` on `REPLICATION.md` and on the appendix
  template from `generated/`. So whatever is in `generated/` at sign-off
  ends up in the final report. RAs do not edit the generated sections.
- `m-parse-manuscript` (started by `33_trigger_parse_manuscript.sh` at the
  start of both ingest pipelines, in parallel with them; also runnable
  alone) runs `31_parse_manuscript.sh`, which commits `manuscript_parsed/`
  and pushes with `32_pull_push.sh rebase`.
- `p-pii-checker` runs `34_run_pii_checker.sh` on the self-hosted runner,
  commits `generated/pii_checker_results-nodetails.xlsx` and
  `generated/pii_checker_summary.txt`, and posts the summary to Jira. It
  does not touch the report today.

## Approaches considered

- **A. Scan at ingest, decide when the second pipeline finishes
  (chosen).** The Python scan runs in the ingest where the data are
  already unpacked. The manuscript pipeline classifies the paper. A small
  decision step runs at the end of both pipelines, after each has pushed,
  and acts only when both the scan results and the classification are in
  the repository: whichever finishes second decides. No second download,
  no waiting. Cost: if both finish within seconds of each other, the
  decision may run twice (same result, duplicate Jira comment).
- **B. New PII pipeline started by the manuscript pipeline.** Downloads
  the deposit again, scans, decides. Can finish before the ingest fills
  the report, and the ingest's later commit would then overwrite the
  result unless the pipeline polls for the ingest. Rejected.
- **C. Parse the manuscript inside the ingest, serially.** No race, but
  every ingest gets slower by the marker conversion, and manuscripts
  attached later (handled by `m-parse-manuscript` alone) are not covered.
  Rejected.

The user picked A. The `aeaready` finding makes A sufficient: a late
result only has to update files in `generated/`.

## Design

### 1. Python PII scanner (replaces the Stata scanner)

`tools/pii_scan.py`, called by a rewritten
`automations/16_run_pii_scanner.sh` (same name and role, so docs and
links stay put; the step moves from the Stata image to `python:3.12`).

- Same search lists as `PII_stata_scan.do` (`search_strings` matched as
  substrings, `strict_search_strings` matched as whole words), same
  lat/lon pairing rule, matched against variable names and variable
  labels (case-insensitive). Keep the lists in one place inside the tool.
- Value labels: decoded where the format carries them (as the Stata
  scanner does); not a priority.
- String values: for string variables (and decoded labelled ones), the
  scanner also checks values against fixed patterns for direct
  identifiers: e-mail addresses, phone numbers, US SSN-like strings,
  street-address-like strings. A pattern hit flags the variable even if
  its name is innocuous. *(My call: the Stata scanner only reports sample
  values of flagged variables; the user asked that string values be
  searched.)*
- Formats: `.dta`, `.csv`/`.tsv`, `.xlsx`/`.xls`, `.sav`, `.sas7bdat`,
  `.parquet`, `.rds`/`.RData` where a reader is available. Unreadable
  files are listed as "not scanned" with the reason, never abort the scan.
- Large files: names and labels come from metadata (no full read where
  the format allows). Values are read in chunks up to a row limit per
  file (default 100 000 rows, a CLI option). *(My call.)*
- Each flagged variable gets a category from the term that matched:
  `geo-aggregate`, `geo-fine`, or `other`, plus `value-pattern` for
  value hits. Geo-aggregate terms: country, subcountry, state, territory,
  region, province, county, district, municipality, city, census. Geo-fine
  terms: zip, coord, gps, latitude, longitude, lat/lon pairs, address,
  street, house, block, village, compound, community, parish, panchayat,
  precinct, location. Everything else (name, phone, birth, gender, ...) is
  `other`. *(My call; the lists live in the tool and are easy to move.)*
- Outputs in `generated/`:
  - `pii_scan_output.csv`: file, variable, label, matched term, category,
    number of observations, number of unique values. No values.
  - `pii_scan_output.md`: Markdown version for the appendix (all rows if
    short; first N plus a "more rows in the CSV" note otherwise, as today).
  - `pii_scan_summary.json`: counts (files scanned, files not scanned,
    variables, flagged variables per category). The decision step reads
    this.
  - `pii-summary.md`: the ingest-time inclusion text (see section 4).
- `PII_stata_scan.do` and the Stata step are removed from the ingest
  (the `.do` file can stay in the repo for manual use, or be removed: the
  builder checks whether anything else references it).
- `ProcessPii=no` still skips the scan; the decision step then does
  nothing either.
- `w-big-populate-from-icpsr` gains the same scan (it has none today), run
  before `24_amend_report.sh`.

### Values in committed output

The Stata scanner's CSV includes sample values and the most frequent
value of flagged variables, and those get committed and shown in the
appendix. The new committed output carries no values, consistent with
`p-pii-checker`. Sample values (up to 5 per flagged variable) and the
most frequent value go into `pii-scan-full/pii_scan_output.csv`, a
pipeline artifact of the scan step (Bitbucket keeps it 14 days), never
committed: `.gitignore` excludes `pii-scan-full/`. Only the Jira comment
points to the run's Artifacts tab, as `p-pii-checker` does. The report
text and appendix never mention the artifact: the report goes to the
authors, and the editor would otherwise have to remove the reference.
*(Decided by the user.)*

### 2. Macro classification (manuscript pipeline)

`tools/classify_paper.py`, called from `31_parse_manuscript.sh` after the
Markdown conversion. No AI.

- Extracts JEL codes from `manuscript_parsed/` (the "JEL" line on the
  title page or abstract: `JEL Classification: E52, E43`, `JEL codes:`,
  `JEL:`, with commas, semicolons or spaces).
- `macro` when the **first-listed** JEL code is in E (macroeconomics and
  monetary economics) or F3/F4 (international finance and international
  macro). Otherwise `other`. No JEL codes found, or no manuscript: `other`.
  *(My call; the rule and the code list live in the tool.)*
- Writes `generated/paper_class.yml` (`data: macro|other`,
  `jelcodes: E52, E43`, the manuscript checksum it was computed from).
  `31_parse_manuscript.sh` commits it with `manuscript_parsed/`. The
  manuscript pipeline does **not** write `config.yml`: the ingest also
  rewrites and commits `config.yml` concurrently, and `32_pull_push.sh`
  relies on the two pipelines touching disjoint files. *(My call.)*
- The decision step (section 3), which runs only after both pipelines have
  pushed, copies `data:` and `jelcodes:` into `config.yml` and commits it.
  That is when `config.yml` gets the classification, as requested, without
  a concurrent writer. The keys are appended when an existing repo's
  `config.yml` lacks them; the template `config.yml` gets them blank.
- Manual override: an editor sets `data_override: macro|other` in
  `config.yml`; the decision step uses it instead of the tool's result and
  never writes that key. *(My call.)*

### 3. Decision step (`automations/35_pii_triage.sh` + `tools/pii_triage.py`)

Runs at the end of `1-populate-from-icpsr`, `w-big-populate-from-icpsr`
and `m-parse-manuscript`, after their final push.

1. Pull (rebase) to get the other pipeline's commits.
2. Check that both inputs belong to the current round. Every ingest
   records a round id in `generated/pii_scan_summary.json` (the ingest's
   `BITBUCKET_BUILD_NUMBER` and pipeline name). `33_trigger_parse_manuscript.sh`
   passes that round id to `m-parse-manuscript` (`--var pii_round=...`),
   which records it in `generated/paper_class.yml`. Then:
   - In the ingest: decide only if `paper_class.yml` carries this round
     id, or if `33_trigger_parse_manuscript.sh` found the manuscript
     unchanged (exit 3; it then records the round id itself, so the
     existing classification counts as current). Otherwise exit 0: the
     manuscript pipeline is still running and will decide.
   - In `m-parse-manuscript` started by an ingest: decide only if the
     scan summary carries the round id it was given (the ingest has
     pushed). Otherwise exit 0: the ingest will decide.
   - In `m-parse-manuscript` started alone (no round id; a manuscript
     attached later): decide on the latest scan, if one exists.
   This keeps a stale scan or a stale classification from a previous
   round from being used during a re-ingest. *(My call.)*
3. If the decision for the current inputs has already been made
   (`generated/pii_triage.json` exists with the same round id, scan
   checksum and classification), exit 0. This keeps a second run, or a
   re-run of either pipeline with unchanged inputs, from triggering twice.
   The ingest always writes a fresh "pending" `pii-summary.md`, since each
   ingest starts a new round; the decision for that round always comes
   after it.
4. Decide:
   - **No data**: the scan found no data files at all (for instance,
     all data are restricted and not in the deposit). Write a
     `pii-summary.md` that says no data files were found to scan; no AI
     check, no "cleared" claim. *(My call.)*
   - **Cleared**: `data: macro`, every data file was scanned (any file
     listed as "not scanned" blocks clearing), and every flagged variable
     is `geo-aggregate` (zero flags also counts). *(The "not scanned"
     rule is my call, from the anti-goal.)* Write
     `generated/pii-summary.md` with the automated-assessment text, refill
     the PII section of `REPLICATION.md` with `replace_placeholders.py`,
     commit, push, and post the text to Jira.
   - **Unchanged data** (revision rounds): not cleared, a previous round
     already has an AI check result, and no data file was added or
     modified since that check. Compare the two latest public manifests
     (`generated/manifest.YYYY-MM-DD.sha256`, the pair
     `22_compare_manifests.sh` uses), restricted to data files (the
     scanner's formats), reusing `tools/compare_manifests.py`'s
     comparison. Carry the previous AI result forward in
     `pii-summary.md`, with a note that the data files are unchanged since
     the check of DATE. No AI check. Removed files alone do not count as
     a change. *(Decided by the user: rerun everything if even one data
     file changed.)*
   - **AI check**: anything else. Write `generated/pii-summary.md` with
     the "AI check started" text, refill, commit, push, and start
     `p-pii-checker` with `tools/bitbucket_trigger_pipeline.py`
     (`--var jiraticket=...`). Post a short Jira comment saying why.
5. Record the decision in `generated/pii_triage.json` (inputs, rule
   applied, outcome, date) and commit it in the same commit.

A changed manuscript (new `m-parse-manuscript` run) that flips the
classification makes the inputs differ, so the decision runs again.

The ingest-time `pii-summary.md` can only ever be written before the
decision (the decision waits for both pipelines' pushes), so the race in
which an early "pending" text overwrites the final text cannot occur.

### 4. Report text

Only `generated/pii-summary.md` (the `{{ pii-summary.md }}` fragment)
and the appendix fragment change. The surrounding disclaimer stays.

- **Ingest, before the decision**:
  "Our variable-name scan flagged N variables (listed in the appendix). A
  further assessment is pending." Or, with no flags: "Our variable-name
  scan did not flag any variables. A further assessment is pending."
- **Cleared** (wording to be polished in implementation):
  "Automated (not AI) assessment: based on its JEL codes (E52, E43), this
  is a macroeconomic paper. All N variables flagged by our variable-name
  scan refer to aggregate geographic units (country, state, ...), which
  are not considered PII in this context. No further PII check was run."
- **AI check started**: "Our variable-name scan flagged N variables
  (listed in the appendix). An AI-assisted check of the data files is
  under way." *(The final result replaces this, below.)*
- **AI check finished**: `p-pii-checker` now also writes
  `generated/pii-summary.md` (from its counts, not from its Jira summary
  text, which mentions the pipeline artifact; with the existing
  `[REQUIRED] {{ CRITICAL }}` sentence when it flags columns, and the
  "did not identify" sentence when it does not), refills `REPLICATION.md`,
  and commits it with its other files. Its Jira comment stays as is.
- **AI check aborted** (model too slow, exit 3): `pii-summary.md` keeps
  the name-scan result and says the AI check could not run, with the
  `[REQUIRED] {{ CRITICAL }}` sentence if the name scan flagged anything.
- Appendix: `template/REPLICATION_appendix.md` gets
  `{{ pii_scan_output.md }}`, and keeps the old `pii_stata_output.md`
  placeholder in its optional form (`<!-- {{ pii_stata_output.md }} -->`,
  which `replace_placeholders.py` renders as nothing when the file is
  missing). Repos ingested with the Stata scanner and updated with
  `tools/update_tools.sh` then still show their old PII appendix at
  sign-off. `aeaready` needs no change. *(My call.)*
- Repos already in review are not re-scanned or triaged automatically
  when their tools are updated: that would start `p-pii-checker` across
  the backlog. Their next ingest (revision) uses the new flow.
  *(My call.)*

### Pipeline and doc housekeeping (repo conventions)

- New scripts get license headers (`tools/license_headers.py`), doc
  pages under `docs/automations/` and `docs/tools/` with regenerated
  pipeline-caller and source-link blocks (`tools/automation_doc_links.py`,
  `tools/doc_source_links.py`), and unit tests in `tests/`.
- `docs/automations/96-92-16_run_pii_scanner.md`,
  `96-92-34_run_pii_checker.md`, `96-92-31_parse_manuscript.md`,
  `96-92-bitbucket-pipelines.md` and `docs/96-91-pipeline-overview.md`
  describe the new flow.
- New Python dependencies (readers for the formats above) go in
  `requirements.txt` if the ingest steps need them, not in a second list.

## Left to the builder

- Exact regexes for JEL extraction and value patterns, and their tests.
- How `tools/update_config.sh` (or a Python equivalent) writes `data:`
  and `jelcodes:`.
- File layout of `pii_triage.json`, and how its checksum of the scan is
  computed.
- Whether `PII_stata_scan.do` is deleted or kept for manual use (keep its
  license file if kept).
- Exact report wording, within the meaning above.
