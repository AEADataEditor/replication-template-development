#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Author(s): Lars Vilhuber
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.

"""Tests for tools/normalize_jiraticket.sh. Run: python3 tests/test_normalize_jiraticket.py

Jira resolves a bare number as its internal issue ID, not as AEAREP-<n>
(AEADataEditor/replication-template-development#177), so every ticket the
pipeline hands to a Jira tool must be a full key.
"""
import os
import subprocess
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELPER = os.path.join(REPO, 'tools', 'normalize_jiraticket.sh')


def normalize(value):
    script = f'. "{HELPER}"\nnormalize_jiraticket "$1"'
    return subprocess.run(['bash', '-c', script, 'bash', value], capture_output=True,
                          text=True, check=True).stdout.rstrip('\n')


class TestNormalizeJiraticket(unittest.TestCase):
    def test_bare_number_expanded(self):
        self.assertEqual(normalize('10338'), 'AEAREP-10338')

    def test_full_key_unchanged(self):
        self.assertEqual(normalize('AEAREP-10338'), 'AEAREP-10338')

    def test_lowercase_key_uppercased(self):
        self.assertEqual(normalize('aearep-10338'), 'AEAREP-10338')

    def test_whitespace_trimmed(self):
        self.assertEqual(normalize('  10338 \n'), 'AEAREP-10338')

    def test_empty_stays_empty(self):
        self.assertEqual(normalize(''), '')

    def test_other_values_unchanged(self):
        self.assertEqual(normalize('OTHER-12'), 'OTHER-12')
        self.assertEqual(normalize('aearep-10338-2'), 'aearep-10338-2')


if __name__ == '__main__':
    unittest.main()
