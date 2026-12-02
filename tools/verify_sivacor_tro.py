#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Author(s): Lars Vilhuber
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.

"""
Verify the integrity of a SIVACOR TRO and its replication package.

Runs three tro-utils checks and writes a Markdown snippet summarizing them:

    tro-utils verify-timestamp  <tro.jsonld>
    tro-utils verify-signature  <tro.jsonld>   (embedded key unless --keyring/--fingerprint)
    tro-utils verify-package -v <tro.jsonld> <package>

The full output of all three commands is written to a log file. A failed or
unavailable check is reported in the snippet; it does not make this script
fail, so the rest of the SIVACOR Part B is still generated.

Usage:
    verify_sivacor_tro.py --jsonld <file> [--package <dir>] [--output <md>] [--log <file>]
                          [--keyring <file>] [--fingerprint <fpr> ...] [--dry-run]
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata

TRO_UTILS = "tro-utils"
TIMEOUT = 1800
PKG_LINE = re.compile(r"^Verifying that arrangement '([^']+)' matches package contents of '[^']*'\s*(✓|✗)")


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


def run(cmd):
    """Run cmd, return (returncode, combined output). returncode None means it could not run."""
    env = dict(os.environ, COLUMNS="250", NO_COLOR="1", TERM="dumb")
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, env=env, timeout=TIMEOUT, check=False)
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


def arrangement_labels(jsonld):
    try:
        with open(jsonld, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    graph = data.get("@graph", [data]) if isinstance(data, dict) else []
    labels = {}
    for node in graph:
        for arr in node.get("trov:hasArrangement", []) if isinstance(node, dict) else []:
            if isinstance(arr, dict) and "@id" in arr:
                labels[arr["@id"]] = arr.get("rdfs:comment", "")
    return labels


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


def check_package(jsonld, package):
    cmd = [TRO_UTILS, "verify-package", "-v", jsonld, package]
    rc, out = run(cmd)
    results = [(m.group(1), m.group(2) == "✓") for m in map(PKG_LINE.match, out.splitlines()) if m]
    matched = [a for a, ok in results if ok]
    return {"ok": rc == 0 and bool(matched), "ran": rc is not None, "output": out,
            "cmd": " ".join(cmd), "results": results, "matched": matched}


def box(ok):
    return "- [x]" if ok else "- [ ]"


def failure(check):
    if not check["ran"]:
        return f"**Not run**: {check['output']}"
    if "Traceback (most recent call last)" in check["output"]:
        return f"**Could not be checked** (tro-utils error): `{error_line(check['output'])}`"
    return f"**Failed**: `{error_line(check['output'])}`"


def format_markdown(jsonld, package, ts, sig, pkg, version, log, labels):
    out = ["### Integrity of the SIVACOR package", ""]
    ver = f"`tro-utils` {version}" if version else "`tro-utils`"
    intro = f"Checked with {ver} against `{jsonld}`"
    if log:
        intro += f" (full output: `{log}`)"
    out += [intro + ".", ""]

    line = f"{box(ts['ok'])} Timestamp (`tro-utils verify-timestamp`): "
    line += "the trusted timestamp of the TRO verifies." if ts["ok"] else failure(ts)
    out.append(line)

    line = f"{box(sig['ok'])} Signature (`tro-utils verify-signature`): "
    if sig["ok"]:
        line += "the signature of the TRO verifies"
        if sig["signer"]:
            line += f", signed by {sig['signer']}"
        if sig["fingerprint"]:
            line += f" (key `{sig['fingerprint']}`)"
        line += "."
        if sig["embedded"]:
            line += (" Verified with the key embedded in the TRO: this shows the TRO is"
                     " self-consistent, not who signed it.")
    else:
        line += failure(sig)
    out.append(line)

    line = f"{box(pkg['ok'])} Package (`tro-utils verify-package -v`): "
    if pkg["ok"]:
        names = ", ".join(
            f"`{a}`" + (f" ({labels[a]})" if labels.get(a) else "") for a in pkg["matched"])
        line += f"the files in `{package}` match arrangement {names} recorded in the TRO."
        if pkg["results"] and pkg["results"][-1][0] not in pkg["matched"]:
            line += " They do not match the last arrangement recorded in the TRO."
    elif pkg["ran"] and pkg["results"]:
        line += (f"**Failed**: the files in `{package}` match none of the "
                 f"{len(pkg['results'])} arrangements recorded in the TRO.")
    else:
        line += failure(pkg)
    out.append(line)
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
    parser.add_argument("--keyring", help="Key file to verify the signature with, instead of the embedded key")
    parser.add_argument("--fingerprint", action="append", default=[],
                        help="Fingerprint the signing key must have (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="Print the snippet, write nothing")
    args = parser.parse_args(argv)

    if not os.path.isfile(args.jsonld):
        print(f"ERROR: TRO file '{args.jsonld}' not found.", file=sys.stderr)
        return 1
    package = args.package or os.path.relpath(default_package(args.jsonld))
    if not os.path.isdir(package):
        print(f"ERROR: package directory '{package}' not found.", file=sys.stderr)
        return 1

    if shutil.which(TRO_UTILS) is None:
        missing = {"ok": False, "ran": False, "output": "`tro-utils` not found; install requirements-sivacor.txt", "cmd": ""}
        ts = dict(missing)
        sig = dict(missing, embedded=True, signer=None, fingerprint=None)
        pkg = dict(missing, results=[], matched=[])
    else:
        ts = check_timestamp(args.jsonld)
        sig = check_signature(args.jsonld, args.keyring, args.fingerprint)
        pkg = check_package(args.jsonld, package)

    log = None if args.dry_run else args.log
    md = format_markdown(args.jsonld, package, ts, sig, pkg, tro_utils_version(), log,
                         arrangement_labels(args.jsonld))
    if args.dry_run or not args.output:
        print(md)
    else:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(md + "\n")
    if log:
        with open(log, "w", encoding="utf-8") as fh:
            fh.write(format_log([c for c in (ts, sig, pkg) if c["cmd"]]))
    for name, check in (("timestamp", ts), ("signature", sig), ("package", pkg)):
        print(f"verify_sivacor_tro: {name}: {'OK' if check['ok'] else 'NOT VERIFIED'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
