#!/bin/bash
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.
#
# trace_run.sh - record a replication run on a data provider's server as a TRACE
# Transparent Research Object (TRO), with tro-utils, following
# https://transparency-certified.github.io/example/provider-tutorial/
#
# The authors' code runs as received. Restricted inputs are symlinked, not copied; each
# restricted folder is recorded as its own arrangement at every step, to show the run did
# not change it. Files are hashed with HMAC-SHA256 (the key stays on the server); only the
# final, releasable arrangement also carries plain SHA-256. Signing happens elsewhere.
#
# Everything case-specific is in a configuration file (default ./trace.conf, see
# docs/tools/repository/96-90-trace_run.md). Stages, run in order:
#
#   bash tools/trace_run.sh setup              # venv with tro-utils (server and signing computer)
#   bash tools/trace_run.sh keygen             # server: HMAC key, TRS description template
#   bash tools/trace_run.sh init DEPOSIT.zip   # unzip, check vs manifest; first arrangements
#   bash tools/trace_run.sh provision          # link restricted inputs; required edits
#   bash tools/trace_run.sh run                # the authors' code, unattended
#   bash tools/trace_run.sh redact             # dry run: what will be removed
#   bash tools/trace_run.sh redact --apply
#   bash tools/trace_run.sh finalize           # performances, final ZIP, verify (unsigned)
#   bash tools/trace_run.sh sign TRO.jsonld package-final.zip   # signing computer, with GPG
set -euo pipefail

TRO_UTILS_VERSION="${TRO_UTILS_VERSION:-0.7.0}"
TRS_ENV="${TRS_ENV:-$HOME/trs-env}"
TRS_LOCATION="${TRS_LOCATION:-$HOME/trs.jsonld}"

die()   { echo "ERROR: $*" >&2; exit 1; }
now()   { date +%Y-%m-%dT%H:%M:%S%z; }

# ---- configuration -------------------------------------------------------------------
TRACE_CONF="${TRACE_CONF:-./trace.conf}"
TRACE_RESTRICTED=(); TRACE_REDACT_ALWAYS=(); TRACE_KEEP_REGEX='^$'
trace_provision() { :; }
TRACE_PROVISION_NOTE=""
case "${1:-}" in setup|sign|"") ;; *)
  [ -f "$TRACE_CONF" ] || die "no configuration file $TRACE_CONF (set TRACE_CONF)"
  # shellcheck disable=SC1090
  source "$TRACE_CONF"
  : "${TRACE_PROJ:?set TRACE_PROJ in $TRACE_CONF}" "${TRACE_RUN:?set TRACE_RUN in $TRACE_CONF}"
  ;;
esac
TRACE_TITLE="${TRACE_TITLE:-${TRACE_PROJ:-}}"
TRACE_WORKDIR="${TRACE_WORKDIR:-.}"
PROJBASE="${PROJBASE:-$HOME/Workspace/trace-${TRACE_PROJ:-run}}"
PROJ="${TRACE_PROJ:-}"
STATE="$PROJBASE/trace-state"
HMAC_KEY_ID="${HMAC_KEY_ID:-${TRACE_PROJ:-trace}}"
HMAC_KEY_FILE="${HMAC_KEY_FILE:-$HOME/.trs-hmac-$HMAC_KEY_ID.key}"
KEYED=(-a hmac-sha256)                 # restricted folders, and the package before release
RELEASE=(-a hmac-sha256 -a sha256)     # the final, releasable package

once()  { [ ! -e "$STATE/done.$1" ] || die "stage '$1' already done ($(cat "$STATE/done.$1"))"; }
done_() { now > "$STATE/done.$1"; }
need()  { [ -e "$STATE/done.$1" ] || die "run stage '$1' first"; }
tro()   {
  # shellcheck disable=SC1091
  source "$TRS_ENV/bin/activate"
  tro-utils --declaration "$(cat "$STATE/trofile")" \
    --hmac-key-file "$HMAC_KEY_FILE" --hmac-key-id "$HMAC_KEY_ID" "$@"
}
last_arrangement() { tro arrangement list | tail -1 | sed -E 's/.*id=(arrangement\/[0-9]+).*/\1/'; }
src()  { echo "${1%%|*}"; }            # TRACE_RESTRICTED entry: SOURCE|DEST
dst()  { echo "${1##*|}"; }
key()  { local k; k="$(dst "$1")"; echo "${k//\//_}"; }

