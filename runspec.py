#!/usr/bin/env python3
# Source: https://github.com/rrwhx/runspec
"""Run SPEC CPU with a shell prefix or a Python command builder.

Two ways to use this module:

* CLI: emits a compatible ``<title>_<spec>_<size>_<stamp>.csv``, a wide
  ``.detail.csv``, and a sibling ``.json`` with the structured run result.
  ``--repeat N`` repeats the suite and summarizes median benchmark runtimes.
* As a library::

      from runspec import Runner
      result = Runner(dir="/path/to/spec",
                      exe="/path/to/exes",
                      benchmark="505",
                      size="test",
                      cmd_prefix="qemu-riscv64 -plugin foo -D %s -- ").run()
      for b in result["benchmarks"]:
          print(b["name"], b["logs"])

  ``result`` matches the JSON file: ``spec_version``, ``size``, ``tune``,
  ``log_dir``, ``csv_path``, ``json_path``, ``benchmarks`` (each with
  ``reftime``, ``runtime``, ``ratio``, ``exit_code``, ``logs``, ``cmds``,
  ``work_dir``), ``geomean``, ``exit_code``.
  ``repeat``, ``detail_csv_path`` and ``iterations`` describe repeated runs.
  Non-finite floats in returned records are saved as JSON ``null``.
"""
import argparse
import csv
import glob
import json
import math
import os
import re
import resource
import runpy
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import List, Optional, Union


_SPEC_LAYOUTS = {
    "2000": {
        "marker": "benchspec/CINT2000",
        "base_subdir": "benchspec",
        "ignore_prefix": ["-u"],
        "CINT": ["164.gzip", "175.vpr", "176.gcc", "181.mcf", "186.crafty",
                 "197.parser", "252.eon", "253.perlbmk", "254.gap", "255.vortex",
                 "256.bzip2", "300.twolf"],
        "CFP":  ["168.wupwise", "171.swim", "172.mgrid", "173.applu", "177.mesa",
                 "178.galgel", "179.art", "183.equake", "187.facerec", "188.ammp",
                 "189.lucas", "191.fma3d", "200.sixtrack", "301.apsi"],
        "INT_NO_FORTRAN": [],
        "FP_NO_FORTRAN": [],
    },
    "2006": {
        "marker": "benchspec/CPU2006",
        "base_subdir": "benchspec/CPU2006",
        "ignore_prefix": ["-C", "-u", "-E", "-b", "-S"],
        "CINT": ["400.perlbench", "401.bzip2", "403.gcc", "429.mcf", "445.gobmk",
                 "456.hmmer", "458.sjeng", "462.libquantum", "464.h264ref",
                 "471.omnetpp", "473.astar", "483.xalancbmk"],
        "CFP":  ["410.bwaves", "416.gamess", "433.milc", "434.zeusmp", "435.gromacs",
                 "436.cactusADM", "437.leslie3d", "444.namd", "447.dealII",
                 "450.soplex", "453.povray", "454.calculix", "459.GemsFDTD",
                 "465.tonto", "470.lbm", "481.wrf", "482.sphinx3"],
        "INT_NO_FORTRAN": ["400.perlbench", "401.bzip2", "403.gcc", "429.mcf",
                           "445.gobmk", "456.hmmer", "458.sjeng", "462.libquantum",
                           "464.h264ref", "471.omnetpp", "473.astar", "483.xalancbmk"],
        "FP_NO_FORTRAN": ["433.milc", "444.namd", "447.dealII", "450.soplex",
                          "453.povray", "470.lbm", "482.sphinx3"],
    },
    "2017": {
        "marker": "benchspec/CPU/500.perlbench_r",
        "base_subdir": "benchspec/CPU",
        "ignore_prefix": ["-E", "-r", "-N", "-C", "-u", "-b", "-S"],
        "CINT": ["500.perlbench_r", "502.gcc_r", "505.mcf_r", "520.omnetpp_r",
                 "523.xalancbmk_r", "525.x264_r", "531.deepsjeng_r", "541.leela_r",
                 "548.exchange2_r", "557.xz_r"],
        "CFP":  ["503.bwaves_r", "507.cactuBSSN_r", "508.namd_r", "510.parest_r",
                 "511.povray_r", "519.lbm_r", "521.wrf_r", "526.blender_r",
                 "527.cam4_r", "538.imagick_r", "544.nab_r", "549.fotonik3d_r",
                 "554.roms_r"],
        "INT_NO_FORTRAN": ["500.perlbench_r", "502.gcc_r", "505.mcf_r",
                           "520.omnetpp_r", "523.xalancbmk_r", "525.x264_r",
                           "531.deepsjeng_r", "541.leela_r", "557.xz_r"],
        "FP_NO_FORTRAN":  ["508.namd_r", "510.parest_r", "511.povray_r",
                           "519.lbm_r", "526.blender_r", "538.imagick_r",
                           "544.nab_r"],
    },
    "2026": {
        "marker": "benchspec/CPU/706.stockfish_r",
        "base_subdir": "benchspec/CPU",
        "ignore_prefix": ["-E", "-r", "-N", "-C", "-u", "-b", "-S"],
        "CINT": ["706.stockfish_r", "707.ntest_r", "708.sqlite_r",
                 "710.omnetpp_r", "714.cpython_r", "721.gcc_r", "723.llvm_r",
                 "727.cppcheck_r", "729.abc_r", "734.vpr_r", "735.gem5_r",
                 "750.sealcrypto_r", "753.ns3_r", "777.zstd_r"],
        "CFP":  ["709.cactus_r", "722.palm_r", "731.astcenc_r", "736.ocio_r",
                 "737.gmsh_r", "748.flightdm_r", "749.fotonik3d_r", "765.roms_r",
                 "766.femflow_r", "767.nest_r", "772.marian_r", "782.lbm_r"],
        "INT_NO_FORTRAN": ["706.stockfish_r", "707.ntest_r", "708.sqlite_r",
                           "710.omnetpp_r", "714.cpython_r", "721.gcc_r",
                           "723.llvm_r", "727.cppcheck_r", "729.abc_r",
                           "734.vpr_r", "735.gem5_r", "750.sealcrypto_r",
                           "753.ns3_r", "777.zstd_r"],
        "FP_NO_FORTRAN":  ["709.cactus_r", "731.astcenc_r", "736.ocio_r",
                           "737.gmsh_r", "748.flightdm_r", "766.femflow_r",
                           "767.nest_r", "772.marian_r", "782.lbm_r"],
    },
}


