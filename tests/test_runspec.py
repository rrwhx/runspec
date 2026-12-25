"""Stack-limit regressions; actual limit changes run only in child processes."""

import contextlib
import io
import json
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from runspec import Runner


MIB = 1 << 20


class StackLimitTest(unittest.TestCase):
    def apply_limit(self, requested, limits, *, failure=None, dry_run=False):
        # Exercise the helper without creating SPEC data or result directories.
        runner = Runner.__new__(Runner)
        runner.slimit = requested
        runner.dry_run = dry_run
        errors = io.StringIO()
        with patch('runspec.resource.getrlimit', return_value=limits) as get_limit, \
                patch('runspec.resource.setrlimit', side_effect=failure) as set_limit, \
                contextlib.redirect_stderr(errors):
            runner._apply_slimit()
        return get_limit, set_limit, errors.getvalue()

    def test_disabled_and_dry_runs_do_not_touch_limits(self):
        for requested, dry_run in [(-1, False), (2048, True), (0, True)]:
            with self.subTest(requested=requested, dry_run=dry_run):
                get_limit, set_limit, warning = self.apply_limit(
                    requested, (8 * MIB, 64 * MIB), dry_run=dry_run,
                )
                get_limit.assert_not_called()
                set_limit.assert_not_called()
                self.assertEqual(warning, '')

    def test_finite_hard_limit_is_preserved_when_request_is_capped(self):
        _, set_limit, warning = self.apply_limit(2048, (8 * MIB, 64 * MIB))
        set_limit.assert_called_once_with(resource.RLIMIT_STACK, (64 * MIB, 64 * MIB))
        self.assertIn('using 64 MiB', warning)

    def test_lowering_soft_limit_does_not_lower_hard_limit(self):
        _, set_limit, warning = self.apply_limit(16, (32 * MIB, 64 * MIB))
        set_limit.assert_called_once_with(resource.RLIMIT_STACK, (16 * MIB, 64 * MIB))
        self.assertEqual(warning, '')

    def test_unlimited_hard_limit_supports_positive_and_negative_sentinels(self):
        for infinity in (-1, 2**63 - 1):
            with self.subTest(infinity=infinity), patch('runspec.resource.RLIM_INFINITY', infinity):
                _, set_limit, warning = self.apply_limit(2048, (8 * MIB, infinity))
                set_limit.assert_called_once_with(resource.RLIMIT_STACK, (2048 * MIB, infinity))
                self.assertEqual(warning, '')
                _, set_limit, warning = self.apply_limit(0, (8 * MIB, infinity))
                set_limit.assert_called_once_with(resource.RLIMIT_STACK, (infinity, infinity))
                self.assertEqual(warning, '')

    def test_zero_uses_existing_finite_hard_limit(self):
        _, set_limit, warning = self.apply_limit(0, (8 * MIB, 64 * MIB))
        set_limit.assert_called_once_with(resource.RLIMIT_STACK, (64 * MIB, 64 * MIB))
        self.assertIn('Requested stack limit unlimited', warning)

    def test_no_op_does_not_call_setrlimit(self):
        _, set_limit, warning = self.apply_limit(8, (8 * MIB, 64 * MIB))
        set_limit.assert_not_called()
        self.assertEqual(warning, '')

    def test_refused_change_keeps_existing_limits_with_warning(self):
        for failure in (ValueError('current limit exceeds maximum limit'),
                        OSError('Operation not permitted')):
            with self.subTest(failure=failure):
                _, set_limit, warning = self.apply_limit(
                    2048, (8 * MIB, 64 * MIB), failure=failure,
                )
                set_limit.assert_called_once_with(resource.RLIMIT_STACK, (64 * MIB, 64 * MIB))
                self.assertIn('Cannot set stack limit to 64 MiB', warning)
                self.assertIn('keeping 8 MiB', warning)
                self.assertEqual(len(warning.splitlines()), 1)

    def test_native_limits_in_isolated_process(self):
        # This covers the actual macOS refusal, or a successful change on Linux,
        # without changing the test process's limits or assuming a fixed OS cap.
        code = '''
import json
import resource
from runspec import Runner
runner = Runner.__new__(Runner)
runner.slimit = 2048
runner.dry_run = False
before = resource.getrlimit(resource.RLIMIT_STACK)
runner._apply_slimit()
after = resource.getrlimit(resource.RLIMIT_STACK)
infinity = resource.RLIM_INFINITY
target = 2048 << 20
if before[1] != infinity:
    target = min(target, before[1])
assert after[1] == before[1], (before, after)
assert after[0] in (before[0], target), (before, after)
print(json.dumps({'before': before, 'after': after}))
'''
        process = subprocess.run([sys.executable, '-c', code], cwd=ROOT,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(process.returncode, 0, process.stderr)
        limits = json.loads(process.stdout)
        self.assertEqual(limits['before'][1], limits['after'][1])
        self.assertNotIn('Traceback', process.stderr)

    def test_cli_runs_with_default_stack_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            benchmark = root / 'benchspec/CINT2000/164.gzip'
            work = benchmark / 'run/00000001'
            work.mkdir(parents=True)
            (work / 'speccmds.cmd').write_text('true\n')
            data = benchmark / 'data/test'
            data.mkdir(parents=True)
            (data / 'reftime').write_text('test\n1\n')
            result_dir = root / 'results'
            process = subprocess.run(
                [sys.executable, str(ROOT / 'runspec.py'), '--dir', str(root),
                 '--result_dir', str(result_dir), '-b', '164.gzip', '--stamp', 'stack-test'],
                cwd=ROOT, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(process.returncode, 0, process.stderr)
            report = json.loads(next(result_dir.glob('*.json')).read_text())
            self.assertEqual(report['exit_code'], 0)
            self.assertEqual(report['benchmarks'][0]['name'], '164.gzip')
            self.assertNotIn('Traceback', process.stderr)


if __name__ == '__main__':
    unittest.main()
