#!/usr/bin/env python3
"""Measure a replayable command using a built-in or custom Linux PMU profile."""

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

# Allow absolute script paths and runspec's runpy callback from any cwd.
if not __package__:
    parent = str(Path(__file__).resolve().parent.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)

from pmu import build as build  # runspec --cmd-script looks up this name.
from pmu import event_rows, load_profile, measurement_files, parse_stat, sum_counts, write_csv
from pmu.spec import report


@contextmanager
def input_file(path):
    """Only --stdin - reads the caller's stdin. Reopen the file on every pass."""
    if path != Path("-"):
        yield path
        return
    with tempfile.NamedTemporaryFile() as spool:
        shutil.copyfileobj(sys.stdin.buffer, spool)
        spool.flush()
        yield Path(spool.name)


def same_file(left, right):
    return (left.resolve() == right.resolve()
            or (left.exists() and right.exists() and left.samefile(right)))


@dataclass(frozen=True)
class Streams:
    stdin: Path
    stdout: Path
    stderr: Path
    append_stdout: bool = False
    append_stderr: bool = False

    def __post_init__(self):
        for dest in (self.stdout, self.stderr):
            if self.stdin.is_file() and same_file(self.stdin, dest):
                raise ValueError(f"refusing to overwrite input: {dest}")

    @property
    def merged(self):
        return same_file(self.stdout, self.stderr)


def adopt_unwaited_children():
    # On fast exits perf stat's SIGCHLD handler can clear child_pid before
    # wait4(), making perf report success. Adopt that zombie in this single-job
    # collector so the original status survives, without measuring a shell shim.
    pr_set_child_subreaper = 36
    if ctypes.CDLL(None, use_errno=True).prctl(pr_set_child_subreaper, 1, 0, 0, 0):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def workload_status(status):
    while True:
        try:
            pid, child_status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return status
        if not pid:
            return status
        status = status or os.waitstatus_to_exitcode(child_status)


def copy_diagnostics(source, target):
    """Skip the perf -v preamble, leaving application stderr as bytes."""
    source.seek(0)
    # Symbolic events can each add an expansion line before the control
    # descriptor message. Stop at that boundary, even if the application
    # starts by printing a line that resembles a perf diagnostic.
    while True:
        pos = source.tell()
        line = source.readline(4096)
        if line.rstrip() == b"Control descriptor is not initialized":
            break
        if line.startswith(b"Using CPUID ") or re.fullmatch(rb"\S+ -> \S+/.*/\s*", line):
            continue
        source.seek(pos)
        break
    shutil.copyfileobj(source, target)


def measure(profile, perf, command, group, path, streams, emit):
    args = [perf, "stat", "-v", "--no-scale", "-x,", "-o", str(path),
            "-e", profile.selector(group), "--", *command]
    # perf -v writes timings to -o and notices to stderr. No extra process
    # between perf and the measured program. Share one fd for merged streams.
    with streams.stdin.open("rb") as stdin, tempfile.TemporaryFile() as err:
        joined = emit and streams.merged
        with ExitStack() as stack:
            stdout = subprocess.DEVNULL
            if joined:
                stdout = err
            elif emit:
                stdout = stack.enter_context(
                    streams.stdout.open("ab" if streams.append_stdout else "wb")
                )
            proc = subprocess.run(args, stdin=stdin, stdout=stdout, stderr=err,
                                  env=dict(os.environ, LC_ALL="C"))
        rc = workload_status(proc.returncode)
        if emit:
            dest = streams.stdout if joined else streams.stderr
            append = streams.append_stdout if joined else streams.append_stderr
            with dest.open("ab" if append else "wb") as target:
                copy_diagnostics(err, target)
        if rc:
            copy_diagnostics(err, sys.stderr.buffer)
            raise subprocess.CalledProcessError(rc, command)
        try:
            return parse_stat(profile, group, path.read_text())
        except ValueError:
            err.seek(0)
            shutil.copyfileobj(err, sys.stderr.buffer)
            raise


