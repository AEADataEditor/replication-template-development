#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Author(s): Lars Vilhuber
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.

"""
Verify the integrity of a SIVACOR TRO and its replication package.

Runs three tro-utils checks and writes a Markdown snippet summarizing them:

    tro-utils verify-timestamp  <tro.jsonld>
    tro-utils verify-signature  <tro.jsonld>   (see "Signing key" below)
    tro-utils verify-package -v <tro.jsonld> <package>

Signing key: unless --keyring/--fingerprint is given, the key embedded in the
TRO is looked up outside the TRO, for the e-mail addresses of the TRO and of
the key that belong to a trusted domain (--trusted-domain, default
sivacor.org): first in the Web Key Directory (WKD) of that domain, then on
keys.openpgp.org (which only serves a key by e-mail once the address owner has
confirmed it). If a published key has the embedded key's fingerprint, the
signature is verified with it, and the summary names where it was found.
Otherwise the embedded key is used, and the summary says that this shows the
TRO is self-consistent, not who signed it. --no-key-lookup skips the lookup.

When the package does not match the last arrangement, the summary gives the
reason (extra, mismatched and missing files, by folder and type), and
--appendix writes the list of files. The files are compared with the TRO here,
rather than taken from the tro-utils output, because its "Extra" and "Missing"
tables swapped meaning in version 0.6.0. Whether the package matches is still
decided by tro-utils.

The full output of all three commands is written to a log file. A failed or
unavailable check is reported in the snippet; it does not make this script
fail, so the rest of the SIVACOR Part B is still generated.

Usage:
    verify_sivacor_tro.py --jsonld <file> [--package <dir>] [--output <md>] [--log <file>]
                          [--appendix <md>]
                          [--keyring <file>] [--fingerprint <fpr> ...]
                          [--trusted-domain <domain> ...] [--no-key-lookup] [--dry-run]
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from importlib import metadata

import get_sivacor_info as gsi

TRO_UTILS = "tro-utils"
TIMEOUT = 1800
LOOKUP_TIMEOUT = 30
TRUSTED_DOMAINS = ("sivacor.org",)
KOO_BY_EMAIL = "https://keys.openpgp.org/vks/v1/by-email/{}"
PKG_LINE = re.compile(r"^Verifying that arrangement '([^']+)' matches package contents of '[^']*'\s*(✓|✗)")

# Files that operating systems add on their own: (label, test on the path parts).
OS_METADATA = (
    ("`__MACOSX/` (macOS resource forks)", lambda parts: "__MACOSX" in parts[:-1]),
    ("`._*` (macOS resource forks)", lambda parts: parts[-1].startswith("._")),
    ("`.DS_Store` (macOS)", lambda parts: parts[-1] == ".DS_Store"),
    ("`Thumbs.db` (Windows)", lambda parts: parts[-1].lower() == "thumbs.db"),
    ("`desktop.ini` (Windows)", lambda parts: parts[-1].lower() == "desktop.ini"),
)
CATEGORIES = (
    ("extra", "in the package, but not recorded in the TRO"),
    ("mismatched", "contents differ from what the TRO recorded"),
    ("missing", "recorded in the TRO, but not in the package"),
    ("unchecked", "no SHA-256 hash in the TRO to compare with"),
)


def default_package(jsonld):
    """The package the TRO describes: <parent of tro/>/project if it exists, else <parent of tro/>."""
    tro_dir = os.path.dirname(os.path.abspath(jsonld))
    root = os.path.dirname(tro_dir)
    project = os.path.join(root, "project")
    return project if os.path.isdir(project) else root


def tro_utils_version():
    try:
        return metadata.version("tro-utils")
    except metadata.PackageNotFoundError:
        return None


def run(cmd, timeout=TIMEOUT, input=None):
    """Run cmd, return (returncode, combined output). returncode None means it could not run."""
    env = dict(os.environ, COLUMNS="250", NO_COLOR="1", TERM="dumb")
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, input=input,
                              text=True, env=env, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as err:
        return None, str(err)
    return proc.returncode, proc.stdout


def error_line(output):
    """Most informative single line of a failed command's output."""
    lines = [l.strip() for l in output.splitlines() if l.strip()]
    for line in reversed(lines):
        if line.startswith(("Error:", "FileNotFoundError", "Exception")) or "Error" in line.split(":")[0]:
            return line
    return lines[-1] if lines else "no output"


