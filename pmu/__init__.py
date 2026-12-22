"""Public Python API for grouped Linux perf measurements and offline metrics."""

import csv
import json
import os
import re
import runpy
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping
from pathlib import Path

from .spec import build as build


_RAW_CODE = re.compile(r"r[0-9a-fA-F]+")


def ratio(num, den):
    return num / den if den > 0 else None


def execution_metrics(instructions, cycles):
    """Report IPC and the two integer counts from the same execution group."""
    return {
        "instructions": instructions,
        "cycles": cycles,
        "ipc": ratio(instructions, cycles),
    }


def _group_events(group, events):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", group) or not events:
        raise ValueError(f"invalid or empty event group: {group}")
    if isinstance(events, Mapping):
        pairs = dict(events)
    elif isinstance(events, (list, tuple)):
        pairs = {name: name for name in events}
    else:
        raise ValueError(f"event group {group} must be an ordered list or mapping")
    if len(pairs) != len(events):
        raise ValueError(f"duplicate event in group {group}")

    for label, spec in pairs.items():
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", label):
            raise ValueError(f"invalid perf label: {label}")
        if not isinstance(spec, str) or not spec or any(c in spec for c in "{}\r\n"):
            raise ValueError(f"invalid perf selector for {label}")
        if label == spec or _RAW_CODE.fullmatch(spec):
            continue
        pmu, _, terms = spec.partition("/")
        if not pmu or not terms.endswith("/") or f"name={label}" not in terms[:-1].split(","):
            raise ValueError(f"perf selector must emit label {label}: {spec}")
    return pairs


class Profile:
    """Ordered, process-local perf groups and a function of counts[group, event].

    A group can be a list of perf event names or a mapping from output labels
    to raw codes (rNNN), named PMU expressions or matching symbolic names.
    """

    def __init__(self, name, groups, metrics, *, ipc_events=None):
        if not name or not groups or not callable(metrics):
            raise ValueError("a profile requires a name, groups and a metrics function")
        self.name = name
        self.metrics = metrics
        self.groups = {key: _group_events(key, events) for key, events in groups.items()}
        self.ipc_events = ipc_events
        if ipc_events:
            if len(ipc_events) != 2 or len(set(ipc_events)) != 2:
                raise ValueError("ipc_events must be an (instructions, cycles) pair")
            for group, events in self.groups.items():
                if not set(ipc_events) <= events.keys():
                    raise ValueError(f"missing IPC counters in group {group}")

    def group_ipc(self, counts):
        if not self.ipc_events:
            return {}
        instructions, cycles = self.ipc_events
        return {
            group: ratio(counts[group, instructions], counts[group, cycles])
            for group in self.groups
        }

    def selector(self, group):
        events = []
        for label, spec in self.groups[group].items():
            if _RAW_CODE.fullmatch(spec):
                spec = f"cpu/config=0x{spec[1:]},name={label}/"
            events.append(spec)
        return "{" + ",".join(events) + "}:uD"


def load_profile(source="auto", *, recorded=None):
    """Select for this host, or by recorded name for an offline report.

    External Python code is only loaded when the caller explicitly opts in.
    Never use a path obtained from an untrusted measurement log as code.
    """
    from .profiles import PROFILES, platform_id

    source = os.fspath(source)
    if source == "auto":
        source = recorded or platform_id(Path("/proc/cpuinfo").read_text())
        if source not in PROFILES:
            raise ValueError(f"unknown recorded profile {source!r}; supply its --profile FILE.py")
    if source in PROFILES:
        profile = PROFILES[source]
    else:
        profile = runpy.run_path(str(Path(source).expanduser())).get("PROFILE")
        if not isinstance(profile, Profile):
            raise ValueError(f"{source} must define PROFILE = Profile(...)")
    if recorded and recorded != profile.name:
        raise ValueError(f"recorded profile {recorded!r} does not match {profile.name!r}")
    return profile


def command(argv, *, output, stdin=None, stdout=None, stderr=None,
            append_stdout=False, append_stderr=False, profile=None,
            perf=None, repeat=1):
    """Build a shell-free argv, suitable for runspec and other schedulers."""
    if isinstance(argv, (str, bytes)) or not argv:
        raise ValueError("argv must be a nonempty sequence of arguments")
    script = Path(__file__).resolve().with_name("collect_pmu.py")
    args = [sys.executable, str(script), "--quiet", "--output", os.fspath(output)]
    for key, value in (("stdin", stdin), ("stdout", stdout), ("stderr", stderr),
                       ("profile", profile), ("perf", perf)):
        if value is not None:
            args.append(f"--{key}={value}")
    if append_stdout:
        args.append("--append-stdout")
    if append_stderr:
        args.append("--append-stderr")
    if repeat != 1:
        args.extend(["--repeat", str(repeat)])
    return [*args, "--", *argv]


