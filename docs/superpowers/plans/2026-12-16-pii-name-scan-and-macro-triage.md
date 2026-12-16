# PII name scan and macro triage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the Stata PII scanner with a Python scanner at ingest, classify the paper as macro/other from its JEL codes, and decide automatically whether the AI PII check (`p-pii-checker`) runs, keeping the PII text in the report current.

**Architecture:** `tools/pii_scan.py` runs in the ingest's parallel scan step and writes committed, value-free results to `generated/` (values go to the `pii-scan-full/` artifact). `tools/classify_paper.py` runs in `m-parse-manuscript` and writes `generated/paper_class.yml`. `tools/pii_triage.py` (via `automations/35_pii_triage.sh`) runs after the final push of both pipelines and decides only when the scan and the classification carry the same round id; it writes `generated/pii-summary.md`, refills `REPLICATION.md`, updates `config.yml`, and may start `p-pii-checker`.

**Tech Stack:** bash, Python 3.12 (stdlib `unittest`), pandas + pyreadstat + openpyxl + pyarrow + pyreadr for reading data, Bitbucket Pipelines.

**Spec:** `docs/superpowers/specs/2026-12-16-pii-name-scan-and-macro-triage-design.md`

## Global Constraints

- Follow `CLAUDE.md`: thin `automations/NN_*.sh` + logic in `tools/*.py`; no inline `python3 -c`; tests in `tests/test_<script>.py` (unittest, runnable as `python3 tests/test_<script>.py`, `sys.path.insert` to `tools/`).
- Every new script gets its license header from `python3 tools/license_headers.py` (never by hand).
- Every new/renamed automation gets `docs/automations/96-92-<stem>.md`; every new tool gets `docs/tools/analysis/96-90-<stem>.md`; both listed in `docs/myst.yml`; generated blocks from `python3 tools/automation_doc_links.py` and `python3 tools/doc_source_links.py`. No testing content in `docs/`.
- No data values in any committed file. Values only in `pii-scan-full/` (artifact, `.gitignore`d).
- The report text (`generated/pii-summary.md`, appendix fragment) never mentions pipeline artifacts or the Artifacts tab. Only Jira comments do.
- Do not change the general PII disclaimer in `REPLICATION.md` (the `[NOTE]`, J-PAL and "You remain ultimately responsible" lines).
- No AI in scan, classification or decision. The cleared text must say "Automated (not AI) assessment".
- Round id: `${BITBUCKET_BUILD_NUMBER:-local}` of the ingest run.
- Data-reading dependencies go in a new top-level `requirements-piiscan.txt` (precedent: `requirements-manuscript.txt`), installed only by the steps that scan. Do not add them to `requirements.txt`.

## Review Focus

- A data file the readers choke on (corrupt `.dta`, password-protected `.xlsx`, `.csv` with odd encoding) must be listed as not scanned and must block "cleared", never abort the scan. → Task 2 test `test_unreadable_file_listed_not_scanned`; Task 5 test `test_not_scanned_blocks_cleared`.
- A re-ingest where the manuscript pipeline finishes first must not decide on the previous round's scan. → Task 5 test `test_round_mismatch_does_not_decide`.
- A manuscript with JEL codes written as `JEL Classification Numbers: E52; E43` or across a line break, or no manuscript at all. → Task 3 tests `test_jel_variants`, `test_no_manuscript_is_other`.
- A huge CSV (millions of rows): the value check must stop at the row limit, names must still be complete. → Task 2 test `test_row_limit_bounds_value_scan`.
- Triage run twice for the same round (both pipelines finish together) must not start `p-pii-checker` twice. → Task 5 test `test_second_run_same_inputs_is_noop`.

---

### Task 1: Search terms and categories (`tools/pii_scan.py`, pure part)

**Files:**
- Create: `tools/pii_scan.py`
- Test: `tests/test_pii_scan.py`