record_package() {   # record_package <step> <comment> [hash algorithm options]
  local step="$1" comment="$2"; shift 2
  [ $# -gt 0 ] || set -- "${KEYED[@]}"
  (cd "$PROJBASE" && tro arrangement add "$PROJ" -m "$comment" -i .git "$@")
  last_arrangement > "$STATE/arr.pkg.$step"
}

record_restricted() {   # record_restricted <step> [<previous step>]
  local step="$1" prev="${2:-}" e k snap changed=0
  for e in "${TRACE_RESTRICTED[@]}"; do
    k=$(key "$e"); snap="$STATE/snap.$k.$step.jsonld"
    [ -d "$(src "$e")" ] || die "missing restricted input folder $(src "$e")"
    # Same comment at every step: snapshots of an unchanged folder are then identical
    tro arrangement snapshot "$(src "$e")" -m "Restricted input $(dst "$e")" "${KEYED[@]}" -o "$snap" > /dev/null
    if [ -n "$prev" ] && ! cmp -s "$snap" "$STATE/snap.$k.$prev.jsonld"; then
      echo "WARNING: restricted input $(src "$e") changed between '$prev' and '$step'" >&2
      changed=1
    fi
    tro arrangement add --from-snapshot "$snap" \
      -m "Restricted input $(src "$e") (linked at $(dst "$e")), at step '$step'"
    last_arrangement > "$STATE/arr.$k.$step"
  done
  echo "$changed" > "$STATE/restricted_changed.$step"
}

restricted_args() {   # restricted_args <-A|-M> <step>: one pair per restricted folder
  local e
  for e in "${TRACE_RESTRICTED[@]}"; do
    printf '%s\n%s\n' "$1" "$(cat "$STATE/arr.$(key "$e").$2"):$PROJ/$(dst "$e")"
  done
}

case "${1:-}" in

setup)
  "${PYTHON:-python3}" -c 'import sys; sys.exit(sys.version_info < (3, 12))' \
    || die "tro-utils needs Python >= 3.12; set PYTHON=/path/to/python3.12 (e.g. from 'uv python install 3.12')"
  [ -d "$TRS_ENV" ] || "${PYTHON:-python3}" -m venv "$TRS_ENV"
  "$TRS_ENV/bin/pip" install -q "tro-utils==$TRO_UTILS_VERSION"
  "$TRS_ENV/bin/tro-utils" --version
  ;;

keygen)
  if [ ! -f "$HMAC_KEY_FILE" ]; then
    (umask 077; head -c 32 /dev/urandom > "$HMAC_KEY_FILE")
    echo "Wrote HMAC key $HMAC_KEY_FILE (key id $HMAC_KEY_ID). Keep it, and keep it private."
  fi
  if [ ! -f "$TRS_LOCATION" ]; then
    cat > "$TRS_LOCATION" <<'EOF'
{
  "trov:hasCapability": [
    { "@type": "trov:CanPreventAuthorIntervention" }
  ],
  "schema:name": "CHANGE_ME",
  "schema:description": "CHANGE_ME",
  "schema:url": "CHANGE_ME",
  "schema:email": "CHANGE_ME",
  "schema:owner": "CHANGE_ME"
}
EOF
    echo "Wrote $TRS_LOCATION: replace every CHANGE_ME before running 'init'."
  fi
  ;;

init)
  ZIP="${2:-}"; [ -f "$ZIP" ] || die "usage: $0 init DEPOSIT.zip"
  [ -f "$TRS_ENV/bin/tro-utils" ] || die "run 'setup' first"
  [ -f "$HMAC_KEY_FILE" ] && [ -f "$TRS_LOCATION" ] || die "run 'keygen' first"
  ! grep -q CHANGE_ME "$TRS_LOCATION" || die "edit $TRS_LOCATION first"
  [ ! -e "$PROJBASE/$PROJ" ] || die "$PROJBASE/$PROJ exists: start from an empty PROJBASE"
  for e in "${TRACE_RESTRICTED[@]}"; do [ -d "$(src "$e")" ] || die "missing $(src "$e")"; done
  [ -z "${TRACE_MANIFEST:-}" ] || TRACE_MANIFEST="$(realpath "$TRACE_MANIFEST")"
  mkdir -p "$STATE"; once init
  unzip -q "$ZIP" -d "$PROJBASE/$PROJ"
  if [ -n "${TRACE_MANIFEST:-}" ]; then
    # The unzipped deposit must be exactly the deposit that was reviewed
    (cd "$PROJBASE/$PROJ" && sha256sum --quiet -c "$TRACE_MANIFEST") || die "deposit differs from $TRACE_MANIFEST"
    n_manifest=$(wc -l < "$TRACE_MANIFEST"); n_files=$(cd "$PROJBASE/$PROJ" && find . -type f | wc -l)
    [ "$n_manifest" -eq "$n_files" ] || die "deposit has $n_files files, manifest lists $n_manifest"
  fi
  (cd "$PROJBASE/$PROJ" && find . -type f | sort) > "$STATE/files.init"
  echo "$PROJBASE/tro-$PROJ-$(date +%F-%H-%M-%S).jsonld" > "$STATE/trofile"
  (cd "$PROJBASE" && tro --profile "$TRS_LOCATION" --tro-name "$TRACE_TITLE" \
      arrangement add "$PROJ" -m "Deposit as received" -i .git "${KEYED[@]}")
  last_arrangement > "$STATE/arr.pkg.init"
  record_restricted init
  done_ init
  ;;

