#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Author(s): Lars Vilhuber
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.

"""Tests for tools/jira_download_attachments.py. Run: python3 tests/test_jira_download_attachments.py

Jira reads a bare number as its internal issue ID, so a bare ticket would list
another case's attachments (AEADataEditor/replication-template-development#177).
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import jira_download_attachments as jda


def fake_jira(returned_key):
    attachment = MagicMock(size=2048, content="https://example.invalid/a", id="1")
    attachment.filename = "manuscript.pdf"
    issue = MagicMock()
    issue.key = returned_key
    issue.fields.attachment = [attachment]
    jira = MagicMock()
    jira.issue.return_value = issue
    return jira


class TestListAttachments(unittest.TestCase):
    def test_bare_number_is_requested_as_full_key(self):
        jira = fake_jira("AEAREP-10338")
        with patch.object(jda, "get_jira_client", return_value=jira):
            result = jda.list_attachments("10338")
        jira.issue.assert_called_once_with("AEAREP-10338")
        self.assertEqual([a["filename"] for a in result], ["manuscript.pdf"])

    def test_lowercase_key_is_uppercased(self):
        jira = fake_jira("AEAREP-10338")
        with patch.object(jda, "get_jira_client", return_value=jira):
            jda.list_attachments("aearep-10338")
        jira.issue.assert_called_once_with("AEAREP-10338")

    def test_attachments_of_a_different_issue_are_refused(self):
        jira = fake_jira("AEAREP-292")
        with patch.object(jda, "get_jira_client", return_value=jira):
            self.assertEqual(jda.list_attachments("AEAREP-10338"), [])


class TestSameName(unittest.TestCase):
    """Jira allows several attachments of one name; only the newest may be saved."""

    def run_tool(self, attachments, **kwargs):
        """Download [(filename, created, content), ...]; return (stdout, stderr, {file: content})."""
        jira = fake_jira("AEAREP-1")
        fakes = []
        for number, (name, created, content) in enumerate(attachments):
            fake = MagicMock(size=len(content), content=content, id=str(number), created=created)
            fake.filename = name
            fakes.append(fake)
        jira.issue.return_value.fields.attachment = fakes
        jira._session.get.side_effect = lambda content: MagicMock(content=content)
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as d, patch.object(jda, "get_jira_client", return_value=jira), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            jda.download_attachments("AEAREP-1", d, **kwargs)
            files = {}
            for name in os.listdir(d):
                with open(os.path.join(d, name), "rb") as f:
                    files[name] = f.read()
        return out.getvalue(), err.getvalue(), files

    OLD = ("JEP-1.pdf", "2026-12-15T12:38:28.000-0500", b"old")
    NEW = ("JEP-1.pdf", "2026-12-21T12:56:56.731-0500", b"new")

    def test_newest_wins_in_either_order(self):
        for order in ([self.NEW, self.OLD], [self.OLD, self.NEW]):
            out, err, files = self.run_tool(order)
            self.assertEqual(files, {"JEP-1.pdf": b"new"})
            self.assertEqual(out.count("Downloaded: JEP-1.pdf"), 1)
            self.assertIn("Warning", err)
            self.assertIn("2026-12-15", err)

    def test_dates_are_compared_across_utc_offsets(self):
        earlier = ("a.pdf", "2026-11-01T01:50:00.000-0400", b"old")  # 05:50 UTC
        later = ("a.pdf", "2026-11-01T01:10:00.000-0500", b"new")    # 06:10 UTC
        self.assertEqual(self.run_tool([later, earlier])[2], {"a.pdf": b"new"})

    def test_different_names_are_all_kept_without_a_warning(self):
        _, err, files = self.run_tool([self.NEW, ("form.pdf", self.OLD[1], b"form")])
        self.assertEqual(files, {"JEP-1.pdf": b"new", "form.pdf": b"form"})
        self.assertNotIn("Warning", err)

    def test_list_shows_every_attachment(self):
        out, _, files = self.run_tool([self.NEW, self.OLD], list_only=True)
        self.assertEqual(out.count("JEP-1.pdf"), 2)
        self.assertEqual(files, {})


if __name__ == "__main__":
    unittest.main()