def _detect_spec_version(spec_dir):
    for v, info in _SPEC_LAYOUTS.items():
        if os.path.exists(os.path.join(spec_dir, info["marker"])):
            return v
    return None


def _detect_ext(spec_dir):
    exes = glob.glob(os.path.join(spec_dir, "benchspec/*/*/run/run_*.0000"))
    names = {os.path.basename(p) for p in exes}
    return {n[:-len(".0000")].split("_", maxsplit=3)[-1] for n in names}


def _matches(query, candidate):
    """Match a full name or glob, a numeric ID, or a prefix such as 525.x264."""
    return candidate.startswith((query + ".", query + "_")) or fnmatchcase(candidate, query)


@dataclass
class Command:
    """A direct argument list or a shell command, with optional host I/O."""
    argv: Union[List[str], str]
    stdin: Optional[str] = None
    stdout: Optional[str] = None
    stderr: Optional[str] = None
    append_stdout: bool = False
    append_stderr: bool = False

    def __post_init__(self):
        if isinstance(self.argv, list):
            # Snapshot each invocation, even if a builder reuses a list.
            self.argv = [os.fsdecode(a) for a in self.argv if a is not None]
            if not self.argv or not self.argv[0]:
                raise ValueError("missing executable in command list")
        elif not isinstance(self.argv, str) or not self.argv.strip():
            raise ValueError("expected a non-empty argument list, shell string or Command")
        for field in ("stdin", "stdout", "stderr"):
            path = getattr(self, field)
            if path is not None:
                setattr(self, field, os.fsdecode(path))
        words = self.argv if isinstance(self.argv, list) else [self.argv]
        if any("\0" in s for s in (*words, self.stdin, self.stdout, self.stderr) if s):
            raise ValueError("commands and paths cannot contain NUL bytes")

    def __str__(self):
        cmd = self.argv if isinstance(self.argv, str) else shlex.join(self.argv)
        return " ".join(filter(None, (cmd, _redirect(self))))


def _redirect(command):
    streams = (("<", command.stdin),
               ("1>>" if command.append_stdout else "1>", command.stdout),
               ("2>>" if command.append_stderr else "2>", command.stderr))
    return " ".join(op + shlex.quote(path) for op, path in streams if path is not None)


@dataclass
class CommandContext:
    """SPEC command after executable replacement, before applying a wrapper."""
    exe: str
    args: List[str]
    stdin: Optional[str]
    stdout: Optional[str]
    stderr: Optional[str]
    log: str
    cwd: str
    benchmark: str
    index: int
    spec: str
    size: str
    tune: str
    ext: str
    iteration: int
    append_stdout: bool = False
    append_stderr: bool = False

    @property
    def argv(self):
        return [self.exe, *self.args]

    @property
    def redirect(self):
        return _redirect(self)

    @staticmethod
    def opt(name, value):
        """Emit one --name=value argument, or omit it if absent."""
        return None if value is None or value == "" else f"{name}={value}"

    def inherit(self, argv):
        return Command(argv, self.stdin, self.stdout, self.stderr,
                       self.append_stdout, self.append_stderr)


def _load_builder(cmd_eval, cmd_script):
    """Compile trusted Python once per Runner, including for dry runs."""
    if cmd_eval is not None:
        try:
            code = compile(cmd_eval.strip(), "<cmd-eval>", "eval")
        except SyntaxError as exc:
            raise ValueError(f"--cmd-eval: {exc}") from exc

        def evaluate(ctx):
            # A single namespace also makes the fields visible in comprehensions.
            scope = dict(vars(ctx), ctx=ctx, argv=ctx.argv, redirect=ctx.redirect,
                         opt=ctx.opt, inherit=ctx.inherit, Command=Command,
                         os=os, shlex=shlex, Path=Path)
            return eval(code, scope)

        return evaluate
    if cmd_script is not None:
        try:
            build = runpy.run_path(os.fspath(cmd_script)).get("build")
        except Exception as exc:
            raise ValueError(f"--cmd-script {cmd_script}: {exc}") from exc
        if not callable(build):
            raise ValueError(f"--cmd-script {cmd_script}: expected a build(ctx) function")
        return build
    return None