provision)
  need init; once provision
  P="$PROJBASE/$PROJ"
  now > "$STATE/provision_start"
  for e in "${TRACE_RESTRICTED[@]}"; do
    d="$P/$(dst "$e")"
    # Deposits often ship empty placeholder folders: replace an empty one by the link
    if [ -d "$d" ] && [ ! -L "$d" ] && [ -z "$(ls -A "$d")" ]; then rmdir "$d"; fi
    [ ! -e "$d" ] && [ ! -L "$d" ] || die "$d already exists and is not an empty folder"
    mkdir -p "$(dirname "$d")"
    ln -s "$(src "$e")" "$d"
  done
  (cd "$P" && trace_provision)           # required edits to the authors' code, if any
  now > "$STATE/provision_end"
  record_package provision "Provisioned: restricted inputs linked${TRACE_PROVISION_NOTE:+; $TRACE_PROVISION_NOTE}"
  record_restricted provision init
  done_ provision
  ;;

run)
  need provision; once run
  now > "$STATE/run_start"
  rc=0
  (cd "$PROJBASE/$PROJ/$TRACE_WORKDIR" && bash -c "$TRACE_RUN") || rc=$?
  now > "$STATE/run_end"
  echo "$rc" > "$STATE/run_rc"
  msg="After running: $TRACE_RUN"; [ "$rc" -eq 0 ] || msg="$msg (FAILED, exit status $rc)"
  record_package run "$msg"
  record_restricted run provision
  done_ run
  [ "$rc" -eq 0 ] || die "the run failed with status $rc; the TRO records the failed run"
  ;;

redact)
  need run; once redact
  P="$PROJBASE/$PROJ"
  if [ "${2:-}" = "--apply" ] && [ -s "$STATE/redact.list" ]; then
    :   # keep the reviewed (possibly hand-edited) list from the dry run
  else
    # Candidates: the links to the restricted inputs, TRACE_REDACT_ALWAYS, and data files
    # the run created that do not match TRACE_KEEP_REGEX.
    (cd "$P" && find . -type f | sort) > "$STATE/files.run"
    {
      for e in "${TRACE_RESTRICTED[@]}"; do echo "./$(dst "$e")"; done
      for f in "${TRACE_REDACT_ALWAYS[@]}"; do echo "./$f"; done
      comm -13 "$STATE/files.init" "$STATE/files.run" \
        | grep -v -E "$TRACE_KEEP_REGEX" \
        | grep -i -E '\.(dta|rds|rdata|rda|csv|tsv|xlsx|xls|parquet|feather|sav|sas7bdat|dat|mat|h5|gz|zip)$' || true
    } > "$STATE/redact.list"
  fi
  echo "Would remove ($(wc -l < "$STATE/redact.list") entries, see $STATE/redact.list):"
  (cd "$P" && while read -r f; do
     if [ -L "$f" ]; then echo "link	$f -> $(readlink "$f")"; elif [ -e "$f" ]; then du -sh "$f"; fi
   done < "$STATE/redact.list")
  echo
  echo "Also review the logs the run wrote for printed confidential values."
  if [ "${2:-}" != "--apply" ]; then
    echo "Dry run. Edit $STATE/redact.list if needed, then: $0 redact --apply"
    exit 0
  fi
  now > "$STATE/redact_start"
  (cd "$P" && while read -r f; do
     [ -n "$f" ] || continue
     if [ -L "$f" ]; then rm -- "$f"           # a link: removes the link, never the data
     else rm -rf -- "$f"; fi
   done < "$STATE/redact.list")
  now > "$STATE/redact_end"
  record_package final "Releasable: removed restricted inputs and confidential files" "${RELEASE[@]}"
  done_ redact
  ;;

