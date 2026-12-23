#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Lars Vilhuber and contributors.
# Author(s): Lars Vilhuber
# Licensed under the BSD 3-Clause License; see the LICENSE file at the repository root.

"""Tests for tools/run_pii_checker.py. Run: python3 tests/test_run_pii_checker.py

pii-checker is replaced by a stub interface.py that writes the two workbooks;
the LLM server by a small fake OpenAI-compatible server (GET /v1/models,
POST /v1/chat/completions) on a free local port.
"""
import datetime
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import run_pii_checker  # noqa: E402

try:
    import openpyxl
except ImportError:
    openpyxl = None

# Writes the workbooks the way pii-checker --strip-details does (Overview sheet only)
STUB_INTERFACE = """import os, sys
from openpyxl import Workbook
assert '--strip-details' in sys.argv and os.environ['LLM_PROVIDER'] == 'openai'
assert sys.argv[sys.argv.index('--model') + 1] == os.environ['LLM_MODEL']
assert os.environ['OPENAI_BASE_URL'].endswith('/v1') and os.environ['OPENAI_API_KEY']
package = sys.argv[1]
with open('think.txt', 'w') as f:  # in the checker directory, the working directory
    f.write(os.environ['LLM_THINK'])
if os.environ.get('STUB_FAIL'):
    sys.exit(0)  # pii-checker logs a failed package and exits 0
for name, extra in (('pii_checker_results.xlsx', 'Jane Doe'), ('pii_checker_results-nodetails.xlsx', None)):
    wb = Workbook()
    ws = wb.active
    ws.title = 'Overview'
    ws.append(['Metric', 'Value'])
    for row in (['Columns checked', 12], ['Flagged: direct PII', 2],
                ['Flagged: possible indirect PII', 3], ['Flagged: internal ID', 1]):
        ws.append(row)
    if extra:
        wb.create_sheet('Results').append([extra])
    wb.save(os.path.join(package, name))
"""


class FakeServer:
    """An OpenAI-compatible server in a thread: lists `models`, and answers chat
    completions with `completion_tokens` tokens, and llama.cpp's timings if
    `tokens_per_sec` is set. Records the requests it gets."""

    def __init__(self, models=('gemma4-26b', 'qwen4'), completion_tokens=64, tokens_per_sec=None):
        self.models, self.completion_tokens, self.tokens_per_sec = list(models), completion_tokens, tokens_per_sec
        self.requests = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                fake.requests.append(('GET', self.path, None))
                if self.path == '/v1/models':
                    self.reply(200, {'object': 'list', 'data': [{'id': m, 'object': 'model'} for m in fake.models]})
                else:
                    self.reply(404, {'error': 'not found'})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                fake.requests.append(('POST', self.path, body))
                if self.path != '/v1/chat/completions':
                    return self.reply(404, {'error': 'not found'})
                if body.get('model') not in fake.models:
                    return self.reply(400, {'error': 'model not found'})
                result = {'choices': [{'message': {'role': 'assistant', 'content': '2, 3, 5'}}],
                          'usage': {'prompt_tokens': 12, 'completion_tokens': fake.completion_tokens}}
                if fake.tokens_per_sec is not None:
                    result['timings'] = {'predicted_per_second': fake.tokens_per_sec}
                self.reply(200, result)

        self.httpd = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def chats(self):
        return [body for method, path, body in self.requests if path == '/v1/chat/completions']

class TestEndpoint(unittest.TestCase):
    def route_file(self, lines):
        path = os.path.join(tempfile.mkdtemp(), 'route')
        self.addCleanup(shutil.rmtree, os.path.dirname(path))
        with open(path, 'w') as f:
            f.write("Iface\tDestination\tGateway\tFlags\n" + ''.join(l + '\n' for l in lines))
        return path

    def test_default_gateway_is_decoded(self):
        path = self.route_file(["eth0\t000011AC\t00000000\t0001", "eth0\t00000000\t010011AC\t0003"])
        self.assertEqual(run_pii_checker.default_gateway(path), '172.17.0.1')

    def test_no_default_route(self):
        path = self.route_file(["eth0\t000011AC\t00000000\t0001"])
        self.assertIsNone(run_pii_checker.default_gateway(path))
        self.assertIsNone(run_pii_checker.default_gateway('/nonexistent/route'))

    def test_precedence(self):
        path = self.route_file(["eth0\t00000000\t010011AC\t0003"])
        resolve = run_pii_checker.resolve_endpoint
        self.assertEqual(resolve('http://x:1', {'LLM_ENDPOINT': 'http://y:2'}, path), 'http://x:1')
        self.assertEqual(resolve(None, {'LLM_ENDPOINT': 'http://y:2', 'OLLAMA_ENDPOINTS': 'http://z:3'}, path),
                         'http://y:2')
        self.assertEqual(resolve(None, {'OLLAMA_ENDPOINTS': 'http://y:2, http://z:3'}, path), 'http://y:2')
        self.assertEqual(resolve(None, {}, path), 'http://172.17.0.1:11434')
        self.assertEqual(resolve(None, {}, '/nonexistent/route'), 'http://localhost:11434')

    def test_base_url_adds_v1_once(self):
        for endpoint in ('http://h:1', 'http://h:1/', 'http://h:1/v1', 'http://h:1/v1/'):
            self.assertEqual(run_pii_checker.base_url(endpoint), 'http://h:1/v1')

