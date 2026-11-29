#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Author(s): Lars Vilhuber
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.

"""Tests for tools/jira_download_attachments.py. Run: python3 tests/test_jira_download_attachments.py

Jira reads a bare number as its internal issue ID, so a bare ticket would list
another case's attachments (AEADataEditor/replication-template-development#177).
"""
import os
import sys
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


if __name__ == "__main__":
    unittest.main()
