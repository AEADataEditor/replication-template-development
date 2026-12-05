#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Author(s): Lars Vilhuber
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.

"""Tests for verify_sivacor_tro.py. Run: python3 tests/test_verify_sivacor_tro.py"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import verify_sivacor_tro as vst

TS_OK = "Warning: The TRO was created with tro-utils 0.5.2\nVerification: OK\n"
SIG_OK = ("Signature: OK\nSigned by: Admin SIVACOR <admin@sivacor.org>\n"
          "Key fingerprint: F7DB48539F207AD4612DC408D8BB2071862AFF4A\n"
          "Warning: verified with the key embedded in the TRO\n")
PKG_OK = ("Verifying that arrangement 'arrangement/0' matches package contents of 'p' ✗\n"
          "  Mismatched Files Found\n"
          "Verifying that arrangement 'arrangement/1' matches package contents of 'p' ✓\n")
PKG_NONE = ("Verifying that arrangement 'arrangement/0' matches package contents of 'p' ✗\n"
            "Verifying that arrangement 'arrangement/1' matches package contents of 'p' ✗\n")
TRACEBACK = ("Traceback (most recent call last):\n  File \"x\", line 1\n"
             "FileNotFoundError: [Errno 2] No such file or directory: 'openssl'\n")


class Deposit:
    """A temporary deposit with <root>/tro/tro-x.jsonld and <root>/project/."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        os.makedirs(os.path.join(root, "tro"))
        os.makedirs(os.path.join(root, "project"))
        self.jsonld = os.path.join(root, "tro", "tro-x.jsonld")
        with open(self.jsonld, "w") as fh:
            json.dump({"@graph": [{"trov:hasArrangement": [
                {"@id": "arrangement/0", "rdfs:comment": "Before executing workflow"},
                {"@id": "arrangement/1", "rdfs:comment": "After executing workflow step 1"},
            ]}]}, fh)
        self.root = root
        return self

    def __exit__(self, *exc):
        self.tmp.cleanup()


def fake_run(outputs):
    """Return a run() replacement answering per subcommand."""
    def run(cmd):
        return outputs[cmd[1]]
    return run