def run(args):
    profile = load_profile(args.profile, platform=args.platform)
    adopt_unwaited_children()
    perf = args.perf or str(Path.home() / "perf")
    if not args.perf and not os.access(perf, os.X_OK):
        perf = "perf"
    if args.output:
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=False)
    else:
        output = Path(tempfile.mkdtemp(prefix="pmu-", dir=".")).resolve()
    if not args.quiet:
        print(f"PMU {profile.platform}/{profile.name}: {len(profile.groups)} group(s) -> {output}",
              file=sys.stderr)

    raw = []
    key = profile.identity
    with input_file(args.stdin) as source:
        streams = Streams(
            source, args.stdout or output / "stdout", args.stderr or output / "stderr",
            args.append_stdout, args.append_stderr,
        )
        for dest in (streams.stdout, streams.stderr):
            if dest.resolve().parent == output and (
                dest.name in {"raw.csv", "metrics.csv", "result.json", "result.json.tmp"}
                or dest.name.endswith(".perf")
            ):
                raise ValueError(f"output conflicts with a collector log: {dest}")
        last_group = next(reversed(profile.groups))
        for sample, group, path in measurement_files(profile, output, args.repeat):
            last = sample == args.repeat and group == last_group
            counters = measure(profile, perf, args.command, group, path, streams, last)
            raw.extend(event_rows(profile, key, sample, group, counters))
    counts = sum_counts(profile, raw)
    metrics = profile.metrics(counts)
    write_csv(output / "raw.csv", raw)
    write_csv(output / "metrics.csv", [{**key, **metrics}], echo=not args.quiet)
    # Completion marker: an interrupted or failed task never becomes a zero sample.
    result = dict(**key, groups=profile.groups, command=args.command, repeat=args.repeat,
                  perf=perf, metrics=metrics, group_ipc=profile.group_ipc(counts),
                  stdin=str(args.stdin), stdout=str(streams.stdout), stderr=str(streams.stderr),
                  append_stdout=args.append_stdout, append_stderr=args.append_stderr)
    pending = output / "result.json.tmp"
    pending.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    pending.replace(output / "result.json")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", type=Path, help="new output directory for a command")
    parser.add_argument("--report", type=Path, help="summarize command raw.csv files")
    parser.add_argument("--platform", help="auto, zen5, gnr, v2, v3 or generic (PMU_PLATFORM)")
    parser.add_argument("--profile",
                        help="default, branch, generic, two_counters or FILE.py (PMU_PROFILE)")
    parser.add_argument("--perf", help="perf executable (PMU_PERF, then ~/perf or PATH)")
    parser.add_argument("--repeat", type=int, help="rounds per command (PMU_REPEAT, default 1)")
    parser.add_argument("--stdin", type=Path, default=Path(os.devnull),
                        help="input file, reopened for each pass; - spools a pipe once")
    parser.add_argument("--stdout", type=Path, help="program output (default: OUTPUT/stdout)")
    parser.add_argument("--stderr", type=Path, help="program errors (default: OUTPUT/stderr)")
    parser.add_argument("--append-stdout", action="store_true", help="append final stdout")
    parser.add_argument("--append-stderr", action="store_true", help="append final stderr")
    parser.add_argument("-q", "--quiet", action="store_true", help="only write measurement files")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.command[:1] == ["--"]:
        args.command.pop(0)
    if bool(args.command) == bool(args.report):
        parser.error("use -- COMMAND [ARGS...] or --report DIR")
    # The shell used for offline analysis may target a different machine or plan.
    if args.command:
        args.platform = args.platform or os.getenv("PMU_PLATFORM") or "auto"
        args.profile = args.profile or os.getenv("PMU_PROFILE")
        args.perf = args.perf or os.getenv("PMU_PERF")
        if args.repeat is None:
            try:
                args.repeat = int(os.getenv("PMU_REPEAT", "1"))
            except ValueError:
                parser.error("PMU_REPEAT must be a positive integer")
        if args.repeat <= 0:
            parser.error("--repeat / PMU_REPEAT must be positive")
    try:
        if args.report:
            report(args.report, args.output, args.profile, platform=args.platform, quiet=args.quiet)
        else:
            run(args)
    except subprocess.CalledProcessError as exc:
        print(f"PMU: perf/command exit {exc.returncode}: {exc.cmd}", file=sys.stderr)
        return exc.returncode if exc.returncode > 0 else 128 - exc.returncode
    except (OSError, ValueError, KeyError, ImportError) as exc:
        print(f"PMU: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
