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
        _, md, _, run, _ = self.run_main({
            "verify-timestamp": (0, TS_OK), "verify-signature": (0, SIG_OK), "verify-package": (0, PKG_OK)},
            extra=["--keyring", "k.asc", "--fingerprint", "ABC"])
        sig_cmd = run.call_args_list[1].args[0]
        self.assertNotIn("--use-embedded-key", sig_cmd)
        self.assertIn("k.asc", sig_cmd)
        self.assertIn("ABC", sig_cmd)
        self.assertNotIn("self-consistent", md)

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
