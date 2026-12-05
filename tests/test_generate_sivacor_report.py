#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Author(s): Lars Vilhuber
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.

"""Tests for generate_sivacor_report.py. Run: python3 tests/test_generate_sivacor_report.py"""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import generate_sivacor_report as gsr

TEMPLATE = os.path.join(ROOT, "template", "SIVACOR_report.md")


class ParseTitleTest(unittest.TestCase):
    def test_template_convention(self):
        text = "# [AER-2023-1486.R3] [Some Title: A Study Validation and Replication results]\n\nbody"
        self.assertEqual(gsr.parse_title(text), ("AER-2023-1486.R3", "Some Title: A Study"))

    def test_suffix_outside_brackets(self):
        text = "# [AEJPol-2017-0097] [Some Title] Validation and Replication results\n"
        self.assertEqual(gsr.parse_title(text), ("AEJPol-2017-0097", "Some Title"))

    def test_unbracketed_title(self):
        self.assertEqual(gsr.parse_title("# Some Title\n"), ("", "Some Title"))

    def test_unfilled_placeholder(self):
        text = "# [MC number] [Manuscript Title] Validation and Replication results\n"
        self.assertEqual(gsr.parse_title(text), ("", ""))

    def test_no_heading(self):
        self.assertEqual(gsr.parse_title("no heading here\n"), ("", ""))


class BuildReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.indir = self.tmp.name
        snippets = {
            "sivacor-partb-computing-environment.md": f"{gsr.VERIFICATION_BOX} (SIVACOR).\n\n- CPUs: 16\n",
            "sivacor-partb-replication-steps.md": f"{gsr.VERIFICATION_BOX} (SIVACOR).\n\n- Step 1: main.jl\n",
            "sivacor-partb-findings.md": "### Integrity of the SIVACOR package\n",
            "sivacor-partb-appendix.md": "- Initial arrangement: 74 files.\n",
        }
        for name, content in snippets.items():
            with open(os.path.join(self.indir, name), "w", encoding="utf-8") as f:
                f.write(content)
        with open(TEMPLATE, encoding="utf-8") as f:
            self.template = f.read()

    def test_fills_title_date_and_snippets(self):
        out = gsr.build_report(self.template, self.indir, "AER-1", "A Title", today=date(2026, 12, 4))
        self.assertTrue(out.startswith("# AER-1: A Title\n"))
        self.assertIn("December 04, 2026", out)
        self.assertIn("> [!NOTE]", out)
        for text in ("- CPUs: 16", "- Step 1: main.jl", "### Integrity of the SIVACOR package",
                     "- Initial arrangement: 74 files."):
            self.assertIn(text, out)
        self.assertNotIn("{{ ", out)

    def test_drops_repeated_verification_box(self):
        out = gsr.build_report(self.template, self.indir, "AER-1", "A Title")
        self.assertNotIn(gsr.VERIFICATION_BOX, out)
        self.assertIn("trusted verification system (SIVACOR)", out)

    def test_missing_title_keeps_placeholder(self):
        out = gsr.build_report(self.template, self.indir, "", "")
        self.assertTrue(out.startswith(gsr.TITLE_PLACEHOLDER))


class MainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.indir = os.path.join(self.tmp.name, "generated")
        os.mkdir(self.indir)
        self.report = os.path.join(self.tmp.name, "REPLICATION.md")
        with open(self.report, "w", encoding="utf-8") as f:
            f.write("# [AER-1] [A Title Validation and Replication results]\n")

    def run_main(self, *extra):
        argv = ["--indir", self.indir, "--template", TEMPLATE, "--report", self.report, *extra]
        with redirect_stdout(io.StringIO()):
            return gsr.main(argv)

    def test_fails_without_findings(self):
        self.assertEqual(self.run_main(), 1)

    def test_writes_report_and_fills_missing_snippets(self):
        with open(os.path.join(self.indir, gsr.REQUIRED_SNIPPET), "w", encoding="utf-8") as f:
            f.write("findings\n")
        self.assertEqual(self.run_main(), 0)
        with open(os.path.join(self.indir, "SIVACOR-report.md"), encoding="utf-8") as f:
            out = f.read()
        self.assertTrue(out.startswith("# AER-1: A Title\n"))
        self.assertIn("Not available.", out)

    def test_fails_without_report(self):
        with open(os.path.join(self.indir, gsr.REQUIRED_SNIPPET), "w", encoding="utf-8") as f:
            f.write("findings\n")
        self.assertEqual(self.run_main("--report", os.path.join(self.tmp.name, "missing.md")), 1)


if __name__ == "__main__":
    unittest.main()