def check_timestamp(jsonld):
    rc, out = run([TRO_UTILS, "verify-timestamp", jsonld])
    ok = rc == 0 and "Verification: OK" in out
    return {"ok": ok, "ran": rc is not None, "output": out,
            "cmd": f"{TRO_UTILS} verify-timestamp {jsonld}"}


def check_signature(jsonld, keyring=None, fingerprints=()):
    args = []
    if keyring:
        args += ["--keyring", keyring]
    for fpr in fingerprints:
        args += ["--fingerprint", fpr]
    embedded = not args
    if embedded:
        args = ["--use-embedded-key"]
    cmd = [TRO_UTILS, "verify-signature", *args, jsonld]
    rc, out = run(cmd)
    signer = re.search(r"^Signed by:\s*(.+)$", out, re.M)
    fpr = re.search(r"^Key fingerprint:\s*(\S+)", out, re.M)
    return {"ok": rc == 0 and "Signature: OK" in out, "ran": rc is not None, "output": out,
            "cmd": " ".join(cmd), "embedded": embedded,
            "signer": signer.group(1).strip() if signer else None,
            "fingerprint": fpr.group(1) if fpr else None}


def embedded_key_info(jsonld):
    """(armored key, TRO e-mail) from trov:wasAssembledBy; (None, None) if absent."""
    try:
        with open(jsonld, encoding="utf-8") as fh:
            graph = json.load(fh).get("@graph") or [{}]
    except (OSError, ValueError):
        return None, None
    system = graph[0].get("trov:wasAssembledBy") or {}
    return system.get("trov:publicKey"), system.get("schema:email")


def key_fingerprints_and_emails(homedir, keydata=None, keyfile=None):
    """Primary fingerprints and user-ID e-mails of a key (given as data or file) or of a keyring."""
    if keydata is not None or keyfile:
        cmd = ["gpg", "--homedir", homedir, "--batch", "--with-colons", "--show-keys"]
        cmd += [keyfile] if keyfile else []
    else:
        cmd = ["gpg", "--homedir", homedir, "--batch", "--with-colons", "--list-keys"]
    rc, out = run(cmd, timeout=LOOKUP_TIMEOUT, input=keydata)
    fprs, emails, last = [], [], None
    for fields in (l.split(":") for l in (out if rc == 0 else "").splitlines()):
        if fields[0] in ("pub", "sub"):
            last = fields[0]
        elif fields[0] == "fpr" and last == "pub":
            fprs.append(fields[9])
        elif fields[0] == "uid":
            m = re.search(r"<([^<>@\s]+@[^<>\s]+)>", fields[9])
            if m:
                emails.append(m.group(1).lower())
    return fprs, emails


def trusted_emails(emails, domains):
    """E-mails (deduplicated, in order) whose domain is one of the trusted domains."""
    domains = {d.lower() for d in domains}
    out = []
    for email in emails:
        email = (email or "").strip().lower()
        if email and email.rsplit("@", 1)[-1] in domains and email not in out:
            out.append(email)
    return out


def fetch_koo(email):
    """Key published on keys.openpgp.org for a confirmed e-mail address, or None."""
    url = KOO_BY_EMAIL.format(urllib.parse.quote(email))
    try:
        with urllib.request.urlopen(url, timeout=LOOKUP_TIMEOUT) as resp:
            return resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def lookup_key(jsonld, workdir, domains=TRUSTED_DOMAINS):
    """Find the TRO's embedded key published outside the TRO.

    Returns (result, log). result is None, or a dict with the keyring file, the
    fingerprint, the source and the e-mail it was published for."""
    log = []
    if shutil.which("gpg") is None:
        return None, "gpg not found; key lookup skipped"
    keydata, tro_email = embedded_key_info(jsonld)
    if not keydata:
        return None, "no public key embedded in the TRO; key lookup skipped"
    homedir = os.path.join(workdir, "gnupg")
    os.makedirs(homedir, mode=0o700, exist_ok=True)
    fprs, key_emails = key_fingerprints_and_emails(homedir, keydata=keydata)
    if not fprs:
        return None, "could not read the embedded key; key lookup skipped"
    fpr = fprs[0]
    emails = trusted_emails([tro_email, *key_emails], domains)
    log.append(f"embedded key {fpr}; e-mails in trusted domains ({', '.join(domains)}): "
               f"{', '.join(emails) or 'none'}")
    try:
        for email in emails:
            domain = email.rsplit("@", 1)[1]
            sources = (
                (f"the Web Key Directory (WKD) of {domain}", lambda: wkd_keyring(homedir, email, fpr)),
                ("keys.openpgp.org (e-mail address confirmed by its owner)", lambda: koo_keyring(workdir, email, fpr)),
            )
            for source, find in sources:
                keyring = find()
                log.append(f"{source}, {email}: {'found, fingerprint matches' if keyring else 'not found or different key'}")
                if keyring:
                    return {"keyring": keyring, "fingerprint": fpr, "source": source, "email": email}, "\n".join(log)
    finally:
        run(["gpgconf", "--homedir", homedir, "--kill", "all"], timeout=LOOKUP_TIMEOUT)
    return None, "\n".join(log)


