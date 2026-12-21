#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Author(s): Lars Vilhuber
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.

"""Tests for tools/jira_find_task_by_icpsr.py. Run: python3 tests/test_jira_find_task_by_icpsr.py

The "Prepare Part A/B" sub-tasks inherit the parent's openICPSR project number
and have higher keys, so the lookup must exclude sub-tasks: otherwise
aearep-10717 resolved to its sub-task AEAREP-10727, which has no attachments.
"""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import jira_find_task_by_icpsr as jft


def fake_jira(fields, keys):
    jira = MagicMock()
    jira.fields.return_value = fields
    issues = []
    for key in keys:
        issue = MagicMock()
        issue.key = key
        issues.append(issue)
    jira.search_issues.return_value = issues
    return jira


ICPSR_FIELD = [{"name": "openICPSR Project Number", "id": "customfield_10043"}]


class TestFindTaskByIcpsr(unittest.TestCase):
    def run_lookup(self, fields, keys=("AEAREP-10717",)):
        jira = fake_jira(fields, list(keys))
        with patch.object(jft, "get_jira_client", return_value=jira):
            result = jft.find_task_by_icpsr("262140")
        jql = jira.search_issues.call_args[0][0]
        return result, jql

    def test_query_excludes_subtasks(self):
        result, jql = self.run_lookup(ICPSR_FIELD)
        self.assertEqual(result, "AEAREP-10717")
        self.assertIn('cf[10043] = "262140"', jql)
        self.assertIn("issuetype not in subTaskIssueTypes()", jql)
        self.assertTrue(jql.endswith("ORDER BY key DESC"))

    def test_fallback_query_excludes_subtasks(self):
        result, jql = self.run_lookup([])
        self.assertIn('"openICPSR Project Number" = "262140"', jql)
        self.assertIn("issuetype not in subTaskIssueTypes()", jql)

    def test_query_does_not_restrict_to_task_type(self):
        # Revisions may be filed as e.g. "Urgent Request"
        _, jql = self.run_lookup(ICPSR_FIELD)
        self.assertNotIn("issuetype =", jql)
        self.assertNotIn("issuetype in (", jql)

    def test_no_match_returns_empty(self):
        result, _ = self.run_lookup(ICPSR_FIELD, keys=())
        self.assertEqual(result, "")

    def test_no_client_returns_empty(self):
        with patch.object(jft, "get_jira_client", return_value=None):
            self.assertEqual(jft.find_task_by_icpsr("262140"), "")


if __name__ == "__main__":
    unittest.main()