**Interfaces:**
- Produces:
  - `SEARCH_STRINGS: list[str]` and `STRICT_SEARCH_STRINGS: list[str]`, copied verbatim from `global search_strings` / `global strict_search_strings` in `PII_stata_scan.do`.
  - `GEO_AGGREGATE = {"country","subcountry","state","territory","region","province","county","district","municipality","city","census"}`; `GEO_FINE = {"zip","coord","gps","latitude","longitude","lat/lon","address","street","house","block","village","compound","community","parish","panchayat","precinct","location","loc"}`.
  - `match_term(name: str, label: str) -> str | None` — first matching term; substring match for `SEARCH_STRINGS`, whole-word match (split on non-alphanumerics and `_`) for `STRICT_SEARCH_STRINGS`; case-insensitive; name checked before label.
  - `latlon_pairs(names: list[str], labels: list[str]) -> set[int]` — indices flagged by the Stata lat/lon rule (exact `lat` + `lon` names anywhere; or `lat` in name/label with `lon` in the previous or next variable's name/label).
  - `category(term: str) -> str` — `"geo-aggregate"`, `"geo-fine"` or `"other"` (`"region"`/`"province"` are in `GEO_AGGREGATE` although they are not search strings today).

- [ ] **Step 1: Write the failing tests**

```python
class TestTerms(unittest.TestCase):
    def test_substring_and_strict(self):
        self.assertEqual(pii_scan.match_term("hh_village_id", ""), "village")
        self.assertEqual(pii_scan.match_term("son", ""), "son")
        self.assertIsNone(pii_scan.match_term("season", ""))      # strict "son" is whole-word only
        self.assertEqual(pii_scan.match_term("v12", "Respondent phone"), "phone")
    def test_categories(self):
        self.assertEqual(pii_scan.category("country"), "geo-aggregate")
        self.assertEqual(pii_scan.category("zip"), "geo-fine")
        self.assertEqual(pii_scan.category("name"), "other")
    def test_latlon(self):
        self.assertEqual(pii_scan.latlon_pairs(["id", "lat", "lon"], ["", "", ""]), {1, 2})
        self.assertEqual(pii_scan.latlon_pairs(["latitude_x", "longitude_x"], ["", ""]), {0, 1})
```

Also assert `set(STRICT_SEARCH_STRINGS) == {"url","son","dob","loc"}` and that `"zip"` and `"village"` are in `SEARCH_STRINGS`.

- [ ] **Step 2: Run, expect ImportError** — `python3 tests/test_pii_scan.py`
- [ ] **Step 3: Implement the functions above in `tools/pii_scan.py`** (stdlib only; readers come in Task 2). Note: `category("lat/lon")` is `"geo-fine"`.
- [ ] **Step 4: Run, expect PASS** — `python3 tests/test_pii_scan.py`
- [ ] **Step 5: Commit** — `git add tools/pii_scan.py tests/test_pii_scan.py && git commit -m "pii_scan: search terms and categories from the Stata scanner"`

### Task 2: Readers, value patterns, outputs, CLI (`tools/pii_scan.py`)

**Files:**
- Modify: `tools/pii_scan.py`
- Create: `requirements-piiscan.txt` (`pandas`, `pyreadstat`, `openpyxl`, `xlrd`, `pyarrow`, `pyreadr`)
- Test: `tests/test_pii_scan.py` (skip reader tests with `unittest.skipUnless` when pandas/pyreadstat are missing, as `tests/test_run_pii_checker.py` does for openpyxl)

**Interfaces:**
- Consumes: Task 1 functions.
- Produces:
  - `VALUE_PATTERNS: dict[str, re.Pattern]` with keys `"email"`, `"phone"`, `"ssn"`, `"street-address"`.
  - `scan_file(path: str, row_limit: int) -> tuple[list[dict], str | None]` — returns (flag rows, error). Flag row keys: `file, variable, label, term, category, n_obs, n_unique, samples (list[str], ≤5), most_frequent`. A value-pattern hit gives `term=<pattern key>`, `category="value-pattern"`. Error is a one-line reason when the file could not be read (rows then empty).
  - `scan_dir(root: str, row_limit: int) -> dict` — summary: `{"round": str, "files_scanned": int, "files_not_scanned": [{"file", "reason"}], "variables": int, "flagged": {category: count}, "flags": [rows without samples/most_frequent]}`.
  - CLI: `pii_scan.py DIRECTORY [--row-limit 100000] [--round ID] [--output-dir generated] [--full-dir pii-scan-full] [--md-rows 20]`. Writes `generated/pii_scan_output.csv` (no values), `generated/pii_scan_output.md` (via `tools/csv2md.py`'s function if importable, else same Markdown table format; first `--md-rows` rows + "More than N rows in the output, only showing the first N" note), `generated/pii_scan_summary.json`, `generated/pii-summary.md` (ingest text below), `pii-scan-full/pii_scan_output.csv` (with `samples` and `most_frequent`). Exit 0 even with unreadable files.
  - `ingest_text(summary: dict) -> str`: flags > 0 → `"Our variable-name scan flagged N variables (listed in the appendix). A further assessment is pending."`; 0 → `"Our variable-name scan did not flag any variables. A further assessment is pending."`; no data files → `"No data files were found in the deposit to scan."`
- Formats: `.dta`, `.sav`, `.sas7bdat` via pyreadstat (`metadataonly=True` for names/labels; `row_limit` for values; apply value labels to get decoded strings); `.csv`/`.tsv` via pandas `nrows=row_limit`, header read separately; `.xlsx`/`.xls` via pandas `nrows`; `.parquet` via pyarrow schema + first batches; `.rds`/`.rdata`/`.rda` via pyreadr (whole file; skip with reason when over 2 GB). Value checks on object/string columns only, values longer than 3 characters (Stata's `string_length`).

- [ ] **Step 1: Write the failing tests** (data files built in a `tempfile.TemporaryDirectory`):
  - `test_csv_name_and_value_flags`: CSV with columns `country, gdp, contact`; `contact` holds `a@b.org`. Expect flags `country`→`geo-aggregate`, `contact`→`value-pattern`/`email`; `gdp` not flagged.
  - `test_dta_labels`: `.dta` written with `pyreadstat.write_dta` with variable `v1` labelled `"Village of residence"` → flagged `village`, `geo-fine`.
  - `test_unreadable_file_listed_not_scanned`: a file `bad.dta` containing `b"not stata"` → `files_not_scanned` has it with a non-empty reason; scan of the other files still completes.
  - `test_row_limit_bounds_value_scan`: CSV of 1 000 rows where row 600 holds an e-mail; `row_limit=500` → no `value-pattern` flag; `row_limit=1000` → flagged.
  - `test_outputs_have_no_values`: run `main([...])`; `generated/pii_scan_output.csv` and `pii_scan_summary.json` do not contain `a@b.org`; `pii-scan-full/pii_scan_output.csv` does.
  - `test_ingest_text`: the three texts above, exactly.
- [ ] **Step 2: Run, expect failures** — `python3 tests/test_pii_scan.py`
- [ ] **Step 3: Implement** `scan_file`, `scan_dir`, `ingest_text`, `main`, and `requirements-piiscan.txt`.
- [ ] **Step 4: Run, expect PASS** in a venv with `requirements-piiscan.txt` installed (`python3 -m venv /tmp/.../venv && .../pip install -r requirements-piiscan.txt`), then without it (reader tests skipped, Task 1 tests pass).
- [ ] **Step 5: Commit** — `git commit -m "pii_scan: readers, value patterns and outputs"` (files: `tools/pii_scan.py`, `tests/test_pii_scan.py`, `requirements-piiscan.txt`)

### Task 3: Paper classification (`tools/classify_paper.py`)

**Files:**
- Create: `tools/classify_paper.py`
- Test: `tests/test_classify_paper.py`

**Interfaces:**
- Produces:
  - `extract_jel(text: str) -> list[str]` — codes after `JEL` (`JEL:`, `JEL codes:`, `JEL Classification:`, `JEL Classification Numbers:`, `JEL classification codes`), separated by commas, semicolons, spaces or one line break; code pattern `[A-Z][0-9]{1,2}`; order preserved, duplicates dropped.
  - `classify(codes: list[str]) -> str` — `"macro"` when `codes[0]` starts with `E`, `F3` or `F4`; else `"other"`; empty → `"other"`.
  - CLI: `classify_paper.py [--manuscript-dir manuscript_parsed] [--round ID] [--output generated/paper_class.yml]`. Reads all `*.md` under the dir; writes YAML `data: macro|other`, `jelcodes: "E52, E43"` (empty string if none), `round: ID`, `manuscript_sha256:` (sha256 of the concatenated Markdown, empty if none). `--round` defaults to the `round` in `generated/pii_scan_summary.json` if present, else empty. Missing dir → `other`.

- [ ] **Step 1: Write the failing tests**
  - `test_jel_variants`: `"JEL Classification Numbers: E52; E43"` → `["E52","E43"]`; `"JEL codes: E3,\nF41"` → `["E3","F41"]`; `"JEL: C32 E52"` → `["C32","E52"]`.
  - `test_classify`: `["E52","C32"]`→macro; `["F41"]`→macro; `["F14","E52"]`→other; `["C32","E52"]`→other; `[]`→other.
  - `test_no_manuscript_is_other`: `main(["--manuscript-dir", missing, "--round", "7", "--output", out])` → YAML has `data: other`, `round: '7'`.
  - `test_round_from_scan_summary`: with `generated/pii_scan_summary.json` holding `"round": "42"` and no `--round`, output has `round: '42'`.
- [ ] **Step 2: Run, expect failures** — `python3 tests/test_classify_paper.py`
- [ ] **Step 3: Implement** with PyYAML (already in `requirements.txt`).
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** — `git commit -m "classify_paper: macro/other from JEL codes"`

### Task 4: Ingest wiring (scan step, report, appendix, manuscript hooks)

**Files:**
- Modify: `automations/16_run_pii_scanner.sh` (replace Stata call with `python3 tools/pii_scan.py "$directory" --round "${BITBUCKET_BUILD_NUMBER:-local}"`; keep the `SkipProcessing`/`ProcessPii` guards and usage text)
- Modify: `automations/24_amend_report.sh:96-114` (drop the `PII_stata_scan_summary.txt` branch; if `$indir/pii-summary.md` exists keep it, else write `"Check not run or no PII found."` as today)
- Modify: `template/REPLICATION_appendix.md:59` → `{{ pii_scan_output.md }}` plus a line `<!-- {{ pii_stata_output.md }} -->`
- Modify: `.gitignore` (add `pii-scan-full/` next to `pii-checker-full/`)
- Modify: `bitbucket-pipelines.yml`: step "Run Stata PII scanner" → name "Run PII scanner", `image: python:3.12`, script adds `pip install -r requirements-piiscan.txt`, artifacts `generated/**` and `pii-scan-full/**`. In `w-big-populate-from-icpsr` "Download and commit", add `pip install -r requirements-piiscan.txt` and `./automations/16_run_pii_scanner.sh $projectID` before `24_amend_report.sh`. In `m-parse-manuscript`, add variable `pii_round` (default `""`).
- Modify: `automations/33_trigger_parse_manuscript.sh` — pass `--var "pii_round=${BITBUCKET_BUILD_NUMBER:-local}"`; in the "not needed" branch (exit 3 from `--needs-conversion`) and when there is no Jira ticket, run `python3 tools/classify_paper.py --round "${BITBUCKET_BUILD_NUMBER:-local}"` so `generated/paper_class.yml` carries this round (the ingest commits `generated/`).
- Modify: `automations/31_parse_manuscript.sh` — before every `exit 0` and after conversion, run `python3 tools/classify_paper.py ${pii_round:+--round "$pii_round"}` and commit `generated/paper_class.yml` with `20_commit_code.sh ... notag` (before the existing `git checkout -- generated` / `git clean` lines, which must not wipe it: commit first).
- Delete: `PII_stata_scan.do` and `licenses/MIT-J-PAL-stata_PII_scan.txt` only if `grep -rn PII_stata_scan` finds no other user (deploy workflow, `tools/update_tools.sh`, docs); otherwise keep both and note it. Update README "License" list accordingly.
- Test: `tests/test_31_parse_manuscript.py`, `tests/test_33_trigger_parse_manuscript.py` (extend: `paper_class.yml` written with the round; `--var pii_round=` passed to the trigger stub)

- [ ] **Step 1: Extend the two shell-script tests** (failing): `test_not_needed_writes_paper_class_with_round` (33, `BITBUCKET_BUILD_NUMBER=9` → `round: '9'`), `test_trigger_passes_pii_round` (33), `test_classification_committed` (31, `pii_round=9` → committed `generated/paper_class.yml` with `round: '9'`).
- [ ] **Step 2: Run, expect failures** — `python3 tests/test_31_parse_manuscript.py; python3 tests/test_33_trigger_parse_manuscript.py`
- [ ] **Step 3: Make the script, template, `.gitignore` and pipeline edits above.**
- [ ] **Step 4: Run both tests plus `python3 tests/test_replace_placeholders.py`, expect PASS.** Manually: `./automations/16_run_pii_scanner.sh <dir with a csv>` writes the four `generated/` files and `pii-scan-full/`; `./automations/24_amend_report.sh` then shows the ingest text in `generated/REPLICATION-filled.md`.
- [ ] **Step 5: Commit** — `git commit -m "Run the Python PII scan at ingest; classify the paper in m-parse-manuscript"`

### Task 5: Decision logic (`tools/pii_triage.py`)

**Files:**
- Create: `tools/pii_triage.py`
- Test: `tests/test_pii_triage.py`

**Interfaces:**
- Consumes: `generated/pii_scan_summary.json` (Task 2), `generated/paper_class.yml` (Task 3), `generated/data-list.YYYY-MM-DD.sha256` (from `03_list_data_files.sh`; parsed with `compare_manifests.parse_manifest`), `config.yml` key `data_override`, `generated/pii_checker_report.md` (Task 6), `generated/pii_triage.json` (own previous state), `run_pii_checker.pipeline_run` for the Jira link.
- Produces:
  - `decide(scan: dict, cls: dict, override: str | None, prev: dict | None, data_changed: bool, have_ai_result: bool) -> str` — one of `"wait"`, `"noop"`, `"no-data"`, `"cleared"`, `"unchanged"`, `"ai-check"`. Order: `wait` if `scan["round"] != cls["round"]`; `noop` if `prev` has the same `round`, `scan_sha256`, `data` (the key used is the effective class: override or tool); `no-data` if `files_scanned == 0` and no `files_not_scanned`; `cleared` if effective class is `macro`, `files_not_scanned` empty, and every flag category is `geo-aggregate`; `unchanged` if `have_ai_result` and not `data_changed`; else `ai-check`.
  - `data_changed(previous_list: str | None, current_list: str) -> bool` — True if `previous_list` is None or any checksum in the current data list is absent from the previous one (removals alone → False).
  - `report_text(outcome, scan, cls, ai_report: str | None, ai_date: str | None) -> str`:
    - `cleared`: `"Automated (not AI) assessment: based on its JEL codes ({jelcodes}), this is a macroeconomic paper. All {n} variables flagged by our variable-name scan refer to aggregate geographic units ({terms}), which are not considered PII in this context. No further PII check was run."` With 0 flags: `"Automated (not AI) assessment: based on its JEL codes ({jelcodes}), this is a macroeconomic paper, and our variable-name scan did not flag any variables. No further PII check was run."` With `data_override`, replace "based on its JEL codes (...)" by "as classified by the data editor".
    - `no-data`: Task 2's no-data text.
    - `unchanged`: `ai_report` + `"\n\nThe data files have not changed since this check was run on {ai_date}."`
    - `ai-check`: `"Our variable-name scan flagged {n} variables (listed in the appendix). An AI-assisted check of the data files is under way."` (0 flags: `"Our variable-name scan did not flag any variables. An AI-assisted check of the data files is under way."`)
  - CLI `pii_triage.py [--generated generated] [--config config.yml] [--report REPLICATION.md]`: on `wait`/`noop` print why, exit 0, change nothing. Otherwise write `generated/pii-summary.md`, set `data:` and `jelcodes:` in `config.yml` (append keys if missing; never touch `data_override`), refill the report by calling `replace_placeholders` functions in-process (`--infile REPLICATION.md --indir generated --outfile REPLICATION.md` semantics), write `generated/pii_triage.json` (`round, scan_sha256, data, outcome, date, data_list` — `data_list` = current data-list file name when outcome is `ai-check`, else carried from `prev`), print the outcome on line 1 and a Jira comment text on the following lines (the Jira text adds, for any flagged scan, "Sample values: Artifacts tab of the PII scan step of {pipeline_run} until {date}" using the scan's round as build number). Exit 0.

- [ ] **Step 1: Write the failing tests**
  - `test_round_mismatch_does_not_decide`: scan round `"8"`, class round `"7"` → `wait`; CLI leaves `generated/` and `REPLICATION.md` byte-identical.
  - `test_cleared_geo_only_macro`: macro, flags all `geo-aggregate` → `cleared`; `pii-summary.md` starts with `"Automated (not AI) assessment"`; `config.yml` gains `data: macro`.
  - `test_not_scanned_blocks_cleared`: same but one `files_not_scanned` → `ai-check`.
  - `test_geo_fine_or_other_goes_to_ai`: one `geo-fine` flag → `ai-check`; one `value-pattern` → `ai-check`; class `other` with zero flags → `ai-check`.
  - `test_no_data`: `files_scanned == 0`, nothing unscanned → `no-data`.
  - `test_override`: `data_override: macro` in config, tool class `other`, geo-only → `cleared`, text says "as classified by the data editor"; `data_override` line unchanged in `config.yml`.
  - `test_unchanged_carries_forward`: previous `data_list` checksums ⊇ current, `pii_checker_report.md` present → `unchanged`; text ends with the "have not changed since" sentence.
  - `test_data_changed`: one modified checksum → True; one removed file only → False; previous None → True.
  - `test_second_run_same_inputs_is_noop`: run CLI twice; second prints `noop` and changes nothing.
  - `test_report_refilled_between_markers`: a `REPLICATION.md` already holding `BEGIN/END GENERATED: pii-summary.md` markers gets only the text between them replaced; the `[NOTE]` disclaimer line is unchanged.
  - `test_report_text_never_mentions_artifacts`: no outcome's `report_text` contains "rtifact".
- [ ] **Step 2: Run, expect failures** — `python3 tests/test_pii_triage.py`
- [ ] **Step 3: Implement.** Check first that `03_list_data_files.sh` really writes `generated/data-list.YYYY-MM-DD.sha256` in sha256sum format (if it writes something else, use the newest `generated/manifest.YYYY-MM-DD.sha256` filtered to the extensions in `03_list_data_files.sh`, read from that script rather than copied).
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** — `git commit -m "pii_triage: decide between cleared, carried-forward and AI check"`

### Task 6: `p-pii-checker` writes the report text

**Files:**
- Modify: `tools/run_pii_checker.py` (add `report_text(overview: dict) -> str`; in `main`, after writing the summary, write `generated/pii_checker_report.md` and `generated/pii-summary.md` with `report_text(...)`; on exit 3 (too slow) write `generated/pii-summary.md` = `"Our variable-name scan flagged N variables (listed in the appendix). The AI-assisted check could not be run."` (N from `generated/pii_scan_summary.json`; 0 flags: `"Our variable-name scan did not flag any variables. The AI-assisted check could not be run."`) + the `[REQUIRED] {{ CRITICAL }}` sentence when the scan flagged anything)
- Modify: `bitbucket-pipelines.yml` `p-pii-checker` step: after `34_run_pii_checker.sh`, refill the report with `python3 tools/replace_placeholders.py --infile REPLICATION.md --indir generated --outfile REPLICATION.md`; add `generated/pii-summary.md generated/pii_checker_report.md REPLICATION.md` to both the `git add -f` and the `git commit` lists; in the abort branch, also refill and commit `generated/pii-summary.md REPLICATION.md` before posting.
- Test: `tests/test_run_pii_checker.py`

- [ ] **Step 1: Failing tests**: `test_report_text_flagged` — overview with `Flagged: direct PII` = 2 → text contains `"[REQUIRED] {{ CRITICAL }}"` and `"2"`; `test_report_text_clean` — all flagged counts 0 → `"Our courtesy checks did not identify any variables potentially including PII."`; `test_report_text_has_no_artifact_mention` — neither text contains "rtifact"; `test_main_writes_pii_summary` — stubbed run writes `generated/pii-summary.md` and `generated/pii_checker_report.md`.
- [ ] **Step 2: Run, expect failures** — `python3 tests/test_run_pii_checker.py`
- [ ] **Step 3: Implement.** Flagged text: `"Our AI-assisted check of the data files flagged {direct} columns as direct PII and {indirect} as possible indirect PII (internal IDs are not counted).\n\n> [REQUIRED] {{ CRITICAL }} Our scanner identified possible PII. Please verify, and if necessary, remove from deposit. If not removing, please explicitly confirm in your response letter that the identified variables are OK to publish without restrictions."` (the REQUIRED sentence copied verbatim from `24_amend_report.sh`).
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** — `git commit -m "p-pii-checker: keep the report's PII text current"`

### Task 7: Triage automation and pipeline wiring

**Files:**
- Create: `automations/35_pii_triage.sh`
- Modify: `bitbucket-pipelines.yml` — call `./automations/35_pii_triage.sh` as the last line before the final `70_publish_comment.sh ... completed` in `1-populate-from-icpsr` "Commit everything back", in `w-big-populate-from-icpsr` "Download and commit", and in `m-parse-manuscript` (after `31_parse_manuscript.sh`). `[[ "$ProcessPii" == "no" ]]` skip inside the script.
- Test: `tests/test_35_pii_triage.py` (shell test in the style of `tests/test_33_trigger_parse_manuscript.py`: temp git repo with a bare origin, stub `tools/bitbucket_trigger_pipeline.py` and `automations/70_publish_comment.sh` that log their arguments)

**Interfaces:**
- Consumes: Task 5 CLI (outcome on line 1, Jira text after).
- `35_pii_triage.sh` steps: `git pull --rebase origin $branch` (quietly tolerate no remote change); run `python3 tools/pii_triage.py`; on `wait`/`noop` exit 0; otherwise `20_commit_code.sh` (notag) for `generated/pii-summary.md generated/pii_triage.json config.yml REPLICATION.md`, then `./automations/32_pull_push.sh rebase`; post the Jira text with `./automations/70_publish_comment.sh "<calling pipeline>" "PII assessment" "<text>"` (calling pipeline from `$1`); on `ai-check` run `python3 tools/bitbucket_trigger_pipeline.py p-pii-checker --var "jiraticket=${jiraticket:-}"`, warn but exit 0 if that fails. Never fail the calling pipeline (always exit 0, log errors).

- [ ] **Step 1: Failing tests**: `test_wait_changes_nothing` (no commit, no trigger), `test_ai_check_triggers_once` (two runs → trigger stub called once), `test_cleared_posts_comment_no_trigger`, `test_process_pii_no_skips`.
- [ ] **Step 2: Run, expect failures** — `python3 tests/test_35_pii_triage.py`
- [ ] **Step 3: Implement the script and the three pipeline edits.**
- [ ] **Step 4: Run, expect PASS**; also `python3 tests/test_32_pull_push.py`.
- [ ] **Step 5: Commit** — `git commit -m "35_pii_triage: decide after both pipelines have pushed"`

### Task 8: Docs, generated blocks, headers, final checks

**Files:**
- Create: `docs/automations/96-92-35_pii_triage.md`, `docs/tools/analysis/96-90-pii_scan.md`, `docs/tools/analysis/96-90-classify_paper.md`, `docs/tools/analysis/96-90-pii_triage.md`
- Modify: `docs/myst.yml`, `docs/automations/96-92-16_run_pii_scanner.md` (Python scanner, formats, outputs, artifact), `docs/automations/96-92-34_run_pii_checker.md` (now started automatically; writes report text), `docs/automations/96-92-31_parse_manuscript.md`, `docs/automations/96-92-33_trigger_parse_manuscript.md`, `docs/automations/96-92-bitbucket-pipelines.md`, `docs/96-91-pipeline-overview.md` (flow: scan at ingest → classify → triage → optional AI check), `docs/96-93-self-hosted-runner.md` (manual start still possible), `README.md` license list if `PII_stata_scan.do` was removed, `.license-headers.json` only if needed.
- Test: the repo's checkers.

- [ ] **Step 1: Write the doc pages** (usage/behaviour only; the macro rule, geo lists, outcomes and their report texts in `96-92-35_pii_triage.md`; testing notes, if any, go to `tests/testing-plan-pii_triage.md`).
- [ ] **Step 2: Generate** — `python3 tools/license_headers.py && python3 tools/automation_doc_links.py && python3 tools/doc_source_links.py`
- [ ] **Step 3: Verify** — `python3 tools/license_headers.py --check && python3 tools/automation_doc_links.py --check && python3 tools/doc_source_links.py --check`, then every `tests/test_*.py` touched by this plan plus `tests/test_license_headers.py`, `tests/test_automation_doc_links.py`, `tests/test_doc_source_links.py`: all PASS. Also `python3 -c` is forbidden: `grep -rn "python3 -c" automations bitbucket-pipelines.yml` shows no new hits.
- [ ] **Step 4: Commit** — `git commit -m "Document the PII scan, classification and triage"`