def wkd_keyring(homedir, email, fpr):
    """Fetch the key for email by WKD into homedir; export it if it has fingerprint fpr."""
    rc, _ = run(["gpg", "--homedir", homedir, "--batch", "--auto-key-locate", "clear,nodefault,wkd",
                 "--locate-external-keys", email], timeout=LOOKUP_TIMEOUT)
    if rc != 0 or fpr not in key_fingerprints_and_emails(homedir)[0]:
        return None
    keyring = os.path.join(homedir, "wkd-key.asc")
    rc, out = run(["gpg", "--homedir", homedir, "--batch", "--armor", "--export", fpr], timeout=LOOKUP_TIMEOUT)
    if rc != 0 or "BEGIN PGP PUBLIC KEY BLOCK" not in out:
        return None
    with open(keyring, "w", encoding="utf-8") as fh:
        fh.write(out)
    return keyring


def koo_keyring(workdir, email, fpr):
    """Fetch the key for email from keys.openpgp.org; keep it if it has fingerprint fpr."""
    keydata = fetch_koo(email)
    if not keydata:
        return None
    keyring = os.path.join(workdir, "koo-key.asc")
    with open(keyring, "w", encoding="utf-8") as fh:
        fh.write(keydata)
    homedir = os.path.join(workdir, "gnupg")
    return keyring if fpr in key_fingerprints_and_emails(homedir, keyfile=keyring)[0] else None


def check_package(jsonld, package):
    cmd = [TRO_UTILS, "verify-package", "-v", jsonld, package]
    rc, out = run(cmd)
    results = [(m.group(1), m.group(2) == "✓") for m in map(PKG_LINE.match, out.splitlines()) if m]
    matched = [a for a, ok in results if ok]
    return {"ok": rc == 0 and bool(matched), "ran": rc is not None, "output": out,
            "cmd": " ".join(cmd), "results": results, "matched": matched}


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def os_metadata(path):
    """Label of the operating system metadata pattern the path matches, or None."""
    parts = path.split("/")
    return next((label for label, test in OS_METADATA if test(parts)), None)


def compare_package(jsonld, package, arrangement_id):
    """Files that differ between the package and one arrangement of the TRO.

    Returns {"extra": [path], "missing": [path], "unchecked": [path],
    "mismatched": [(path, expected, actual)]}, or None if it can't be compared."""
    try:
        with open(jsonld, encoding="utf-8") as fh:
            root = gsi.get_root_node(json.load(fh))
        arrangements = root.get("trov:hasArrangement", [])
        if isinstance(arrangements, dict):
            arrangements = [arrangements]
        arrangement = next((a for a in arrangements if a.get("@id") == arrangement_id), None)
        if arrangement is None:
            return None
        recorded = gsi.arrangement_path_map(arrangement, gsi.build_artifact_map(root))
        present = {}
        for dirpath, _, files in os.walk(package):
            for name in files:
                full = os.path.join(dirpath, name)
                present[os.path.relpath(full, package).replace(os.sep, "/")] = full
        mismatched, unchecked = [], []
        for path in sorted(set(recorded) & set(present)):
            expected = recorded[path].get("hash", "")
            if not expected.startswith("sha256:"):
                unchecked.append(path)
                continue
            actual = sha256_file(present[path])
            if actual != expected:
                mismatched.append((path, expected, actual))
    except (OSError, ValueError):
        return None
    return {"extra": sorted(set(present) - set(recorded)), "mismatched": mismatched,
            "missing": sorted(set(recorded) - set(present)), "unchecked": unchecked}


def last_arrangement(pkg):
    """(id, matches) of the last arrangement tro-utils checked, or None."""
    return max(pkg["results"], key=lambda r: gsi.arrangement_sort_key({"id": r[0]}), default=None)


def category_paths(diff, category):
    return [item[0] if category == "mismatched" else item for item in diff[category]]


def count_list(counter):
    return ", ".join(f"{label} ({n})" for label, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])))


