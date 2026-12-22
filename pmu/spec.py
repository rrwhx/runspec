"""runspec --cmd-script adapter and offline aggregation of per-command PMU logs."""

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path


def build(ctx):
    """Return plain argv: only the collector opens the workload's files."""
    from . import command

    return command(
        ctx.argv,
        output=ctx.log + ".pmu",
        stdin=ctx.stdin,
        stdout=ctx.stdout,
        stderr=ctx.stderr,
        append_stdout=ctx.append_stdout,
        append_stderr=ctx.append_stderr,
    )


def task_logs(root):
    """The manifest owns benchmark names, input order, suffixes and repeat numbers."""
    manifest = root.with_name(root.name + ".json")
    if manifest.is_file():
        yield from _manifest_logs(root, manifest)
        return
    if (root / "result.json").is_file():
        yield from _manifest_logs(root, root / "result.json")
        return

    # A copied suite may have lost the sibling JSON. Use the per-run manifests
    # to detect missing commands instead of summing only the surviving folders.
    runs = sorted(p for p in root.glob("run_*") if p.is_dir() and re.fullmatch(r"run_\d+", p.name))
    if any((run / "result.json").is_file() for run in runs):
        for run in runs:
            yield from _manifest_logs(run, run / "result.json")
        return
    for path in sorted(root.rglob("*.pmu")):
        yield path, None


def _manifest_logs(root, manifest):
    info = json.loads(manifest.read_text())
    if "platform" in info and "benchmarks" not in info:
        yield root, None
        return
    if info.get("exit_code") or info.get("error"):
        raise ValueError(f"runspec reported a failure: {manifest}")
    for iteration in info.get("iterations", [info]):
        if iteration.get("exit_code") or iteration.get("error"):
            raise ValueError(f"incomplete iteration: {manifest}")
        for bench in iteration["benchmarks"]:
            if bench["exit_code"] or not bench["logs"]:
                raise ValueError(f"incomplete benchmark: {bench['name']}")
            for index, log in enumerate(bench["logs"], 1):
                rel = Path(log + ".pmu").relative_to(info["log_dir"])
                yield root / rel, (bench["name"], iteration.get("iteration", 1), index)


def infer_identity(path, result):
    name = re.fullmatch(r"(?:int_|xfp_)?(.+)_(\d+)\.pmu", path.name)
    if name:
        run = re.fullmatch(r"run_(\d+)", path.parent.name)
        return name[1], int(run[1]) if run else 1, int(name[2])
    if path.suffix == ".pmu":
        raise ValueError(f"missing runspec manifest for {path}")
    return Path(result["command"][0]).name, 1, 1


def _task_rows(profile, meta, path, repeat):
    """Read exactly one measured count per sample, group and event."""
    from . import event_rows

    source = path / "raw.csv"
    if type(repeat) is not int or repeat < 1:
        raise ValueError(f"{path / 'result.json'}: invalid repeat count")
    required = {"platform", "profile", "sample", "group", "event", "raw", "count",
                "enabled_ns", "running_ns"}
    data = {}
    with source.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        fields = reader.fieldnames or []
        if not required.issubset(fields) or len(set(fields)) != len(fields):
            raise ValueError(f"{source}: invalid raw CSV header")
        for row in reader:
            if (None in row or None in row.values() or row["platform"] != profile.platform
                    or row["profile"] != profile.name):
                raise ValueError(f"{source}:{reader.line_num}: invalid PMU row or profile")
            key = row["sample"], row["group"], row["event"]
            if key in data:
                raise ValueError(f"{source}: duplicate counter {key}")
            data[key] = row

    # Restore the profile order and recompute derived values (including IPC).
    for sample in range(1, repeat + 1):
        for group, events in profile.groups.items():
            counters = []
            for event, code in events.items():
                key = str(sample), group, event
                row = data.pop(key, None)
                if row is None or row["raw"] != code:
                    raise ValueError(f"{source}: missing or mismatched counter {key}")
                if not all(row[k].isdecimal() for k in ("count", "enabled_ns", "running_ns")):
                    raise ValueError(f"{source}: invalid counter {key}")
                ns = int(row["running_ns"])
                if ns <= 0 or ns != int(row["enabled_ns"]):
                    raise ValueError(f"{source}: invalid or multiplexed counter {key}")
                counters.append((event, int(row["count"]), ns))
            if not any(count for _, count, _ in counters):
                raise ValueError(f"{source}: all counters zero in sample {sample}, group {group}")
            yield from event_rows(profile, meta, sample, group, counters)
    if data:
        raise ValueError(f"{source}: unexpected counter {next(iter(data))}")


def report(root, output=None, source=None, *, platform=None, quiet=False):
    """Pool counters within each case and iteration, never average command ratios."""
    from . import load_profile, summary_rows, write_csv

    root = Path(root).resolve()
    output = Path(output).resolve() if output else root / "summary"
    raw, metrics = [], []
    cases = defaultdict(Counter)
    tasks = set()
    profile = None

    for path, identity in task_logs(root):
        if output == path.resolve():
            raise ValueError(f"summary would overwrite command data: {path}")
        result = json.loads((path / "result.json").read_text())
        if profile is None:
            profile = load_profile(source, platform=result["platform"], recorded=result["profile"])
            if platform not in (None, "auto", profile.platform):
                raise ValueError(f"recorded platform {profile.platform!r} != {platform!r}")
        if (result["platform"] != profile.platform or result["profile"] != profile.name
                or result.get("groups") != profile.groups):
            raise ValueError(f"inconsistent PMU profile in {path}")

        task = identity or infer_identity(path, result)
        if task in tasks:
            raise ValueError(f"duplicate PMU input: {task}")
        tasks.add(task)
        benchmark, iteration, index = task
        meta = dict(**profile.identity, benchmark=benchmark, iteration=iteration, index=index)

        counts = Counter()
        try:
            for row in _task_rows(profile, meta, path, result["repeat"]):
                counts[row["group"], row["event"]] += row["count"]
                raw.append(row)
        except csv.Error as exc:
            raise ValueError(f"{path / 'raw.csv'}: {exc}") from exc
        cases[benchmark, iteration].update(counts)
        metrics.append({**meta, **profile.metrics(dict(counts))})

    if not cases:
        raise ValueError(f"no complete PMU samples: {root}")
    bench_raw, bench_metrics = [], []
    for (benchmark, iteration), counts in sorted(cases.items()):
        key = dict(**profile.identity, benchmark=benchmark, iteration=iteration)
        bench_raw.extend({**key, **row} for row in summary_rows(profile, counts))
        bench_metrics.append({**key, **profile.metrics(dict(counts))})

    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / "raw.csv", raw)
    write_csv(output / "metrics.csv", metrics)
    write_csv(output / "benchmark_raw.csv", bench_raw)
    write_csv(output / "benchmark_metrics.csv", bench_metrics, echo=not quiet)
    if not quiet:
        print(f"{len(metrics)} commands, {len(cases)} benchmark runs -> {output}", file=sys.stderr)
