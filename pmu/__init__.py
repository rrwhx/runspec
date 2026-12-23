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


_CPU_MODELS = {
    ("AuthenticAMD", "26", "2"): "zen5",
    ("GenuineIntel", "6", "173"): "gnr",
}


def platform_id(cpuinfo=None):
    if cpuinfo is None:
        cpuinfo = Path("/proc/cpuinfo").read_text()
    first_cpu = cpuinfo.split("\n\n", 1)[0]
    fields = {}
    for line in first_cpu.splitlines():
        key, separator, value = line.partition(":")
        if separator:
            fields[key.strip()] = value.strip()
    if fields.get("CPU implementer", "").lower() == "0x41":
        return {"0xd4f": "v2", "0xd83": "v3"}.get(fields.get("CPU part", "").lower(), "generic")
    signature = (fields.get("vendor_id"), fields.get("cpu family"), fields.get("model"))
    return _CPU_MODELS.get(signature, "generic")


def ratio(num, den):
    return num / den if den > 0 else None


def execution_metrics(instructions, cycles):
    """Report IPC and the two integer counts from the same execution group."""
    return {
        "instructions": instructions,
        "cycles": cycles,
        "ipc": ratio(instructions, cycles),
    }


def miss_metrics(key, misses, accesses, instructions, *, rate_name=None):
    """An unavailable access count still allows MPKI to be reported."""
    return {
        rate_name or f"{key}_miss_ratio": None if accesses is None else ratio(misses, accesses),
        f"{key}_mpki": ratio(1000 * misses, instructions),
    }


def branch_metrics(instructions, cycles, branches, misses):
    return {
        **execution_metrics(instructions, cycles),
        "branches": branches,
        "branch_misses": misses,
        "branch_mispredict_rate": ratio(misses, branches),
        "branch_mpki": ratio(1000 * misses, instructions),
    }


def _group_events(group, events, catalog):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", group) or not events:
        raise ValueError(f"invalid or empty event group: {group}")
    if isinstance(events, Mapping):
        pairs = dict(events)
    elif isinstance(events, (list, tuple)):
        pairs = {name: catalog[name] if catalog is not None else name for name in events}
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
    With a catalog, list entries resolve to selectors in the platform's event table.
    """

    def __init__(self, name, groups, metrics, *, catalog=None, ipc_events=None):
        if not name or not groups or not callable(metrics):
            raise ValueError("a profile requires a name, groups and a metrics function")
        self.platform = None
        self.name = name
        self.metrics = metrics
        self.groups = {key: _group_events(key, events, catalog) for key, events in groups.items()}
        self.ipc_events = ipc_events
        if ipc_events:
            if len(ipc_events) != 2 or len(set(ipc_events)) != 2:
                raise ValueError("ipc_events must be an (instructions, cycles) pair")
            for group, events in self.groups.items():
                if not set(ipc_events) <= events.keys():
                    raise ValueError(f"missing IPC counters in group {group}")

    @property
    def identity(self):
        return {"platform": self.platform, "profile": self.name}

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
                # Arm core PMU names vary by kernel. The raw form does not require "cpu".
                if self.platform in ("v2", "v3"):
                    spec = f"{spec}/name={label}/"
                else:
                    spec = f"cpu/config=0x{spec[1:]},name={label}/"
            events.append(spec)
        return "{" + ",".join(events) + "}:uD"


GENERIC_GROUPS = {
    "core": ["cycles", "instructions", "branches", "branch-misses"],
}


def generic_metrics(counts):
    instructions = counts["core", "instructions"]
    mispredicted = counts["core", "branch-misses"]
    return {
        **execution_metrics(instructions, counts["core", "cycles"]),
        "branch_mispredict_rate": ratio(mispredicted, counts["core", "branches"]),
        "branch_mpki": ratio(1000 * mispredicted, instructions),
    }


TWO_COUNTER_GROUPS = {
    "execution": ["cycles", "instructions"],
    "branch": ["branches", "branch-misses"],
}


def two_counter_metrics(counts):
    return {
        **execution_metrics(counts["execution", "instructions"], counts["execution", "cycles"]),
        "branch_mispredict_rate": ratio(
            counts["branch", "branch-misses"], counts["branch", "branches"]
        ),
    }


_PORTABLE = {
    "generic": (GENERIC_GROUPS, generic_metrics),
    "two_counters": (TWO_COUNTER_GROUPS, two_counter_metrics),
}


def load_profile(source=None, *, platform="auto", recorded=None):
    """Resolve platform first, then select a profile for that platform.

    Only explicit sources may execute a file. A recorded name is data.
    """
    from . import gnr, neoverse, zen5

    platforms = {
        "zen5": (zen5, zen5.PROFILES),
        "gnr": (gnr, gnr.PROFILES),
        "v2": (neoverse, neoverse.V2_PROFILES),
        "v3": (neoverse, neoverse.V3_PROFILES),
        "generic": (None, {}),
    }
    if platform == "auto" and recorded is None:
        platform = platform_id()
    if platform not in platforms:
        raise ValueError(f"unknown PMU platform {platform!r}")

    cpu, profiles = platforms[platform]
    name = os.fspath(source) if source else recorded or "default"
    if name in profiles:
        groups, metrics = profiles[name]
        profile = Profile(name, groups, metrics, catalog=cpu.EVENTS,
                          ipc_events=(cpu.INSTRUCTIONS, cpu.CYCLES))
    elif name in _PORTABLE:
        profile = Profile(name, *_PORTABLE[name])
    elif cpu is None and name == "default":
        profile = Profile(name, GENERIC_GROUPS, generic_metrics)
    elif source and name.endswith(".py"):
        profile = runpy.run_path(str(Path(name).expanduser())).get("PROFILE")
        if not isinstance(profile, Profile):
            raise ValueError(f"{name} must define PROFILE = Profile(...)")
    else:
        raise ValueError(f"unknown profile {name!r} for {platform}; "
                         "custom profiles require --profile FILE.py")
    if recorded is not None and recorded != profile.name:
        raise ValueError(f"recorded profile {recorded!r} does not match {profile.name!r}")
    profile.platform = platform
    return profile


def command(argv, *, output, stdin=None, stdout=None, stderr=None,
            append_stdout=False, append_stderr=False, platform=None, profile=None,
            perf=None, repeat=None):
    """Build a shell-free argv, suitable for runspec and other schedulers."""
    if isinstance(argv, (str, bytes)) or not argv:
        raise ValueError("argv must be a nonempty sequence of arguments")
    script = Path(__file__).resolve().with_name("collect_pmu.py")
    args = [sys.executable, str(script), "--quiet", "--output", os.fspath(output)]
    for key, value in (("stdin", stdin), ("stdout", stdout), ("stderr", stderr),
                       ("platform", platform), ("profile", profile), ("perf", perf),
                       ("repeat", repeat)):
        if value is not None:
            args.append(f"--{key}={value}")
    if append_stdout:
        args.append("--append-stdout")
    if append_stderr:
        args.append("--append-stderr")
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
        if (code is None or row.get("raw", code) != code
                or row.get("platform", profile.platform) != profile.platform
                or row.get("profile", profile.name) != profile.name):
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