def format_reason(diff):
    """Summary lines: why the package does not match the last arrangement."""
    if diff is None or not any(diff.values()):
        return ["    - The differing files could not be determined; see `sivacor-tro-verification.log`."]
    out = []
    for category, meaning in CATEGORIES:
        paths = category_paths(diff, category)
        if not paths:
            if category != "unchecked":
                out.append(f"    - 0 {category} files")
            continue
        out.append(f"    - {gsi.pluralize(len(paths), category + ' file')} ({meaning}):")
        metadata_files = Counter(filter(None, map(os_metadata, paths)))
        other = [p for p in paths if not os_metadata(p)]
        if metadata_files:
            out.append(f"      - operating system metadata: {count_list(metadata_files)}")
        if other:
            folders = Counter(f"`{p.split('/')[0]}/`" if "/" in p else "top level" for p in other)
            types = Counter(f"`{gsi.file_suffix(p)}`" if gsi.file_suffix(p) else "no extension" for p in other)
            out.append(f"      - by folder: {count_list(folders)}")
            out.append(f"      - by file type: {count_list(types)}")
    if all(os_metadata(p) for category, _ in CATEGORIES for p in category_paths(diff, category)):
        out.append("    - **All of these are operating system metadata files.** All other files match.")
    out.append("    - The files are listed in the Appendix, *Files failing the package check*.")
    return out


def format_appendix(diff, arrangement_id):
    """Appendix section listing the files that differ from the last arrangement."""
    if diff is None or not any(diff.values()):
        return ""
    out = ["", "#### Files failing the package check (last arrangement)", "",
           f"Files that differ between the package and `{arrangement_id}`, the last arrangement recorded in the TRO.", ""]
    for category, meaning in CATEGORIES:
        if not diff[category]:
            continue
        out += [f"**{category.capitalize()}** ({meaning}):", ""]
        collapsed = Counter(filter(None, map(os_metadata, category_paths(diff, category))))
        out += [f"- {label}: {gsi.pluralize(n, 'file')}" for label, n in sorted(collapsed.items())]
        for item in diff[category]:
            path = item[0] if category == "mismatched" else item
            if os_metadata(path):
                continue
            out.append(f"- `{path}`")
            if category == "mismatched":
                out += [f"  - expected: `{item[1]}`", f"  - actual: `{item[2]}`"]
        out.append("")
    return "\n".join(out)


def box(ok):
    return "- [x]" if ok else "- [ ]"


def failure(check):
    if not check["ran"]:
        return f"**Not run**: {check['output']}"
    if "Traceback (most recent call last)" in check["output"]:
        return f"**Could not be checked** (tro-utils error): `{error_line(check['output'])}`"
    return f"**Failed**: `{error_line(check['output'])}`"


def deposit_root(jsonld):
    """The deposit root the report reader knows: the directory holding tro/."""
    return os.path.dirname(os.path.dirname(os.path.abspath(jsonld)))


def display_path(path, root, is_dir=False):
    """Path relative to the deposit root, as the report reader sees the deposit."""
    rel = os.path.relpath(os.path.abspath(path), root)
    if rel.startswith(".."):
        rel = path
    if is_dir:
        rel = "./" if rel == "." else rel.rstrip("/") + "/"
    return rel


def format_markdown(jsonld, package, ts, sig, pkg, version):
    root = deposit_root(jsonld)
    tro = display_path(jsonld, root)
    pkgdir = display_path(package, root, is_dir=True)
    ver = f"`tro-utils` {version}" if version else "`tro-utils`"
    out = ["### Integrity of the SIVACOR package", "",
           f"Checked with {ver} against `{tro}`", ""]

    if ts["ok"]:
        out.append("- [x] TRO Timestamp confirmed.")
    else:
        out.append(f"- [ ] TRO Timestamp: {failure(ts)}")

    if sig["ok"]:
        line = "- [x] TRO Signature: confirmed"
        if sig["signer"]:
            line += f", signed by {sig['signer']}"
        if sig["fingerprint"]:
            line += f" (key `{sig['fingerprint']}`)"
        out.append(line + ".")
        if sig.get("key_source"):
            out.append(f"  - Signing key confirmed: published in {sig['key_source']}"
                       f" for `{sig['key_email']}`, with the fingerprint of the key embedded in the TRO.")
        elif sig["embedded"]:
            out.append("  - Verified with the key embedded in the TRO: this shows the TRO is"
                       " self-consistent, not who signed it.")
            if sig.get("lookup_tried"):
                out.append("    The key was not found published for a trusted address"
                           " (WKD, keys.openpgp.org).")
    else:
        out.append(f"- [ ] TRO Signature: {failure(sig)}")

    line = f"{box(pkg['ok'])} Package contents: (`tro-utils verify-package -v`): "
    if pkg["ran"] and pkg["results"]:
        out.append(line + f"Comparing manifest against files in `{pkgdir}`:")
        last = last_arrangement(pkg)
        for arrangement, ok in pkg["results"]:
            line = (f"  - arrangement '{arrangement}' matches package contents of "
                    f"'{pkgdir}' {'✓' if ok else '✗'}")
            if not ok and arrangement != last[0]:
                line += " (an earlier state of the package, not expected to match)"
            out.append(line)
            if not ok and arrangement == last[0]:
                out += format_reason(pkg.get("diff"))
    else:
        out.append(line + failure(pkg))
    out.append("")
    return "\n".join(out)