def _parse_spec_line(line, *, parse_redirects=True):
    """Keep the original shell text alongside decoded arguments for builders."""
    lexer = shlex.shlex(line, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    # Offsets distinguish quoted arguments like ">file" from redirections.
    while True:
        start = lexer.instream.tell()
        word = lexer.get_token()
        if word is None:
            break
        raw = line[start:lexer.instream.tell()].strip()
        words.append((word, start, raw))

    directives = {"-i": "stdin", "-o": "stdout", "-e": "stderr"}
    streams = dict.fromkeys(directives.values())
    first = 0
    while first < len(words) and words[first][0] in directives:
        if first + 1 >= len(words):
            raise ValueError(f"missing path after {words[first][0]}")
        streams[directives[words[first][0]]] = words[first + 1][0]
        first += 2

    # Some SPEC versions repeat the leading directives as trailing shell
    # redirects. Prefer the directives and use trailing paths as a fallback.
    words = words[first:]
    if not words:
        raise ValueError("missing executable")
    last = len(line)
    while parse_redirects and len(words) > 1:
        separate = len(words) > 2 and re.fullmatch(r"<|[12]?>>?", words[-2][2])
        token, start, raw = words[-2 if separate else -1]
        match = re.match(r"<|[12]?>>?", raw)
        if not match:
            break
        op = match.group()
        path = words.pop()[0] if separate else token[len(op):]
        if not path or path.startswith("&"):
            raise ValueError(f"unsupported redirection: {op}{path}")
        key = "stdin" if op == "<" else "stderr" if op.startswith("2") else "stdout"
        if streams[key] is None:
            streams[key] = path
            if op.endswith(">>"):
                streams["append_" + key] = True
        words.pop()
        last = start

    argv = [word for word, _, _ in words]
    raw = line[words[0][1]:last].strip()
    return argv, raw, streams


def _run_command(command, cwd, timeout=None):
    """Run in the benchmark directory without changing the parent process."""
    limit = timeout if timeout and timeout > 0 else None
    with ExitStack() as files:
        def stream(path, mode):
            if path is None:
                return None
            return files.enter_context(open(os.path.join(cwd, path), mode))

        stdin = stream(command.stdin, "rb")
        stdout = stream(command.stdout, "ab" if command.append_stdout else "wb")
        if stdout and command.stderr == command.stdout:
            stderr = subprocess.STDOUT
        else:
            stderr = stream(command.stderr, "ab" if command.append_stderr else "wb")
        try:
            proc = subprocess.Popen(command.argv, shell=isinstance(command.argv, str),
                                    cwd=cwd, stdin=stdin, stdout=stdout, stderr=stderr,
                                    start_new_session=limit is not None)
        except (FileNotFoundError, PermissionError) as exc:
            # Match shell exit codes so --loose can continue with the next command.
            print(f"[!] {exc}", file=sys.stderr)
            return 127 if isinstance(exc, FileNotFoundError) else 126
        try:
            return proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            # The new session lets us kill the entire process group.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            print(f"[timeout] killed process group after {timeout}s: {command}", file=sys.stderr)
            return 124


def _json_safe(obj):
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


class Runner:
    """Reusable SPEC CPU runner.

    Constructor params mirror the CLI flags. Library callers can also pass
    a function as ``cmd_builder``. ``run()`` returns
    a dict with the timing CSV path, JSON path, and per-benchmark records;
    the same content is written to ``<log_dir>.json`` next to ``<log_dir>.csv``.
    It returns an exit_code instead of exiting the calling process.

    Construction validates the SPEC tree and prepares output directories.
    Running prints results, writes reports, and attempts to apply slimit to
    the calling process's soft stack limit, preserving its hard limit. If
    the OS refuses the change, the current limit is retained with a warning.
    Use slimit=-1 to leave limits unchanged; dry runs never change them. Benchmark
    commands run in their benchmark directories without changing the caller's cwd.

    cmd_builder, cmd_eval and cmd_script build commands from a CommandContext,
    including in dry runs. Return a list for direct execution, a string for
    the shell, or a Command for explicit host I/O. For example:
    ``cmd_builder=lambda ctx: ctx.inherit(["env", "RUN_LOG=" + ctx.log, *ctx.argv])``.
    Each benchmark's resolved log paths come back in
    ``result["benchmarks"][i]["logs"]`` so callers no longer need to glob.
    """

    def __init__(self, *,
                 dir=".",
                 exe="",
                 benchmark="all",
                 size="test",
                 tune="base",
                 ext="",
                 suffix="",
                 threads=1,
                 redirect_stderr=False,
                 loose=False,
                 dry_run=False,
                 verbose=False,
                 intfp=True,
                 cmd_prefix="",
                 cmd_builder=None,
                 cmd_eval=None,
                 cmd_script=None,
                 title="test_title",
                 stamp="time",
                 result_dir=None,
                 copy_exe=True,
                 slimit=2048,
                 timeout=None,
                 repeat=1):
        if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1:
            raise ValueError("repeat must be a positive integer")
        if sum((bool(cmd_prefix), cmd_builder is not None,
                cmd_eval is not None, cmd_script is not None)) > 1:
            raise ValueError("cmd_prefix, cmd_builder, cmd_eval and cmd_script are mutually exclusive")
        if cmd_builder is not None and not callable(cmd_builder):
            raise TypeError("cmd_builder must be callable")
        self._builder = cmd_builder if cmd_builder is not None else _load_builder(cmd_eval, cmd_script)
        self._iteration = 1
        self.repeat = repeat
        self.spec_dir = os.path.abspath(dir)
        self.exe_dir = os.path.abspath(exe) if exe else ""
        self.benchmark_arg = benchmark
        self.size = size                       # user-facing, used for log_dir
        self.tune = tune
        self.suffix = suffix
        self.threads = threads if threads else max(1, ((os.cpu_count() or 1) - 4) // 2)
        self.redirect_stderr = redirect_stderr
        self.loose = loose
        self.dry_run = dry_run
        self.verbose = verbose
        self.intfp = intfp
        self.cmd_prefix = cmd_prefix
        self.title = title
        self.copy_exe = copy_exe
        self.slimit = slimit
        self.timeout = timeout

        if self.dry_run:
            self.threads = 1

        if not os.path.exists(self.spec_dir):
            raise FileNotFoundError(f"cannot open `{self.spec_dir}' (No such file or directory)")

        self.spec = _detect_spec_version(self.spec_dir)
        if self.spec is None:
            raise ValueError(f"{self.spec_dir} is not a spec cpu dir")

        layout = _SPEC_LAYOUTS[self.spec]
        self.base_dir = os.path.join(self.spec_dir, layout["base_subdir"])
        if not os.path.exists(self.base_dir):
            raise FileNotFoundError(f"{self.base_dir} not existed")

        self.speccmd_ignore_prefix = layout["ignore_prefix"]
        self.CINT = list(layout["CINT"])
        self.CFP = list(layout["CFP"])
        self.INT_NO_FORTRAN = list(layout["INT_NO_FORTRAN"])
        self.FP_NO_FORTRAN = list(layout["FP_NO_FORTRAN"])

        # The 2000 layout has no run_*.0000 files, so ext is meaningless there.
        self.ext = ext
        if not self.ext and self.spec != "2000":
            exts = _detect_ext(self.spec_dir)
            if len(exts) != 1:
                raise RuntimeError(f"--ext was not specified, and auto probe failed (found: {sorted(exts)})")
            self.ext = next(iter(exts))

        # Internal "effective" size: 2017 lays out refrate dirs even when the
        # user says -i ref. log_dir keeps the user's spelling.
        self._effective_size = ("refrate" if self.spec in ("2017", "2026") and self.size == "ref" else self.size)

        if self.spec == "2000":
            _size_map_2000 = {"test": "run/00000001",
                              "train": "run/00000002",
                              "ref": "run/00000003"}
            if self._effective_size not in _size_map_2000:
                raise ValueError(f"size '{self.size}' is not valid for SPEC 2000 (choose from: test, train, ref)")
            self.sub_dir = _size_map_2000[self._effective_size]
        elif self.spec == "2006":
            self.sub_dir = f"run/run_base_{self._effective_size}_{self.ext}.0000"
        else:  # 2017, 2026
            self.sub_dir = f"run/run_{self.tune}_{self._effective_size}_{self.ext}.0000"

        if result_dir is None:
            result_dir = os.path.expanduser("~") + "/runspec_result"
        self.result_dir = os.path.abspath(os.path.expanduser(result_dir))
        os.makedirs(self.result_dir, exist_ok=True)

        self.stamp = datetime.now().strftime("%Y_%m_%d_%H_%M_%S") if stamp == "time" else stamp
        # Preserves the original log_dir spelling (user-supplied size, not
        # the remapped one) so existing wrappers find the same path.
        self.log_dir = f"{self.result_dir}/{self.title}_{self.spec}_{self.size}_{self.stamp}"
        self.csv_path = self.log_dir + ".csv"
        self.detail_csv_path = self.log_dir + ".detail.csv"
        self.json_path = self.log_dir + ".json"
        self._active_log_dir = self.log_dir

        if not self.dry_run and self._cmd_uses_log_dir():
            os.makedirs(self.log_dir, exist_ok=True)

    # ------------------------------------------------------------------ helpers

    def _cmd_uses_log_dir(self):
        return self._builder is not None or "%s" in self.cmd_prefix or self.redirect_stderr

    def _apply_slimit(self):
        if self.dry_run or self.slimit < 0:
            return

        soft, hard = resource.getrlimit(resource.RLIMIT_STACK)
        infinity = resource.RLIM_INFINITY
        requested = infinity if self.slimit == 0 else self.slimit << 20
        target = requested
        if hard != infinity and (requested == infinity or requested > hard):
            target = hard

        def describe(limit):
            return "unlimited" if limit == infinity else f"{limit / (1 << 20):g} MiB"

        if target != soft:
            try:
                # Never lower the hard limit: a later Runner invocation may
                # need to raise the soft limit again in the same process.
                resource.setrlimit(resource.RLIMIT_STACK, (target, hard))
            except (ValueError, OSError) as exc:
                # Some macOS Python builds reject even setting the old limits
                # back unchanged. A finite hard limit does not imply that the
                # running executable's stack mapping can be resized.
                print(
                    f"[!] Cannot set stack soft limit to {describe(target)} "
                    f"(requested {describe(requested)}): {exc}. "
                    f"Keeping current soft limit {describe(soft)} and hard limit "
                    f"{describe(hard)}; use --slimit -1 to skip stack-limit changes.",
                    file=sys.stderr,
                )
                return

        if target != requested:
            print(
                f"[!] Requested stack limit {describe(requested)} exceeds the hard limit; "
                f"using {describe(target)} without changing the hard limit.",
                file=sys.stderr,
            )

    def _dir_prefix(self, benchmark):
        if self.spec == "2000":
            return "CINT2000" if benchmark in self.CINT else "CFP2000"
        return ""

    def _work_dir(self, benchmark):
        return os.path.join(self.base_dir, self._dir_prefix(benchmark), benchmark, self.sub_dir)

    def _reftime_path(self, benchmark):
        return os.path.join(self.base_dir, self._dir_prefix(benchmark), benchmark, f"data/{self._effective_size}/reftime")

    def _get_reftime(self, benchmark):
        if (self.spec == "2000" and self._effective_size == "test" and benchmark == "172.mgrid"):
            return 1.0
        reftime_path = self._reftime_path(benchmark)
        try:
            with open(reftime_path) as f:
                line_idx = 0 if self.spec in ("2017", "2026") else 1
                lines = f.readlines()
                if line_idx >= len(lines):
                    raise ValueError(f"reftime file too short: {reftime_path} (need line {line_idx + 1}, got {len(lines)} lines)")
                parts = lines[line_idx].strip().split()
            if self.spec in ("2017", "2026") and self._effective_size == "refrate":
                if not parts or parts[0] != "refrate":
                    raise ValueError(f"expected 'refrate' prefix in {reftime_path}, got: {parts}")
            if not parts:
                raise ValueError(f"empty reftime line in {reftime_path}")
            return float(parts[-1])
        except (OSError, ValueError, IndexError) as e:
            raise RuntimeError(f"cannot read reftime for {benchmark}: {e}") from e

    def _intfp_prefix(self, benchmark):
        if not self.intfp:
            return ""
        return self._score_type(benchmark) + "_"

    def _score_type(self, benchmark):
        return "int" if benchmark in self.CINT else "xfp"

    def _resolve_exe(self, exe, cwd):
        basename = os.path.basename(exe)
        match = re.search(r"_(base|peak)", basename)
        if not match:
            raise RuntimeError(f"{basename} has no _base or _peak suffix")
        pattern = glob.escape(os.path.join(self.exe_dir, basename[:match.end()])) + "*"
        matches = glob.glob(pattern)
        if not matches:
            raise FileNotFoundError(f"no exe found for '{basename}' in {self.exe_dir}")
        path = matches[0]
        if not self.copy_exe:
            return path
        if not self.dry_run:
            shutil.copy2(path, cwd)
        return "./" + os.path.basename(path)

    def _make_command(self, ctx, raw):
        if self._builder is None:
            # Preserve where redirections bind in existing shell pipelines.
            prefix = self.cmd_prefix.replace("%s", ctx.log)
            if self.redirect_stderr:
                ctx = replace(ctx, stderr=ctx.log + ".stderr", append_stderr=False)
            return Command(" ".join(filter(None, (prefix, raw, ctx.redirect))))

        result = self._builder(ctx)
        command = result if isinstance(result, Command) else Command(result)
        if self.redirect_stderr:
            command = replace(command, stderr=ctx.log + ".stderr", append_stderr=False)
        return command

    def _build_cmds(self, benchmark, speccmds_filename):
        cwd = os.path.abspath(os.path.dirname(speccmds_filename))
        # Older suites can contain literal shell syntax in the command body.
        parse_redirects = self._builder is not None or self.spec in ("2017", "2026")
        cmds, logs = [], []
        with open(speccmds_filename) as source:
            for lineno, line in enumerate(source, 1):
                line = line.strip()
                if not line or line.startswith("#") or line == "__END__":
                    continue
                if any(line.startswith(p) for p in self.speccmd_ignore_prefix):
                    continue
                index = len(cmds) + 1
                name = f"{self._intfp_prefix(benchmark)}{benchmark}_{index}{self.suffix}"
                logfile = os.path.join(self._active_log_dir, name)
                try:
                    argv, raw, streams = _parse_spec_line(line, parse_redirects=parse_redirects)
                    if self.exe_dir:
                        argv[0] = self._resolve_exe(argv[0], cwd)
                        raw = shlex.join(argv)
                    ctx = CommandContext(
                        exe=argv[0], args=argv[1:], log=logfile, cwd=cwd, benchmark=benchmark,
                        index=index, spec=self.spec, size=self.size, tune=self.tune,
                        ext=self.ext, iteration=self._iteration, **streams,
                    )
                    cmds.append(self._make_command(ctx, raw))
                except Exception as exc:
                    raise RuntimeError(
                        f"{speccmds_filename}:{lineno}: cannot build command #{index}: {exc}"
                    ) from exc
                logs.append(logfile)
        if not cmds:
            raise RuntimeError(f"no commands found in {speccmds_filename}")
        return cmds, logs

    def _select(self):
        """Resolve ``-b`` argument to a deduped, ordered benchmark list."""
        keywords = {
            "int":            self.CINT,
            "fp":             self.CFP,
            "all":            self.CINT + self.CFP,
            "int_no_fortran": self.INT_NO_FORTRAN,
            "fp_no_fortran":  self.FP_NO_FORTRAN,
            "no_fortran":     self.INT_NO_FORTRAN + self.FP_NO_FORTRAN,
        }
        selected = []
        seen = set()

        def add(items):
            for it in items:
                if it not in seen:
                    seen.add(it)
                    selected.append(it)

        for tok in self.benchmark_arg.split(","):
            tok = tok.strip()
            if not tok:
                continue
            if tok in keywords:
                add(keywords[tok])
                continue
            add(b for b in self.CINT + self.CFP if _matches(tok, b))
        return selected

    # ------------------------------------------------------------------ run

    def run_single(self, benchmark):
        """Run one benchmark sequentially; returns a result dict."""
        work_dir = self._work_dir(benchmark)
        if not os.path.exists(work_dir):
            raise FileNotFoundError(f"{work_dir} not existed")
        cmds, logs = self._build_cmds(benchmark, os.path.join(work_dir, "speccmds.cmd"))
        reftime = self._get_reftime(benchmark)

        begin = time.perf_counter()
        exit_code = 0
        for cmd in cmds:
            full_cmd = f"cd {shlex.quote(work_dir)} && {cmd}"
            if self.dry_run or self.verbose:
                print(full_cmd)
            if not self.dry_run:
                rc = _run_command(cmd, work_dir, self.timeout)
                if rc:
                    print(f"error {benchmark}, return value:{rc}")
                    print(f"work_dir {work_dir}")
                    print(f"cmd {cmd}")
                    exit_code = rc
                    if not self.loose:
                        break
        runtime = time.perf_counter() - begin
        ratio = (reftime / runtime) if runtime > 0 and exit_code == 0 and not self.dry_run else float("nan")
        return {
            "name": benchmark,
            "score_type": self._score_type(benchmark),
            "reftime": reftime,
            "runtime": runtime,
            "ratio": ratio,
            "exit_code": exit_code,
            "logs": logs,
            "cmds": [str(cmd) for cmd in cmds],
            "work_dir": work_dir,
        }

    def _failed_result(self, benchmark, error):
        print(f"[!] {benchmark}: {error}", file=sys.stderr)
        return {
            "name": benchmark, "score_type": self._score_type(benchmark),
            "reftime": None, "runtime": None, "ratio": float("nan"),
            "exit_code": 1, "error": str(error),
            "logs": [], "cmds": [], "work_dir": self._work_dir(benchmark),
        }

    def _run_st(self, selected):
        results = []
        for score_type in ("int", "xfp"):
            group = []
            for b in selected:
                if self._score_type(b) != score_type:
                    continue
                try:
                    r = self.run_single(b)
                except (OSError, RuntimeError) as e:
                    r = self._failed_result(b, e)
                results.append(r)
                group.append(r)
                if not self.dry_run:
                    values = [r[key] if r[key] is not None else float("nan")
                              for key in ("reftime", "runtime", "ratio")]
                    print("%20s\t%.1f\t%.3f\t%.3f" % (r["name"], *values))
                if r["exit_code"] and not self.loose:
                    break
            if not self.dry_run:
                score = self._score(group)
                if score is not None:
                    print("%s score : %.3f" % (score_type, score))
            if group and group[-1]["exit_code"] and not self.loose:
                return results
        return results

    def _run_mt(self, selected):
        # Build per-benchmark cmds first, then flatten into a task list.
        bench_info = {}
        all_tasks = []  # list of (benchmark, work_dir, raw_cmd, full_task_str, idx)
        for b in selected:
            work_dir = self._work_dir(b)
            try:
                if not os.path.exists(work_dir):
                    raise FileNotFoundError(f"{work_dir} not existed")
                cmds, logs = self._build_cmds(b, os.path.join(work_dir, "speccmds.cmd"))
                reftime = self._get_reftime(b)
            except (OSError, RuntimeError) as e:
                bench_info[b] = self._failed_result(b, e)
                if not self.loose:
                    break
                continue
            bench_info[b] = {
                "name": b, "score_type": self._score_type(b),
                "reftime": reftime, "runtime": 0.0,
                "ratio": float("nan"), "exit_code": 0,
                "logs": logs, "cmds": [str(cmd) for cmd in cmds], "work_dir": work_dir,
            }
            for idx, c in enumerate(cmds, 1):
                all_tasks.append((b, work_dir, c, f"cd {shlex.quote(work_dir)} && {c}", idx))

        # The original h264 two-pass workaround (run pass-2 only after pass-1
        # succeeds) is removed: the environments in use manually rewrite the
        # x264 input/output so both passes are independent and can run in
        # parallel.  If the raw two-pass dependency pattern is still present,
        # error out instead of silently producing wrong results.
        h264_2 = "--pass 2 --stats x264_stats.log --bitrate 1000 --dumpyuv 200 --frames 1000 -o BuckBunny_New.264 BuckBunny.yuv 1280x720"
        if any(h264_2 in t[3] for t in all_tasks):
            raise RuntimeError(
                "detected h264 two-pass dependency (--pass 2 ...); this build "
                "needs the sequential pass-1/pass-2 workaround which has been "
                "removed. Use a run dir with independent input/output.")

        def _run(task_tuple):
            _, cwd, command, _, _ = task_tuple
            t0 = time.perf_counter()
            rc = _run_command(command, cwd, self.timeout)
            return rc, time.perf_counter() - t0

        failures = []
        with ThreadPoolExecutor(max_workers=self.threads) as executor:
            futures = {executor.submit(_run, t): t for t in all_tasks}
            while futures:
                done = next(as_completed(futures))
                task_tuple = futures.pop(done)
                b, work_dir, _c, task_str, idx = task_tuple
                try:
                    rc, elapsed = done.result()
                    if b in bench_info:
                        bench_info[b]["runtime"] += elapsed
                        if rc:
                            bench_info[b]["exit_code"] = rc
                    now = datetime.now().strftime("%m-%d %H:%M:%S")
                    if rc:
                        print(f"[{now}] FAIL: {b} #{idx}  {task_str}")
                        failures.append((b, idx, task_str))
                    else:
                        print(f"[{now}] SUCCESS: {b} #{idx}")
                except Exception as e:
                    bench_info[b]["exit_code"] = 1
                    bench_info[b]["error"] = str(e)
                    print(f"FAIL: {b} #{idx}  exception: {e}")
                    failures.append((b, idx, task_str))

        # Print failure summary so FAILs are not buried among SUCCESS lines
        if failures:
            print("\n" + "=" * 60)
            print(f"FAILURES: {len(failures)} task(s) failed")
            print("=" * 60)
            for b, idx, task_str in failures:
                print(f"  {b} #{idx}: {task_str}")
            print("=" * 60)

        for info in bench_info.values():
            if info["exit_code"] == 0 and info["runtime"] > 0 and not math.isnan(info["reftime"]):
                info["ratio"] = info["reftime"] / info["runtime"]
        return list(bench_info.values())

    @staticmethod
    def _valid_sample(result):
        return (result["exit_code"] == 0
                and result["runtime"] is not None
                and math.isfinite(result["runtime"]) and result["runtime"] > 0
                and result["ratio"] is not None
                and math.isfinite(result["ratio"]) and result["ratio"] > 0)

    @staticmethod
    def _score(results):
        ratios = [r["ratio"] for r in results if Runner._valid_sample(r)]
        if not ratios:
            return None
        return math.exp(sum(math.log(r) for r in ratios) / len(ratios))

    @staticmethod
    def _score_groups(results):
        for score_type in ("int", "xfp"):
            group = [r for r in results if r["score_type"] == score_type]
            if group:
                yield score_type, group

    # ------------------------------------------------------------------ output

    @staticmethod
    def _print_group_scores(payload):
        for label, key in (("int", "int_geomean"), ("xfp", "xfp_geomean")):
            if payload[key] is not None:
                print("%s score : %.3f" % (label, payload[key]))

    def _write_csv(self, payload):
        with open(payload["csv_path"], "w") as f:
            for score_type, group_results in self._score_groups(payload["benchmarks"]):
                for r in group_results:
                    if not self._valid_sample(r):
                        continue
                    f.write("%s,%.1f,%.3f,%.3f\n" % (r["name"], r["reftime"], r["runtime"], r["ratio"]))
                group_geomean = payload[f"{score_type}_geomean"]
                if group_geomean is not None:
                    f.write("score,,,%.3f\n" % group_geomean)

    def _write_json(self, payload):
        with open(payload["json_path"], "w") as f:
            json.dump(_json_safe(payload), f, indent=2)

    def _write_detail_csv(self, payload, samples):
        iterations = {run["iteration"]: run for run in payload["iterations"]}
        with open(payload["detail_csv_path"], "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(["benchmark", "reftime"]
                            + [f"runtime{i}" for i in range(1, self.repeat + 1)]
                            + [f"ratio{i}" for i in range(1, self.repeat + 1)]
                            + ["median_ratio"])
            for score_type, group in self._score_groups(payload["benchmarks"]):
                for r in group:
                    valid = [sample if sample and self._valid_sample(sample) else None
                             for sample in samples[r["name"]]]
                    row = [r["name"], "" if r["reftime"] is None else f'{r["reftime"]:.1f}']
                    for field in ("runtime", "ratio"):
                        row.extend(f'{sample[field]:.3f}' if sample else "" for sample in valid)
                    row.append(f'{r["ratio"]:.3f}' if self._valid_sample(r) else "")
                    writer.writerow(row)
                scores = []
                key = f"{score_type}_geomean"
                for i in range(1, self.repeat + 1):
                    score = iterations.get(i, {}).get(key)
                    scores.append("" if score is None else f"{score:.3f}")
                median_score = payload[key]
                scores.append("" if median_score is None else f"{median_score:.3f}")
                writer.writerow(["score", ""] + [""] * self.repeat + scores)

    def _summarize(self, samples):
        results = []
        for b, runs in samples.items():
            runs = [r for r in runs if r is not None]
            valid = [r for r in runs if self._valid_sample(r)]
            reftime = (valid or runs)[0]["reftime"] if runs else None
            runtime = statistics.median(r["runtime"] for r in valid) if valid else None
            failures = [r for r in runs if r["exit_code"]]
            results.append({
                "name": b,
                "score_type": self._score_type(b),
                "reftime": reftime,
                "runtime": runtime,
                "ratio": reftime / runtime if valid else float("nan"),
                "exit_code": 0 if valid else (failures[0]["exit_code"] if failures else 1),
                "successful_runs": len(valid),
                "failed_runs": len(failures),
                "missing_runs": self.repeat - len(runs),
                "logs": [path for r in runs for path in r["logs"]],
                "cmds": [cmd for r in runs for cmd in r["cmds"]],
                "work_dir": self._work_dir(b),
            })
        return results

    def _result_payload(self, results, log_dir, csv_path, json_path, error=None):
        if error or not results:
            exit_code = 2
        elif any(r["exit_code"] for r in results):
            exit_code = 0 if self.loose else 1
        else:
            exit_code = 0

        int_results = [r for r in results if r["score_type"] == "int"]
        xfp_results = [r for r in results if r["score_type"] == "xfp"]
        payload = {
            "spec_version": self.spec,
            "size": self.size,
            "tune": self.tune,
            "log_dir": log_dir,
            "csv_path": csv_path,
            "json_path": json_path,
            "benchmarks": results,
            "geomean": self._score(results),
            "int_geomean": self._score(int_results),
            "xfp_geomean": self._score(xfp_results),
            "exit_code": exit_code,
        }
        if error is not None:
            payload["error"] = error
        return payload

    def run(self):
        self._apply_slimit()
        if not self.dry_run:
            print("begin : ", datetime.now().strftime("%d/%m/%Y %H:%M:%S"))

        selected = self._select()
        samples = {b: [None] * self.repeat for b in selected}
        iterations = []
        error = None
        if not selected:
            error = f"no benchmarks matched -b {self.benchmark_arg!r} for SPEC {self.spec}"
            print(f"[!] {error}", file=sys.stderr)

        execute = self._run_st if self.threads == 1 else self._run_mt
        previous_log_dir = self._active_log_dir
        try:
            for i in range(1, self.repeat + 1):
                if not selected:
                    break
                log_dir = self.log_dir
                csv_path, json_path = self.csv_path, self.json_path
                if self.repeat > 1:
                    print(f"run {i}/{self.repeat}", file=sys.stderr)
                    log_dir = os.path.join(self.log_dir, f"run_{i:03d}")
                    csv_path = os.path.join(log_dir, "result.csv")
                    json_path = os.path.join(log_dir, "result.json")
                    if not self.dry_run:
                        os.makedirs(log_dir, exist_ok=True)
                self._iteration = i
                self._active_log_dir = log_dir
                results = []
                try:
                    results = execute(selected)
                except (OSError, RuntimeError) as e:
                    error = str(e)
                    print(f"[!] {error}", file=sys.stderr)

                run = self._result_payload(results, log_dir, csv_path, json_path, error)
                run["iteration"] = i
                iterations.append(run)
                for result in results:
                    samples[result["name"]][i - 1] = result
                if not self.dry_run:
                    if self.threads != 1:
                        self._print_group_scores(run)
                    if self.repeat > 1 and run["geomean"] is not None:
                        print("score : %.3f" % run["geomean"])
                    if self.repeat > 1:
                        self._write_csv(run)
                        self._write_json(run)
                if error or (not self.loose and run["exit_code"]):
                    break
        finally:
            self._iteration = 1
            self._active_log_dir = previous_log_dir

        if self.repeat == 1:
            results = iterations[0]["benchmarks"] if iterations else []
        else:
            results = self._summarize(samples)
        payload = self._result_payload(results, self.log_dir, self.csv_path, self.json_path, error)
        # Successful samples may coexist with failures in other iterations.
        # Preserve the overall failure status even when a median is available.
        if iterations:
            payload["exit_code"] = max(run["exit_code"] for run in iterations)
        payload.update({
            "repeat": self.repeat,
            "detail_csv_path": self.detail_csv_path,
            "iterations": iterations,
        })
        if not self.dry_run:
            if self.repeat > 1 and payload["geomean"] is not None:
                print("median summary:", file=sys.stderr)
                self._print_group_scores(payload)
            if payload["geomean"] is not None:
                print("score : %.3f" % payload["geomean"])
            self._write_csv(payload)
            self._write_detail_csv(payload, samples)
            self._write_json(payload)
            print("end   : ", datetime.now().strftime("%d/%m/%Y %H:%M:%S"))
        return payload


# --------------------------------------------------------------------- CLI

_CMD_EVAL_HELP = """\
--cmd-eval examples
  Run from a prepared SPEC directory or add --dir /path/to/spec.
  Use -n to preview commands. Python expressions still run during preview.
  Replace wrapper, simulator and config.py with your own tools.

  # Run perf and keep the benchmark's original stdin, stdout and stderr.
  ./runspec.py -n --cmd-eval 'inherit(["perf", "stat", "-o", log, "--", *argv])'

  # Pass the executable to the wrapper and repeat it as argv[0].
  ./runspec.py -n --cmd-eval 'inherit(["wrapper", "--", exe, *argv])'

  # Pass the program, arguments and optional I/O files as separate options.
  # The receiver must parse --options using shell quoting (e.g. shlex.split).
  ./runspec.py -n --cmd-eval '[
      "simulator", "--outdir", log, "config.py",
      opt("--cmd", exe), opt("--options", shlex.join(args)),
      opt("--input", stdin), opt("--output", stdout), opt("--errout", stderr),
  ]'

  # Wrap only selected benchmarks. Keep the others running normally.
  ./runspec.py -n --cmd-eval 'inherit(
      ["wrapper", *argv] if "gcc" in benchmark else argv
  )'

  # Keep SPEC input and save stdout and stderr next to each command's log.
  ./runspec.py -n --cmd-eval 'Command(
      argv, stdin=stdin, stdout=log + ".out", stderr=log + ".err"
  )'

  # Return shell text with quoted arguments and the original redirections.
  ./runspec.py -n --cmd-eval 'f"exec {shlex.join(argv)} {redirect}"'

  argv = [exe, *args]. Use *argv to preserve spaces and empty arguments.
  Missing streams are None. opt("--name", value) emits --name=value
  or skips the option when value is None or an empty string.
  Plain lists and strings use the parent streams unless redirected explicitly.
  You can also use ctx, cwd, benchmark, index, iteration, spec, size, tune,
  ext, log, os, Path and shlex. For longer expressions use --cmd-script FILE.
"""


def _make_parser():
    p = argparse.ArgumentParser(
        description=("Run spec cpu with prefix(none, qemu, perf, pin, dynamorio, strace, time), get log or performance,\n"
                     "Spec run directory should be prepared carefully,\n"
                     "Run test, train and ref in spec directory(00), or just -a setup(06,17,26), "),
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=_CMD_EVAL_HELP)
    p.add_argument('-i', '--size', default="test",
                   choices=['test', 'train', 'ref'])
    p.add_argument('-b', '--benchmark', default="all",
                   help="comma-separated groups, IDs, names or quoted globs, e.g. '500,*gcc*'")
    p.add_argument('-T', '--tune', default="base", choices=['base', 'peak'])
    p.add_argument('--ext', default="", help="auto probe, need not set")
    p.add_argument('--suffix', default="", help="suffix of output file")
    p.add_argument('-t', '--threads', default=1, type=int,
                   help="Allow N jobs at once;")
    p.add_argument('--repeat', default=1, type=int,
                   help="run the suite N times and summarize median runtimes (positive integer; default: 1)")
    p.add_argument('--redirect_stderr', action='store_true',
                   help="redirect host stderr to logfile.stderr, leaving ctx.stderr unchanged")
    p.add_argument('-l', '--loose', action='store_true', help="ignore errors")
    p.add_argument('-n', '--dry_run', action='store_true',
                   help="build and print commands without launching them")
    p.add_argument('-v', '--verbose', action='store_true',
                   help="Print cmd before exec cmd")
    p.add_argument('--no-intfp', dest='intfp', action='store_false',
                   help="omit the default int_ or xfp_ prefix from log names")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('-c', '--cmd-prefix', default='',
                      help='shell prefix before the SPEC command, %%s for the log path')
    mode.add_argument('--cmd-eval', metavar='EXPR',
                      help='trusted Python expression returning argv, shell text or Command\n'
                           'evaluated even with -n (see examples below)')
    mode.add_argument('--cmd-script', metavar='FILE',
                      help='trusted Python file defining build(ctx) (also called in dry runs)')
    p.add_argument('--title', default="test_title")
    p.add_argument('--stamp', default="time")
    p.add_argument('--result_dir',
                   default=os.path.expanduser('~') + '/runspec_result',
                   help="location of command logs, defaults to ~/runspec_result")
    p.add_argument('--dir', default=".")
    p.add_argument('--exe', default="", help="spec cpu exe dir")
    p.add_argument('--no_copy_exe', action="store_true",
                   help="do not copy exe to run dir (default: copy when --exe is used)")
    p.add_argument('--slimit', type=int, default=2048,
                   help="stack soft limit in MiB (default: 2048); -1 keeps current limits, "
                        "0 requests the hard limit; capped by the hard limit. "
                        "If the OS rejects the change, warn and keep current limits. Ignored in dry runs.")
    p.add_argument('--timeout', type=float, default=None,
                   help="max seconds per command; on timeout the process group is killed (rc=124). default: unlimited")
    return p


def _cli():
    args = _make_parser().parse_args()
    if args.verbose:
        print(args, file=sys.stderr)
    try:
        runner = Runner(
            dir=args.dir, exe=args.exe, benchmark=args.benchmark,
            size=args.size, tune=args.tune, ext=args.ext,
            suffix=args.suffix, threads=args.threads,
            redirect_stderr=args.redirect_stderr, loose=args.loose,
            dry_run=args.dry_run, verbose=args.verbose,
            intfp=args.intfp, cmd_prefix=args.cmd_prefix,
            cmd_eval=args.cmd_eval, cmd_script=args.cmd_script,
            title=args.title, stamp=args.stamp,
            result_dir=args.result_dir, copy_exe=not args.no_copy_exe,
            slimit=args.slimit, timeout=args.timeout, repeat=args.repeat,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
    print("log dir is %s" % runner.log_dir, file=sys.stderr)
    payload = runner.run()
    sys.exit(payload["exit_code"])


if __name__ == "__main__":
    # A builder importing Command must see the same class as the CLI.
    sys.modules.setdefault("runspec", sys.modules[__name__])
    _cli()