finalize)
  need redact; once finalize
  unchanged() { [ "$(cat "$STATE/restricted_changed.$1")" = 0 ] && echo "unchanged" || echo "CHANGED"; }
  mapfile -t A0 < <(restricted_args -A init)
  mapfile -t M0 < <(restricted_args -M provision)
  tro performance add \
      -m "Provisioning: linked restricted inputs (restricted inputs $(unchanged provision))${TRACE_PROVISION_NOTE:+; $TRACE_PROVISION_NOTE}" \
      -s "$(cat "$STATE/provision_start")" -e "$(cat "$STATE/provision_end")" \
      -A "$(cat "$STATE/arr.pkg.init"):$PROJ" "${A0[@]}" \
      -M "$(cat "$STATE/arr.pkg.provision"):$PROJ" "${M0[@]}" \
      -a trov:NonInteractiveExecution
  mapfile -t A1 < <(restricted_args -A provision)
  mapfile -t M1 < <(restricted_args -M run)
  tro performance add \
      -m "Run: $TRACE_RUN (exit status $(cat "$STATE/run_rc"); restricted inputs $(unchanged run))${TRACE_RUN_NOTE:+; $TRACE_RUN_NOTE}" \
      -s "$(cat "$STATE/run_start")" -e "$(cat "$STATE/run_end")" \
      -A "$(cat "$STATE/arr.pkg.provision"):$PROJ" "${A1[@]}" \
      -M "$(cat "$STATE/arr.pkg.run"):$PROJ" "${M1[@]}" \
      -a trov:NonInteractiveExecution
  tro performance add \
      -m "Disclosure avoidance: removed restricted inputs and confidential files" \
      -s "$(cat "$STATE/redact_start")" -e "$(cat "$STATE/redact_end")" \
      -A "$(cat "$STATE/arr.pkg.run"):$PROJ" \
      -M "$(cat "$STATE/arr.pkg.final"):$PROJ" \
      -a trov:NonInteractiveExecution
  tro arrangement list
  (cd "$PROJBASE" && zip -rqD package-final.zip "$PROJ" -x "$PROJ/.git/*")
  # Without the HMAC key: the final arrangement must be checkable with plain SHA-256
  # shellcheck disable=SC1091
  source "$TRS_ENV/bin/activate"
  tro-utils --declaration "$(cat "$STATE/trofile")" verify-package \
      -a "$(cat "$STATE/arr.pkg.final")" --subpath "$PROJ" "$PROJBASE/package-final.zip"
  done_ finalize
  echo "Done. Copy to the signing computer (not the HMAC key):"
  echo "  $(cat "$STATE/trofile")"
  echo "  $PROJBASE/package-final.zip"
  ;;

sign)
  # Signing adds the public key to the TRO, so the TRO files go into the ZIP only after it.
  TROFILE="$(realpath "${2:-}")"; ZIPFILE="$(realpath "${3:-}")"
  [ -f "$TROFILE" ] && [ -f "$ZIPFILE" ] || die "usage: $0 sign TRO.jsonld package-final.zip"
  : "${GPG_FINGERPRINT:?set GPG_FINGERPRINT}" "${GPG_PASSPHRASE:?set GPG_PASSPHRASE}"
  # shellcheck disable=SC1091
  source "$TRS_ENV/bin/activate"
  T() { tro-utils --declaration "$TROFILE" "$@"; }
  FINAL=$(T arrangement list | tail -1 | sed -E 's/.*id=(arrangement\/[0-9]+).*/\1/')
  SUB=$(unzip -Z1 "$ZIPFILE" | awk -F/ 'NR == 1 { print $1 }')
  T verify-package -a "$FINAL" --subpath "$SUB" "$ZIPFILE"
  T sign
  T verify-signature
  T verify-timestamp
  B="${TROFILE%.jsonld}"
  OUT="$(dirname "$ZIPFILE")/$(basename "$B")-package.zip"
  cp "$ZIPFILE" "$OUT"
  (cd "$(dirname "$TROFILE")" && zip -qD "$OUT" "$(basename "$B").jsonld" "$(basename "$B").sig" "$(basename "$B").tsr")
  T verify-package -a "$FINAL" --subpath "$SUB" "$OUT"
  echo "Done: $OUT"
  ;;

*)
  sed -n '6,27p' "$0"; exit 1 ;;
esac