def format_log(checks):
    parts = []
    for check in checks:
        parts += [f"$ {check['cmd']}", check["output"].rstrip(), ""]
    return "\n".join(parts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--jsonld", required=True, help="TRO JSON-LD declaration")
    parser.add_argument("--package", help="Package directory (default: <parent of tro/>/project, else <parent of tro/>)")
    parser.add_argument("--output", help="Markdown snippet to write (default: stdout)")
    parser.add_argument("--log", help="File for the full output of the tro-utils commands")
    parser.add_argument("--appendix", help="File for the list of files failing the package check"
                                           " (empty if the last arrangement matches)")
    parser.add_argument("--keyring", help="Key file to verify the signature with, instead of the embedded key")
    parser.add_argument("--fingerprint", action="append", default=[],
                        help="Fingerprint the signing key must have (repeatable)")
    parser.add_argument("--trusted-domain", action="append", default=[],
                        help="Domain whose addresses the key is looked up for (repeatable; default: sivacor.org)")
    parser.add_argument("--no-key-lookup", action="store_true",
                        help="Do not look up the embedded key outside the TRO (WKD, keys.openpgp.org)")
    parser.add_argument("--dry-run", action="store_true", help="Print the snippet, write nothing")
    args = parser.parse_args(argv)

    if not os.path.isfile(args.jsonld):
        print(f"ERROR: TRO file '{args.jsonld}' not found.", file=sys.stderr)
        return 1
    package = args.package or os.path.relpath(default_package(args.jsonld))
    if not os.path.isdir(package):
        print(f"ERROR: package directory '{package}' not found.", file=sys.stderr)
        return 1

    lookup = None
    if shutil.which(TRO_UTILS) is None:
        missing = {"ok": False, "ran": False, "output": "`tro-utils` not found; install requirements-sivacor.txt", "cmd": ""}
        ts = dict(missing)
        sig = dict(missing, embedded=True, signer=None, fingerprint=None)
        pkg = dict(missing, results=[], matched=[])
    else:
        ts = check_timestamp(args.jsonld)
        with tempfile.TemporaryDirectory() as workdir:
            if args.keyring or args.fingerprint or args.no_key_lookup:
                sig = check_signature(args.jsonld, args.keyring, args.fingerprint)
            else:
                found, lookup_log = lookup_key(args.jsonld, workdir, args.trusted_domain or TRUSTED_DOMAINS)
                lookup = {"cmd": "key lookup (WKD, keys.openpgp.org)", "output": lookup_log}
                if found:
                    sig = check_signature(args.jsonld, found["keyring"], [found["fingerprint"]])
                    sig.update(key_source=found["source"], key_email=found["email"])
                else:
                    sig = check_signature(args.jsonld)
                    sig["lookup_tried"] = True
        pkg = check_package(args.jsonld, package)

    last = last_arrangement(pkg)
    if last and not last[1]:
        pkg["diff"] = compare_package(args.jsonld, package, last[0])
    log = None if args.dry_run else args.log
    md = format_markdown(args.jsonld, package, ts, sig, pkg, tro_utils_version())
    if args.dry_run or not args.output:
        print(md)
    else:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(md + "\n")
    if args.appendix and not args.dry_run:
        with open(args.appendix, "w", encoding="utf-8") as fh:
            fh.write(format_appendix(pkg.get("diff"), last[0] if last else ""))
    if log:
        with open(log, "w", encoding="utf-8") as fh:
            fh.write(format_log([c for c in (ts, lookup, sig, pkg) if c and c["cmd"]]))
    for name, check in (("timestamp", ts), ("signature", sig), ("package", pkg)):
        print(f"verify_sivacor_tro: {name}: {'OK' if check['ok'] else 'NOT VERIFIED'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