class TestSummary(unittest.TestCase):
    def test_counts_and_paths(self):
        text = run_pii_checker.summarize(
            {'Columns checked': 12, 'Flagged: direct PII': 2,
             'Flagged: possible indirect PII': 3, 'Flagged: internal ID': 1},
            'gemma4-26b', 'generated/n.xlsx', 'pii-checker-full/f.xlsx')
        self.assertIn('12 columns checked, 2 direct PII, 3 possible indirect PII, 1 internal IDs', text)
        self.assertIn('{{generated/n.xlsx}}', text)
        self.assertIn('{{pii-checker-full/f.xlsx}}', text)

    def test_link_to_the_pipeline_run_and_expiry_date(self):
        environ = {'BITBUCKET_BUILD_NUMBER': '7', 'BITBUCKET_STEP_UUID': '{ab-12}',
                   'BITBUCKET_GIT_HTTP_ORIGIN': 'https://bitbucket.org/ws/aearep-1'}
        text = run_pii_checker.summarize({}, 'm', 'a', 'b', environ, datetime.date(2026, 11, 13))
        self.assertIn('Artifacts tab of pipeline run '
                      '[#7|https://bitbucket.org/ws/aearep-1/pipelines/results/7/steps/%7Bab-12%7D] '
                      'until November 27, 2026.', text)

    def test_pipeline_run_fallbacks(self):
        run = run_pii_checker.pipeline_run
        self.assertEqual(run({}), 'the pipeline run')
        self.assertEqual(run({'BITBUCKET_BUILD_NUMBER': '7'}), 'pipeline run #7')
        self.assertEqual(run({'BITBUCKET_BUILD_NUMBER': '7', 'BITBUCKET_WORKSPACE': 'ws',
                              'BITBUCKET_REPO_SLUG': 'r'}),
                         'pipeline run [#7|https://bitbucket.org/ws/r/pipelines/results/7]')

    def test_missing_counts_show_question_marks(self):
        self.assertIn('? direct PII', run_pii_checker.summarize({}, 'm', 'a', 'b'))


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class TestSpeed(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.measure = mock.patch.object(run_pii_checker, 'measure_speed').start()
        self.addCleanup(mock.patch.stopall)

    def wait(self, rates, wait=30, retry=5):
        self.measure.side_effect = rates
        return run_pii_checker.wait_for_speed('http://h:1/v1', 'm', 10, wait, retry,
                                              clock=self.clock, sleep=self.clock.sleep, log=lambda t: None)

    def test_fast_enough_at_once(self):
        ok, message = self.wait([42.0])
        self.assertTrue(ok)
        self.assertIn('42.0 tokens/s', message)
        self.assertEqual(self.clock.now, 0)

    def test_measures_again_until_fast(self):
        ok, _ = self.wait([3.0, 4.0, 40.0])
        self.assertTrue(ok)
        self.assertEqual(self.measure.call_count, 3)
        self.assertEqual(self.clock.now, 600)

    def test_gives_up_after_the_wait(self):
        ok, message = self.wait([3.0] * 20)
        self.assertFalse(ok)
        # attempts at 0, 5, ..., 30 minutes: 7 measurements
        self.assertEqual(self.measure.call_count, 7)
        self.assertEqual(self.clock.now, 1800)
        self.assertIn('at most 3.0 tokens/s', message)
        self.assertIn('PiiWaitMinutes', message)
        self.assertNotIn('Ollama', message)

    def test_no_wait_means_one_measurement(self):
        ok, _ = self.wait([3.0], wait=0)
        self.assertFalse(ok)
        self.assertEqual(self.measure.call_count, 1)


class TestServerCalls(unittest.TestCase):
    """The calls to the LLM server, against the fake server."""

    def server(self, **kwargs):
        server = FakeServer(**kwargs)
        self.addCleanup(server.close)
        return server, run_pii_checker.base_url(server.endpoint)

    def test_list_models(self):
        _, base = self.server(models=['gemma4-26b', 'gemma4-12b'])
        self.assertEqual(run_pii_checker.list_models(base), ['gemma4-26b', 'gemma4-12b'])

    def test_warm_up_is_a_small_chat_completion(self):
        server, base = self.server()
        run_pii_checker.warm_up(base, 'gemma4-26b')
        (body,) = server.chats()
        self.assertEqual(body['model'], 'gemma4-26b')
        self.assertLessEqual(body['max_tokens'], 16)

    def test_unknown_model_is_an_error(self):
        _, base = self.server()
        with self.assertRaises(OSError):  # urllib's HTTPError
            run_pii_checker.warm_up(base, 'gemma4:26b')

    def test_speed_from_llama_cpp_timings(self):
        _, base = self.server(tokens_per_sec=87.5)
        self.assertEqual(run_pii_checker.measure_speed(base, 'gemma4-26b'), 87.5)

    def test_speed_from_usage_and_wall_clock(self):
        server, base = self.server(completion_tokens=64)
        times = iter([10.0, 12.0])
        self.assertEqual(run_pii_checker.measure_speed(base, 'gemma4-26b', clock=lambda: next(times)), 32.0)
        self.assertEqual(server.chats()[0]['max_tokens'], run_pii_checker.BENCH_TOKENS)

    def test_no_tokens_means_zero(self):
        _, base = self.server(completion_tokens=0)
        self.assertEqual(run_pii_checker.measure_speed(base, 'gemma4-26b'), 0.0)


@unittest.skipIf(openpyxl is None, "openpyxl not installed")
class TestMain(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.checker = os.path.join(self.root, 'pii-checker')
        os.makedirs(self.checker)
        with open(os.path.join(self.checker, 'interface.py'), 'w') as f:
            f.write(STUB_INTERFACE)
        self.deposit = os.path.join(self.root, '123456')
        os.makedirs(self.deposit)
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)
        self.fake = FakeServer(tokens_per_sec=95.0)
        self.addCleanup(self.fake.close)
        self.addCleanup(mock.patch.stopall)

    def run_main(self, *extra):
        return run_pii_checker.main(['123456', '--checker-dir', self.checker, '--endpoint', self.fake.endpoint,
                                     '--summary-file', 'summary.txt', *extra])

    def test_sorts_results_and_writes_summary(self):
        self.assertEqual(self.run_main(), 0)
        warm_up, bench = self.fake.chats()  # warm-up, then one speed measurement
        self.assertEqual(warm_up['model'], 'gemma4-26b')
        self.assertEqual(bench['messages'][0]['content'], run_pii_checker.BENCH_PROMPT)
        self.assertTrue(os.path.isfile('pii-checker-full/pii_checker_results.xlsx'))
        self.assertTrue(os.path.isfile('generated/pii_checker_results-nodetails.xlsx'))
        self.assertEqual(os.listdir(self.deposit), [])  # nothing left in the deposit
        with open('summary.txt') as f:
            self.assertIn('12 columns checked, 2 direct PII', f.read())

    def test_model_not_offered_names_the_ones_that_are(self):
        self.assertEqual(self.run_main('--model', 'gemma4:26b'), 1)
        self.assertEqual(self.fake.chats(), [])
        self.assertFalse(os.path.exists('generated'))
        with open('summary.txt') as f:
            text = f.read()
        self.assertIn('does not offer the model gemma4:26b', text)
        self.assertIn('gemma4-26b, qwen4', text)

    def test_missing_workbooks_fail(self):
        with mock.patch.dict(os.environ, {'STUB_FAIL': '1'}):
            self.assertEqual(self.run_main(), 1)
        self.assertFalse(os.path.exists('summary.txt'))

    def test_unreachable_server_fails_before_running(self):
        self.fake.close()
        self.assertEqual(self.run_main(), 1)
        self.assertFalse(os.path.exists('generated'))

    def test_speed_options_are_passed(self):
        wait_for_speed = mock.patch.object(run_pii_checker, 'wait_for_speed', return_value=(True, 'fast')).start()
        self.assertEqual(self.run_main('--min-tokens-per-sec', '20', '--wait-minutes', '10',
                                       '--retry-minutes', '2'), 0)
        wait_for_speed.assert_called_once_with(self.fake.endpoint + '/v1', 'gemma4-26b', 20.0, 10.0, 2.0,
                                               think=False)

    def think_sent(self):
        with open(os.path.join(self.checker, 'think.txt')) as f:
            return f.read()

    def test_thinking_is_off_by_default(self):
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.think_sent(), 'false')
        for body in self.fake.chats():  # warm-up and speed measurement
            self.assertEqual(body['chat_template_kwargs'], {'enable_thinking': False})
        with open('summary.txt') as f:
            self.assertIn('thinking off', f.read())

    def test_thinking_on(self):
        self.assertEqual(self.run_main('--think', 'true'), 0)
        self.assertEqual(self.think_sent(), 'true')
        for body in self.fake.chats():
            self.assertEqual(body['chat_template_kwargs'], {'enable_thinking': True})
        with open('summary.txt') as f:
            self.assertIn('thinking on', f.read())

    def test_too_slow_writes_the_reason_and_skips_pii_checker(self):
        self.fake.tokens_per_sec = 3.0
        self.assertEqual(self.run_main('--wait-minutes', '0'), run_pii_checker.SLOW)
        self.assertFalse(os.path.exists('generated'))
        with open('summary.txt') as f:
            self.assertIn('generated at most 3.0 tokens/s', f.read())

    def test_zero_skips_the_check(self):
        self.assertEqual(self.run_main('--min-tokens-per-sec', '0'), 0)
        self.assertEqual(len(self.fake.chats()), 1)  # the warm-up only

    def test_missing_directory(self):
        self.assertEqual(run_pii_checker.main(['nope', '--checker-dir', self.checker]), 2)

if __name__ == '__main__':
    unittest.main()