def collect(argv, *, output, cwd=None, **options):
    """Run an isolated worker; do not change affinity or reap the caller's children."""
    args = command(argv, output=output, **options)
    subprocess.run(args, cwd=cwd, check=True)
    return json.loads((Path(cwd or ".") / output / "result.json").read_text())


def parse_stat(profile, group, text):
    """Match perf stat -v exact integer timings with its unscaled CSV output."""
    times = {}
    rows = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"(\S+):\s+(\d+) (\d+) (\d+)", line)
        if match:
            name, *numbers = match.groups()
            if name in times:
                raise ValueError(f"{group}: duplicate counter {name}")
            times[name] = tuple(map(int, numbers))
            continue
        fields = line.split(",")
        if len(fields) < 5 or not fields[0].isdigit():
            raise ValueError(f"{group}: missing or invalid perf count: {line}")
        count, _, name, runtime, pct = fields[:5]
        value, ns = int(count), int(runtime)
        if ns <= 0 or float(pct) != 100 or times.get(name) != (value, ns, ns):
            raise ValueError(f"{group}/{name}: invalid or multiplexed: {times.get(name)}; {line}")
        rows.append((name, value, ns))
    expected = list(profile.groups[group])
    if [r[0] for r in rows] != expected or len(times) != len(expected):
        raise ValueError(f"{group}: missing, unexpected or out-of-order counters")
    if not any(r[1] for r in rows):
        raise ValueError(f"{group}: all counters zero")
    return rows


def write_csv(path, rows, *, echo=False):
    with path.open("w", newline="", encoding="utf-8") as stream:
        fields = list(rows[0])
        writers = [csv.DictWriter(stream, fields)]
        if echo:
            writers.append(csv.DictWriter(sys.stdout, fields, lineterminator="\n"))
        for writer in writers:
            writer.writeheader()
        for row in rows:
            values = {k: "n.a." if v is None else v for k, v in row.items()}
            for writer in writers:
                writer.writerow(values)


def measurement_files(profile, directory, repeat):
    """Yield the output path for each live perf invocation."""
    for sample in range(1, repeat + 1):
        for group in profile.groups:
            yield sample, group, directory / f"{sample:03d}-{group}.perf"


def event_rows(profile, key, sample, group, counters):
    if profile.ipc_events:
        instructions, cycles = profile.ipc_events
        counts = {name: count for name, count, _ in counters}
        ipc = ratio(counts[instructions], counts[cycles])
    for event, count, ns in counters:
        row = dict(**key, sample=sample, group=group, event=event, raw=profile.groups[group][event],
                   count=count, enabled_ns=ns, running_ns=ns)
        if profile.ipc_events:
            row["group_ipc"] = ipc if event == instructions else ""
        yield row


def sum_counts(profile, raw):
    """Validate each input/sample before pooling counters with the same group and name."""
    counts = Counter()
    occurrences = defaultdict(Counter)
    fields = ("benchmark", "iteration", "index", "sample")
    for row in raw:
        group, event = row["group"], row["event"]
        code = profile.groups.get(group, {}).get(event)
        if (code is None or row.get("platform", profile.name) != profile.name
                or row.get("raw", code) != code):
            raise ValueError(f"unexpected event for {profile.name}: {group}/{event}")
        if "enabled_ns" in row or "running_ns" in row:
            ns = int(row.get("enabled_ns", 0))
            if ns <= 0 or ns != int(row.get("running_ns", 0)):
                raise ValueError(f"incomplete timing: {group}/{event}")

        sample = tuple(row.get(key) for key in fields)
        occurrences[sample][group, event] += 1
        counts[group, event] += int(row["count"])

    if not counts:
        raise ValueError("no counters to summarize")
    expected = {(g, e) for g, events in profile.groups.items() for e in events}
    for sample, seen in occurrences.items():
        label = ", ".join(f"{k}={v}" for k, v in zip(fields, sample) if v is not None) or "input"
        missing = expected - seen.keys()
        if missing:
            group, event = min(missing)
            raise ValueError(f"missing counter: {group}/{event} in {label}")
        if len(set(seen.values())) != 1:
            raise ValueError(f"unequal sample counts for events in {label}")
    return dict(counts)


def summary_rows(profile, counts):
    ipc = profile.group_ipc(counts)
    rows = []
    for group, events in profile.groups.items():
        for name, code in events.items():
            row = dict(group=group, event=name, raw=code, count=counts[group, name])
            if profile.ipc_events:
                row["group_ipc"] = ipc[group] if name == profile.ipc_events[0] else ""
            rows.append(row)
    return rows


def summarize(profile, raw):
    """Return per-event sums and metrics from complete rows, including csv.DictReader rows."""
    counts = sum_counts(profile, raw)
    return summary_rows(profile, counts), profile.metrics(counts)


def total(profile, raw):
    return profile.metrics(sum_counts(profile, raw))