class KeyLookupTest(unittest.TestCase):
    FPR = "F7DB48539F207AD4612DC408D8BB2071862AFF4A"

    def lookup(self, wkd=None, koo=None, emails=("admin@sivacor.org",), tro_email="admin@sivacor.org"):
        with tempfile.TemporaryDirectory() as workdir, \
                mock.patch.object(vst.shutil, "which", return_value="/usr/bin/gpg"), \
                mock.patch.object(vst, "embedded_key_info", return_value=("KEY", tro_email)), \
                mock.patch.object(vst, "key_fingerprints_and_emails", return_value=([self.FPR], list(emails))), \
                mock.patch.object(vst, "wkd_keyring", return_value=wkd) as wkd_mock, \
                mock.patch.object(vst, "koo_keyring", return_value=koo) as koo_mock, \
                mock.patch.object(vst, "run", return_value=(0, "")):
            found, log = vst.lookup_key("tro.jsonld", workdir)
            return found, log, wkd_mock, koo_mock

    def test_trusted_emails_filters_and_dedupes(self):
        self.assertEqual(vst.trusted_emails(
            ["Admin@SIVACOR.org", None, "x@attacker.org", "admin@sivacor.org", "editors@sivacor.org"],
            ["sivacor.org"]), ["admin@sivacor.org", "editors@sivacor.org"])

    def test_wkd_first(self):
        found, log, _, koo = self.lookup(wkd="/w/wkd-key.asc", koo="/w/koo-key.asc")
        self.assertEqual(found["source"], "the Web Key Directory (WKD) of sivacor.org")
        self.assertEqual((found["keyring"], found["fingerprint"], found["email"]),
                         ("/w/wkd-key.asc", self.FPR, "admin@sivacor.org"))
        koo.assert_not_called()
        self.assertIn("found, fingerprint matches", log)

    def test_keys_openpgp_org_second(self):
        found, _, _, _ = self.lookup(koo="/w/koo-key.asc")
        self.assertTrue(found["source"].startswith("keys.openpgp.org"))

    def test_untrusted_domain_is_not_looked_up(self):
        found, log, wkd, koo = self.lookup(emails=("x@attacker.org",), tro_email="x@attacker.org",
                                           wkd="/w/wkd-key.asc")
        self.assertIsNone(found)
        wkd.assert_not_called()
        koo.assert_not_called()
        self.assertIn("none", log)

    def test_no_embedded_key(self):
        with mock.patch.object(vst.shutil, "which", return_value="/usr/bin/gpg"), \
                mock.patch.object(vst, "embedded_key_info", return_value=(None, None)):
            found, log = vst.lookup_key("tro.jsonld", "/nonexistent")
        self.assertIsNone(found)
        self.assertIn("no public key embedded", log)

    def test_embedded_key_info_reads_tro(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tro.jsonld")
            with open(path, "w") as fh:
                json.dump({"@graph": [{"trov:wasAssembledBy": {
                    "trov:publicKey": "-----BEGIN PGP PUBLIC KEY BLOCK-----", "schema:email": "admin@sivacor.org"}}]}, fh)
            self.assertEqual(vst.embedded_key_info(path),
                             ("-----BEGIN PGP PUBLIC KEY BLOCK-----", "admin@sivacor.org"))


class VerifyTest(unittest.TestCase):
    def run_main(self, outputs, extra=()):
        with Deposit() as dep, \
                mock.patch.object(vst.shutil, "which", return_value="/bin/tro-utils"), \
                mock.patch.object(vst, "run", side_effect=fake_run(outputs)) as run, \
                mock.patch.object(vst, "tro_utils_version", return_value="0.5.4"):
            out = os.path.join(dep.root, "out.md")
            log = os.path.join(dep.root, "out.log")
            rc = vst.main(["--jsonld", dep.jsonld, "--output", out, "--log", log, *extra])
            with open(out) as fh:
                md = fh.read()
            with open(log) as fh:
                logtext = fh.read()
            return rc, md, logtext, run, dep

    def test_all_pass(self):
        rc, md, log, run, dep = self.run_main({
            "verify-timestamp": (0, TS_OK), "verify-signature": (0, SIG_OK), "verify-package": (0, PKG_OK)})
        self.assertEqual(rc, 0)
        self.assertTrue(md.startswith("### Integrity of the SIVACOR package"))
        self.assertEqual(md.count("- [x]"), 3)
        self.assertIn("- [x] TRO Timestamp confirmed.", md)
        self.assertIn("Admin SIVACOR", md)
        self.assertIn("  - Verified with the key embedded in the TRO", md)
        self.assertIn("Checked with `tro-utils` 0.5.4 against `tro/tro-x.jsonld`\n", md)
        self.assertIn("Comparing manifest against files in `project/`:", md)
        self.assertIn("  - arrangement 'arrangement/0' matches package contents of 'project/' ✗", md)
        self.assertIn("  - arrangement 'arrangement/1' matches package contents of 'project/' ✓", md)
        self.assertNotIn(dep.root, md)
        self.assertIn("$ tro-utils verify-package -v", log)
        cmds = [c.args[0] for c in run.call_args_list]
        self.assertIn("--use-embedded-key", cmds[1])
        self.assertEqual(cmds[2][1:3], ["verify-package", "-v"])
        self.assertTrue(cmds[2][-1].endswith("project"))

    def test_keyring_replaces_embedded_key(self):
        with mock.patch.object(vst, "lookup_key") as lookup:
            _, md, _, run, _ = self.run_main({
                "verify-timestamp": (0, TS_OK), "verify-signature": (0, SIG_OK), "verify-package": (0, PKG_OK)},
                extra=["--keyring", "k.asc", "--fingerprint", "ABC"])
        lookup.assert_not_called()
        sig_cmd = run.call_args_list[1].args[0]
        self.assertNotIn("--use-embedded-key", sig_cmd)
        self.assertIn("k.asc", sig_cmd)
        self.assertIn("ABC", sig_cmd)
        self.assertNotIn("self-consistent", md)

    def test_published_key_is_used_and_named(self):
        found = {"keyring": "/tmp/w/wkd-key.asc", "fingerprint": "F7DB48539F207AD4612DC408D8BB2071862AFF4A",
                 "source": "the Web Key Directory (WKD) of sivacor.org", "email": "admin@sivacor.org"}
        with mock.patch.object(vst, "lookup_key", return_value=(found, "lookup log")):
            _, md, log, run, _ = self.run_main({
                "verify-timestamp": (0, TS_OK), "verify-signature": (0, SIG_OK), "verify-package": (0, PKG_OK)})
        sig_cmd = run.call_args_list[1].args[0]
        self.assertNotIn("--use-embedded-key", sig_cmd)
        self.assertEqual(sig_cmd[2:6], ["--keyring", found["keyring"], "--fingerprint", found["fingerprint"]])
        self.assertIn("  - Signing key confirmed: published in the Web Key Directory (WKD) of sivacor.org"
                      " for `admin@sivacor.org`", md)
        self.assertNotIn("self-consistent", md)
        self.assertIn("$ key lookup (WKD, keys.openpgp.org)\nlookup log", log)

    def test_key_not_found_falls_back_to_embedded_key(self):
        with mock.patch.object(vst, "lookup_key", return_value=(None, "not found")):
            _, md, _, run, _ = self.run_main({
                "verify-timestamp": (0, TS_OK), "verify-signature": (0, SIG_OK), "verify-package": (0, PKG_OK)})
        self.assertIn("--use-embedded-key", run.call_args_list[1].args[0])
        self.assertIn("self-consistent, not who signed it.", md)
        self.assertIn("The key was not found published for a trusted address", md)

    def test_no_key_lookup(self):
        with mock.patch.object(vst, "lookup_key") as lookup:
            _, md, _, run, _ = self.run_main({
                "verify-timestamp": (0, TS_OK), "verify-signature": (0, SIG_OK), "verify-package": (0, PKG_OK)},
                extra=["--no-key-lookup"])
        lookup.assert_not_called()
        self.assertIn("--use-embedded-key", run.call_args_list[1].args[0])
        self.assertNotIn("not found published", md)

    def test_failures_are_reported_not_raised(self):
        rc, md, _, _, _ = self.run_main({
            "verify-timestamp": (1, TRACEBACK),
            "verify-signature": (1, "Error: Signature verification failed\n"),
            "verify-package": (0, PKG_NONE)})
        self.assertEqual(rc, 0)
        self.assertEqual(md.count("- [ ]"), 3)
        self.assertIn("Could not be checked", md)
        self.assertIn("openssl", md)
        self.assertIn("Error: Signature verification failed", md)
        self.assertEqual(md.count("✗"), 2)

    def test_tro_utils_missing(self):
        with Deposit() as dep, mock.patch.object(vst.shutil, "which", return_value=None), \
                mock.patch.object(vst, "run") as run:
            out = os.path.join(dep.root, "out.md")
            self.assertEqual(vst.main(["--jsonld", dep.jsonld, "--output", out]), 0)
            with open(out) as fh:
                md = fh.read()
            run.assert_not_called()
            self.assertEqual(md.count("**Not run**"), 3)

    def test_default_package_falls_back_to_tro_parent(self):
        with Deposit() as dep:
            self.assertEqual(vst.default_package(dep.jsonld), os.path.join(dep.root, "project"))
            os.rmdir(os.path.join(dep.root, "project"))
            self.assertEqual(vst.default_package(dep.jsonld), dep.root)

    def test_missing_jsonld_is_an_error(self):
        self.assertEqual(vst.main(["--jsonld", "/nonexistent/tro.jsonld"]), 1)


if __name__ == "__main__":
    unittest.main()
