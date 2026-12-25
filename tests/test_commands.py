"""Exercise command builders through the CLI with a small SPEC-shaped tree."""

import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNSPEC = ROOT / "runspec.py"


class CommandTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="spec commands ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        bench = self.root / "benchspec/CPU/500.perlbench_r"
        self.work = bench / "run/run_base_test_local.0000"
        self.work.mkdir(parents=True)
        self.results = self.root / "results"
        self.spec = self.work / "speccmds.cmd"
        data = bench / "data/test"
        data.mkdir(parents=True)
        (data / "reftime").write_text("test 1\n")
        self.script = self.root / "custom builder.py"

    def run_cli(self, *options, success=True):
        result = subprocess.run(
            [sys.executable, "-B", str(RUNSPEC), "--dir", str(self.root),
             "--result_dir", str(self.results), "--stamp", "fixed",
             "--slimit", "-1", "-b", "500", *options],
            cwd=self.root, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def report(self):
        return json.loads(next(self.results.glob("*.json")).read_text())

    def test_arguments_and_missing_streams(self):
        args = ["two words", 'a"b', "can't", "", ">quoted", "$HOME", "-o", "a b"]
        self.spec.write_text(
            "-C .\n# comment\n" + shlex.join(["example", *args]) +
            "\n-o 'output file' example 1>'output file'\n"
        )
        (self.work / "record.py").write_text(
            "import json,sys\n"
            "with open(sys.argv[1], 'w') as f: json.dump(sys.argv[2:], f)\n"
        )
        self.run_cli("--cmd-eval", f"""
            [
                {sys.executable!r}, "record.py", str(index),
                opt("--input", stdin), opt("--output", stdout), opt("--err", stderr),
                opt("--options", shlex.join(args)), *argv,
            ]
        """)
        first = json.loads((self.work / "1").read_text())
        self.assertEqual(shlex.split(first[0].split("=", 1)[1]), args)
        self.assertEqual(first[1:], ["example", *args])
        self.assertEqual(json.loads((self.work / "2").read_text()),
                         ["--output=output file", "example"])
        self.assertFalse((self.work / "output file").exists())
        self.assertEqual(shlex.split(self.report()["benchmarks"][0]["cmds"][0])[3:], first)

    def test_inherit_and_legacy_prefix(self):
        self.spec.write_text(
            """-i "input file" -o "output file" -e "error file" sh -c 'cat; echo err >&2' """
            """< "input file" > "output file" 2>> "error file"\n"""
        )
        (self.work / "input file").write_text("hello\n")
        for options in [("-c", "env"), ("--cmd-prefix", "env"),
                        ("--cmd-eval", "inherit(argv)"),
                        ("--cmd-eval", "shlex.join(argv) + ' ' + redirect")]:
            with self.subTest(options=options):
                self.run_cli(*options)
                for path, expected in [("output file", "hello\n"), ("error file", "err\n")]:
                    target = self.work / path
                    self.assertEqual(target.read_text(), expected)
                    target.unlink()

    def test_trailing_redirects_preserve_append_and_quoted_arguments(self):
        self.spec.write_text(
            """sh -c 'cat; echo err >&2' <in >> "out file" 2>>err\n"""
            """echo '>literal' >>"out file"\n"""
        )
        (self.work / "in").write_text("hello\n")
        (self.work / "out file").write_text("first\n")
        (self.work / "err").write_text("old\n")
        self.run_cli("--cmd-eval", "inherit(argv)")
        self.assertEqual((self.work / "out file").read_text(), "first\nhello\n>literal\n")
        self.assertEqual((self.work / "err").read_text(), "old\nerr\n")

    def test_prefix_log_and_inline_command(self):
        self.spec.write_text('-o out sh -c \'echo "$RUN_LOG"\'\n')
        self.run_cli("-c", 'env RUN_LOG="%s"')
        log = self.report()["benchmarks"][0]["logs"][0]
        self.assertEqual((self.work / "out").read_text().strip(), log)
        self.run_cli("--cmd-eval", 'Command(["echo", "custom"], stdout=Path("new out"))')
        self.assertEqual((self.work / "new out").read_text(), "custom\n")
        self.assertEqual((self.work / "out").read_text().strip(), log)

    def test_shell_and_host_stderr(self):
        self.spec.write_text("-o output -e guest.err program\n")
        result = self.run_cli("--redirect_stderr", "--cmd-eval",
                              'f"echo {stderr} | tr a-z A-Z; echo host >&2"')
        bench = self.report()["benchmarks"][0]
        self.assertIn("GUEST.ERR", result.stdout)
        self.assertEqual(Path(bench["logs"][0] + ".stderr").read_text(), "host\n")
        self.assertFalse((self.work / "guest.err").exists())
        self.assertFalse((self.work / "output").exists())

    def test_script_loaded_once_and_parallel_repeats(self):
        self.spec.write_text("-o first ./a\n-o second ./b\n")
        self.script.write_text("""
from pathlib import Path
from runspec import Command, CommandContext

calls = 0

def build(ctx):
    global calls
    calls += 1
    assert isinstance(ctx, CommandContext)
    assert Path(ctx.cwd).is_dir()
    assert (ctx.spec, ctx.tune, ctx.size, ctx.ext) == ("2017", "base", "test", "local")
    return Command(["echo", ctx.benchmark, str(ctx.iteration), str(ctx.index),
                    str(calls), ctx.opt("--out", ctx.stdout), ctx.opt("--in", ctx.stdin)],
                   stdout=Path(ctx.log))
""")
        self.run_cli("--cmd-script", str(self.script), "-t", "2", "--repeat", "2")
        runs = self.report()["iterations"]
        self.assertEqual(len(runs), 2)
        for iteration, run in enumerate(runs, 1):
            bench = run["benchmarks"][0]
            for index, name in enumerate(["first", "second"], 1):
                log = Path(bench["logs"][index - 1])
                self.assertEqual(log.parent.name, f"run_{iteration:03d}")
                self.assertEqual(log.read_text().strip(),
                                 f"500.perlbench_r {iteration} {index} {(iteration-1)*2+index} --out={name}")
                self.assertFalse((self.work / name).exists())

    def test_dry_run_builds_without_copy_or_execution(self):
        self.spec.write_text("-o file ./prog_base.old 'quoted arg'\n")
        exe = self.root / "prog_base.new"
        exe.write_text("unused")
        self.script.write_text("""
def build(ctx):
    assert ctx.args == ["quoted arg"]
    return ctx.inherit(["wrapper", ctx.exe, *ctx.argv])
""")
        result = self.run_cli("-n", "--exe", str(self.root), "--cmd-script", str(self.script))
        self.assertIn("wrapper ./prog_base.new ./prog_base.new 'quoted arg' 1>file", result.stdout)
        self.assertEqual(list(self.work.iterdir()), [self.spec])

    def test_invalid_exe_directory_fails_before_loading_script_or_creating_results(self):
        self.script.write_text("raise RuntimeError('script should not be loaded')\n")
        for path, message in [(self.root / "missing", "directory not found"),
                              (self.script, "must point to a directory")]:
            with self.subTest(path=path):
                result = self.run_cli("--exe", str(path), "--cmd-script", str(self.script),
                                      success=False)
                self.assertEqual(result.stderr.strip(), f"--exe {message}: {path}")
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.results.exists())

    def test_missing_replacement_shows_actual_pattern_and_command_location(self):
        self.spec.write_text("-C .\n./perlbench_base.x64.gcc15 input\n")
        builds = self.root / "base.gcc14"
        builds.mkdir()
        error = f"No file matching 'perlbench_base*' in --exe {builds} (speccmds.cmd:2)"
        result = self.run_cli("--exe", str(builds), success=False)
        self.assertIn(f"[!] 500.perlbench_r: {error}", result.stderr)
        self.assertNotIn(str(self.work), result.stderr)
        self.assertNotIn("nan", result.stdout)
        bench = self.report()["benchmarks"][0]
        self.assertEqual(bench["error"], error)
        self.assertIsNone(bench["runtime"])

        (builds / "perlbench_peak.gcc14").touch()
        (builds / "perlbench_base.dir").mkdir()
        (builds / "perlbench_base.bad").symlink_to("missing")
        result = self.run_cli("--exe", str(builds), "-v", "-t", "2", success=False)
        self.assertIn(f"{self.spec}:2: ./perlbench_base.x64.gcc15 input", result.stderr)
        self.assertEqual(self.report()["benchmarks"][0]["error"], error)

    def test_replacement_does_not_require_original_compiler_suffix(self):
        self.spec.write_text("./perlbench_base.x64.gcc15\n")
        builds = self.root / "base.gcc14"
        builds.mkdir()
        replacement = builds / "perlbench_base.x86_64.gcc14"
        replacement.write_text("#!/bin/sh\necho replacement-ran\n")
        replacement.chmod(0o755)
        for flags in [["--no_copy_exe"], []]:
            with self.subTest(flags=flags):
                result = self.run_cli("--exe", str(builds), *flags)
                self.assertIn("replacement-ran", result.stdout)
                self.assertEqual((self.work / replacement.name).exists(), not flags)

    def test_parallel_failure_is_recorded_alongside_completed_commands(self):
        self.spec.write_text("touch first\nsh -c 'exit 7'\ntouch last\n")
        self.run_cli("-t", "2", success=False)
        self.assertTrue((self.work / "first").exists())
        self.assertTrue((self.work / "last").exists())
        report = self.report()
        self.assertEqual(report["benchmarks"][0]["exit_code"], 7)
        self.assertIsNone(report["geomean"])

    def test_benchmark_globs_and_log_prefix(self):
        self.spec.write_text("true\n")
        result = self.run_cli("-b", "500,*perl*,500.perlbench", "-c", 'env LOG="%s"')
        self.assertNotIn("Namespace(", result.stderr)
        benches = self.report()["benchmarks"]
        self.assertEqual([b["name"] for b in benches], ["500.perlbench_r"])
        self.assertEqual(Path(benches[0]["logs"][0]).name, "int_500.perlbench_r_1")

        self.run_cli("-b", "5??.perlbench_[rx]", "--no-intfp")
        log = self.report()["benchmarks"][0]["logs"][0]
        self.assertEqual(Path(log).name, "500.perlbench_r_1")
        self.run_cli("-b", "perl", success=False)

    def test_builder_errors(self):
        self.spec.write_text("# heading\nexample\n")
        self.script.write_text("value = 1\n")
        for options, message in [
            (["--cmd-script", str(self.script)], "build(ctx)"),
            (["--cmd-eval", "["], "--cmd-eval"),
            (["--cmd-eval", "None"], "speccmds.cmd:2"),
            (["--cmd-eval", "1 / 0"], "division by zero"),
            (["--cmd-eval", "argv", "-c", "env"], "not allowed"),
        ]:
            with self.subTest(options=options):
                result = self.run_cli(*options, success=False)
                self.assertIn(message, result.stderr)

    def test_timeout_for_direct_and_shell_commands(self):
        self.spec.write_text("sleep 5\n")
        for expression in ("argv", "shlex.join(argv)"):
            with self.subTest(expression=expression):
                self.run_cli("--cmd-eval", expression, "--timeout", "0.1", success=False)
                self.assertEqual(self.report()["benchmarks"][0]["exit_code"], 124)

    def test_direct_launch_failure_does_not_hide_remaining_commands(self):
        self.spec.write_text("./does-not-exist\ntouch next\n")
        self.run_cli("--cmd-eval", "argv", "--loose")
        bench = self.report()["benchmarks"][0]
        self.assertEqual(bench["exit_code"], 127)
        self.assertEqual(bench["cmds"], ["./does-not-exist", "touch next"])
        self.assertTrue((self.work / "next").exists())

    def test_library_callable_builder_and_exclusion(self):
        from runspec import Runner

        self.spec.write_text("-o output sh -c 'echo \"$LOG_PATH\"'\n")
        def build(ctx):
            return ctx.inherit(["env", f"LOG_PATH={ctx.log}", *ctx.argv])

        options = dict(dir=self.root, result_dir=self.results, slimit=-1, cmd_builder=build)
        for other in (dict(cmd_eval="argv"), dict(cmd_script="script.py"), dict(cmd_prefix="env")):
            with self.assertRaisesRegex(ValueError, "mutually exclusive"):
                Runner(**options, **other)
        with self.assertRaisesRegex(TypeError, "callable"):
            Runner(dir=self.root, cmd_builder="not a function")
        result = Runner(**options).run_single("500.perlbench_r")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual((self.work / "output").read_text().strip(), result["logs"][0])


if __name__ == "__main__":
    unittest.main()
