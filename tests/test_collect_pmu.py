"""PMU regression tests. No PMU, SPEC data, or host privileges required."""

import contextlib
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pmu
import runspec
from pmu import collect_pmu as worker
from pmu import spec as adapter


def perf_text(profile, group, values=None):
    values = values or {}
    lines = ["# started on test machine", ""]
    for name in profile.groups[group]:
        lines.append(f"{name}: {values.get(name, 10)} 100000 100000")
    for name in profile.groups[group]:
        lines.append(f"{values.get(name, 10)},,{name},100000,100.00,,")
    return "\n".join(lines) + "\n"


def counts(profile):
    groups = profile.groups
    return {(group, name): 100 for group, events in groups.items() for name in events}


def raw_rows(profile, values=None, repeat=1):
    values = values or {}
    return [
        dict(**profile.identity, sample=sample, group=group, event=event, raw=code,
             count=values.get((group, event), 10), enabled_ns=1000, running_ns=1000)
        for sample in range(1, repeat + 1)
        for group, events in profile.groups.items()
        for event, code in events.items()
    ]


class TestPMU(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in ("PMU_PLATFORM", "PMU_PROFILE", "PMU_REPEAT", "PMU_PERF"):
            os.environ.pop(key, None)

    def test_detection(self):
        cases = [
            ("vendor_id : AuthenticAMD\ncpu family : 26\nmodel : 2", "zen5"),
            ("vendor_id : GenuineIntel\ncpu family : 6\nmodel : 173", "gnr"),
            ("vendor_id : GenuineIntel\ncpu family : 6\nmodel : 85", "generic"),
            ("CPU implementer : 0x41\nCPU part : 0xd4f\nCPU revision : 1", "v2"),
            ("CPU implementer : 0x41\nCPU part : 0xD83", "v3"),
            ("CPU implementer : 0x41\nCPU part : 0xd49", "generic"),
            ("CPU implementer : 0x42\nCPU part : 0xd4f", "generic"),
            ("CPU implementer : 0x41", "generic"),
        ]
        for cpuinfo, expected in cases:
            with self.subTest(cpuinfo=cpuinfo):
                self.assertEqual(pmu.platform_id(cpuinfo), expected)

    def test_profiles_own_their_groups(self):
        for platform, name, groups in [
            ("zen5", "default", list("12345678")),
            ("gnr", "default", list("12345")),
            ("v2", "default", list("12345")),
            ("v3", "default", list("12345")),
            ("generic", "default", ["core"]),
            ("zen5", "generic", ["core"]),
            ("gnr", "two_counters", ["execution", "branch"]),
        ]:
            with self.subTest(platform=platform, name=name):
                profile = pmu.load_profile(name, platform=platform)
                self.assertEqual(profile.identity, {"platform": platform, "profile": name})
                self.assertEqual(list(profile.groups), groups)
        with self.assertRaisesRegex(ValueError, "unknown profile"):
            pmu.load_profile("branch", platform="generic")
        with self.assertRaisesRegex(ValueError, "unknown PMU platform"):
            pmu.load_profile(platform="unknown")

    def test_ratio_names_are_consistent_across_profiles(self):
        expected = {
            "branch_miss_ratio", "itlb_walk_ratio", "dtlb_walk_ratio",
            "l1i_miss_ratio", "l1_itlb_miss_ratio", "l1d_miss_ratio",
            "l1_dtlb_miss_ratio", "l2_miss_ratio", "l3_miss_ratio",
        }
        for platform in ("zen5", "gnr", "v2", "v3"):
            for name in ("default", "branch", "generic", "two_counters"):
                with self.subTest(platform=platform, profile=name):
                    profile = pmu.load_profile(name, platform=platform)
                    metrics = profile.metrics(counts(profile))
                    self.assertFalse(any(k.endswith("_rate") for k in metrics))
                    ratios = {k for k in metrics if k.endswith("_ratio")}
                    self.assertEqual(ratios, expected if name == "default"
                                     else {"branch_miss_ratio"})

    def test_branch_profile(self):
        for platform, codes in [
            ("zen5", ["r00c0", "r0076", "r00c2", "r00c3"]),
            ("gnr", ["r00c4", "r00c5", "r003c", "r00c0"]),
            ("v2", ["r08", "r11", "r21", "r22"]),
            ("v3", ["r08", "r11", "r21", "r22"]),
        ]:
            with self.subTest(platform=platform):
                profile = pmu.load_profile("branch", platform=platform)
                self.assertEqual(list(profile.groups), ["1"])
                self.assertEqual(list(profile.groups["1"].values()), codes)
                samples = [200, 4, 500, 1000] if platform == "gnr" else [1000, 500, 200, 4]
                values = dict(zip(codes, samples))
                data = {("1", name): values[code] for name, code in profile.groups["1"].items()}
                self.assertEqual(profile.metrics(data), {
                    "instructions": 1000, "cycles": 500, "ipc": 2,
                    "branches": 200, "branch_misses": 4,
                    "branch_miss_ratio": 0.02, "branch_mpki": 4,
                })
                empty = profile.metrics(dict.fromkeys(data, 0))
                self.assertIsNone(empty["branch_miss_ratio"])
                self.assertIsNone(empty["branch_mpki"])

    def test_each_group_has_ipc_and_fits_counters(self):
        for platform, sizes, pair in [
            ("zen5", [6, 6, 6, 5, 5, 6, 5, 6], ("r00c0", "r0076")),
            ("gnr", [9, 9, 8, 9, 5], ("r003c", "r00c0")),
            ("v2", [7, 4, 7, 7, 6], ("r08", "r11")),
            ("v3", [7, 4, 7, 7, 6], ("r08", "r11")),
        ]:
            profile = pmu.load_profile(platform=platform)
            data = counts(profile)
            ins, cycles = profile.ipc_events
            for group, events in profile.groups.items():
                codes = list(events.values())
                self.assertEqual(len(events), sizes[int(group) - 1])
                self.assertEqual(tuple(codes[-2:] if platform == "gnr" else codes[:2]), pair)
                data[group, ins] = 100 * int(group)
                self.assertEqual(profile.group_ipc(data)[group], int(group))
            data["1", cycles] = 0
            self.assertIsNone(profile.group_ipc(data)["1"])

    def test_execution_metrics_use_only_the_first_group(self):
        cases = [
            ("zen5", "default", "1", "ex_ret_instr", "ls_not_halted_cyc"),
            ("gnr", "default", "1", "inst_retired.any_p", "cpu_clk_unhalted.thread_p"),
            ("v2", "default", "1", "inst_retired", "cpu_cycles"),
            ("v3", "default", "1", "inst_retired", "cpu_cycles"),
            ("generic", "default", "core", "instructions", "cycles"),
            ("generic", "two_counters", "execution", "instructions", "cycles"),
        ]
        for platform, name, group, instructions, cycles in cases:
            with self.subTest(platform=platform, profile=name):
                profile = pmu.load_profile(name, platform=platform)
                data = counts(profile)
                data[group, instructions] = 2**53 + 1
                data[group, cycles] = 2**52
                metrics = profile.metrics(data)
                self.assertEqual(list(metrics)[:3], ["instructions", "cycles", "ipc"])
                self.assertEqual(metrics["instructions"], 2**53 + 1)
                self.assertEqual(metrics["cycles"], 2**52)
                self.assertEqual(metrics["ipc"], metrics["instructions"] / metrics["cycles"])
                data[group, cycles] = 0
                metrics = profile.metrics(data)
                self.assertEqual(metrics["cycles"], 0)
                self.assertIsNone(metrics["ipc"])

    def test_collection_environment_and_explicit_overrides(self):
        os.environ.update(PMU_PLATFORM="zen5", PMU_PROFILE="branch", PMU_REPEAT="2",
                          PMU_PERF="/path/to/perf")
        with patch.object(worker, "run") as run:
            worker.main(["--", "prog"])
            args = run.call_args.args[0]
            self.assertEqual((args.platform, args.profile, args.repeat, args.perf),
                             ("zen5", "branch", 2, "/path/to/perf"))
            command = pmu.command(["prog"], output="dest", platform="gnr", profile="default",
                                  repeat=1, perf="perf")
            worker.main(command[2:])
            args = run.call_args.args[0]
            self.assertEqual((args.platform, args.profile, args.repeat, args.perf),
                             ("gnr", "default", 1, "perf"))
        for repeat in ("0", "-1", "invalid"):
            os.environ["PMU_REPEAT"] = repeat
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                worker.main(["--", "prog"])

    def test_branch_report_uses_recorded_profile_and_rejects_mixing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "case_1.pmu"
            second = root / "case_2.pmu"
            os.environ["PMU_PROFILE"] = "branch"
            with patch.object(pmu, "platform_id", return_value="zen5"), \
                    patch.object(worker, "measure") as measure, \
                    patch.object(worker, "adopt_unwaited_children"):
                profile = pmu.load_profile("branch")
                measure.return_value = pmu.parse_stat(profile, "1", perf_text(profile, "1"))
                self.assertEqual(worker.main(["-q", "-o", str(first), "--", "prog"]), 0)
                measure.assert_called_once()
            os.environ.update(PMU_PLATFORM="gnr", PMU_PROFILE="default", PMU_REPEAT="invalid")
            with patch.object(pmu, "platform_id", side_effect=AssertionError("offline detection")):
                self.assertEqual(worker.main(["--report", temp, "-q"]), 0)
            for path in root.rglob("*.csv"):
                with path.open() as f:
                    row = next(csv.DictReader(f))
                    self.assertEqual((row["platform"], row["profile"]), ("zen5", "branch"))
            for platform, source in [("gnr", None), (None, "default")]:
                with self.assertRaisesRegex(ValueError, "recorded"):
                    adapter.report(root, source=source, platform=platform, quiet=True)
            second.mkdir()
            result = json.loads((first / "result.json").read_text())
            for change in ({"profile": "default"}, {"platform": "gnr"}):
                (second / "result.json").write_text(json.dumps({**result, **change}))
                with self.assertRaisesRegex(ValueError, "inconsistent PMU profile"):
                    adapter.report(root, quiet=True)

    def test_report_rejects_missing_or_mismatched_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            task = Path(temp) / "case_1.pmu"
            task.mkdir()
            meta = dict(platform="zen5", profile="default", repeat=1)
            for plan in (None, {"1": {"other": "rffff"}}):
                meta["groups"] = plan
                (task / "result.json").write_text(json.dumps(meta))
                with self.assertRaisesRegex(ValueError, "inconsistent PMU profile"):
                    adapter.report(Path(temp), quiet=True)

    def test_named_counts_are_independent_of_event_order(self):
        for name in ("zen5", "gnr"):
            profile = pmu.load_profile(platform=name)
            data = {key: i for i, key in enumerate(counts(profile), start=1)}
            expected = profile.metrics(data)
            # Change the plan order in memory only. Do not schedule it on hardware.
            reversed_groups = {
                group: dict(reversed(events.items())) for group, events in profile.groups.items()
            }
            with self.subTest(name=name), patch.object(profile, "groups", reversed_groups):
                rows = [
                    dict(group=g, event=e, count=data[g, e])
                    for g, events in profile.groups.items()
                    for e in events
                ]
                self.assertEqual(pmu.total(profile, rows), expected)

    def test_strict_group(self):
        gnr = pmu.load_profile(platform="gnr")
        zen5 = pmu.load_profile(platform="zen5")
        self.assertTrue(gnr.selector("1").startswith("{cpu/config=0x08a4,"))
        self.assertTrue(gnr.selector("1").endswith("}:uD"))
        self.assertIn(
            "config=0xdf43,name=custom.ls_dmnd_fills_from_sys.all.umask_df",
            zen5.selector("6"),
        )
        data = perf_text(gnr, "4", {"l2_rqsts.rfo_miss": 0})
        self.assertEqual(pmu.parse_stat(gnr, "4", data)[3][1], 0)
        # Rounded 100% does not establish time_running == time_enabled.
        for bad in [
            data.replace("100000 100000", "100001 100000", 1),
            data.replace("100.00", "98.50", 1),
            data.replace("10,,", "<not counted>,,", 1),
            "\n".join(data.splitlines()[:-1]),
            data + data,
            data.replace("100000", "0"),
        ]:
            with self.assertRaises(ValueError):
                pmu.parse_stat(gnr, "4", bad)

    def test_neoverse_profiles(self):
        reference = pmu.load_profile(platform="gnr")
        keys = list(reference.metrics(counts(reference)))
        for platform, correction, expected in [
            ("v2", "br_mis_pred", (0.23, 0.19, 0.205, 0.375)),
            ("v3", "stall_frontend_flush", (0.18, 0.20, 0.17, 0.45)),
        ]:
            with self.subTest(platform=platform):
                profile = pmu.load_profile(platform=platform)
                self.assertTrue(profile.selector("1").startswith("{r08/name=inst_retired/,"))
                self.assertNotIn("stall_slot", profile.groups["1"])
                data = counts(profile)
                data.update({
                    ("1", "stall_slot_frontend"): 200, ("1", "stall_slot_backend"): 200,
                    ("1", "op_retired"): 75, ("1", correction): 2,
                    ("2", "br_mis_pred_retired"): 5, ("2", "inst_retired"): 2000,
                    ("3", "inst_retired"): 4000, ("3", "l1i_tlb_refill"): 8,
                    ("4", "inst_retired"): 8000, ("4", "l1d_tlb_refill"): 40,
                    ("5", "inst_retired"): 5000, ("5", "ll_cache_miss_rd"): 20,
                })
                m = profile.metrics(data)
                self.assertEqual(list(m), keys)
                for key, value in zip(keys[3:7], expected):
                    self.assertAlmostEqual(m[key], value)
                self.assertTrue(all(m[key] is None for key in keys[7:15]))
                self.assertEqual(m["branch_miss_ratio"], 0.05)
                self.assertEqual(m["branch_mpki"], 2.5)
                self.assertEqual(m["l1_itlb_mpki"], 2)
                self.assertEqual(m["l1_dtlb_mpki"], 5)
                self.assertEqual(m["l3_mpki"], 4)
                data["1", "op_spec"] = 0
                self.assertIsNone(profile.metrics(data)["bad_speculation"])
                self.assertIsNone(profile.metrics(data)["retiring"])

    def test_neoverse_tlb_events_and_offline_summary(self):
        for platform, code_i, code_d in [("v2", "r35", "r34"), ("v3", "r813d", "r813c")]:
            profile = pmu.load_profile(platform=platform)
            itlb = "itlb_walk_rd" if platform == "v3" else "itlb_walk"
            dtlb = "dtlb_walk_rw" if platform == "v3" else "dtlb_walk"
            self.assertEqual(profile.groups["3"][itlb], code_i)
            self.assertEqual(profile.groups["4"][dtlb], code_d)
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp)
                for i in (1, 2):
                    item = path / f"case_{i}.pmu"
                    item.mkdir()
                    meta = dict(**profile.identity, groups=profile.groups, repeat=1)
                    (item / "result.json").write_text(json.dumps(meta))
                    pmu.write_csv(item / "raw.csv", raw_rows(profile, {
                        ("3", itlb): 2, ("4", dtlb): 1, ("4", "inst_retired"): i * 1000,
                    }))
                with patch.object(pmu, "platform_id", side_effect=AssertionError):
                    adapter.report(path, quiet=True)
                with (path / "summary/benchmark_metrics.csv").open() as stream:
                    row, = csv.DictReader(stream)
                self.assertEqual(row["platform"], platform)
                self.assertEqual(row["tma_core_bound"], "")
                self.assertEqual(float(row["itlb_walk_ratio"]), 0.2)
                self.assertAlmostEqual(float(row["dtlb_walk_mpki"]), 2 / 3)

    def test_gnr_group_denominators(self):
        profile = pmu.load_profile(platform="gnr")
        data = counts(profile)
        data.update({
            ("1", "topdown.slots_p"): 400, ("1", "topdown.backend_bound_slots"): 120,
            ("1", "uops_retired.slots"): 160,
            ("2", "topdown.slots_p"): 200, ("2", "topdown.memory_bound_slots"): 20,
            ("4", "l2_rqsts.all_demand_data_rd"): 6, ("4", "l2_rqsts.all_rfo"): 4,
            ("4", "l2_rqsts.demand_data_rd_miss"): 2, ("4", "l2_rqsts.rfo_miss"): 3,
            ("4", "inst_retired.any_p"): 2000, ("4", "uops_retired.slots"): 70,
            ("4", "topdown.slots_p"): 200, ("4", "uops_retired.heavy"): 10,
            ("5", "mem_inst_retired.any"): 400, ("3", "mem_inst_retired.any"): 800,
            ("5", "inst_retired.any_p"): 2000, ("3", "inst_retired.any_p"): 4000,
        })
        metrics = profile.metrics(data)
        self.assertEqual(len(metrics), 33)
        self.assertAlmostEqual(metrics["l1d_miss_ratio"], (10 / 2000) / (800 / 4000))
        self.assertEqual(metrics["l1d_mpki"], 5)
        self.assertEqual(metrics["l2_miss_ratio"], 0.5)
        self.assertAlmostEqual(metrics["tma_core_bound"], 0.20)
        self.assertAlmostEqual(metrics["tma_light_operations"], 0.35)
        self.assertEqual(metrics["tma_heavy_operations"], 0.05)
        self.assertAlmostEqual(metrics["l1_dtlb_miss_ratio"], 0.75)
        self.assertAlmostEqual(metrics["l1_dtlb_mpki"], 150)
        self.assertIsNone(metrics["l1i_miss_ratio"])
        self.assertIsNone(metrics["itlb_walk_ratio"])
        self.assertIsNone(metrics["l1_itlb_miss_ratio"])
        data["3", "mem_inst_retired.any"] = 0
        self.assertIsNone(profile.metrics(data)["l1d_miss_ratio"])
        self.assertEqual(profile.metrics(data)["l1d_mpki"], 5)

    def test_gnr_residuals_handle_noise_and_missing_denominators(self):
        profile = pmu.load_profile(platform="gnr")
        data = counts(profile)
        data["1", "topdown.slots_p"] = 200
        metrics = profile.metrics(data)
        self.assertEqual(metrics["tma_core_bound"], 0)
        self.assertEqual(metrics["tma_light_operations"], 0)
        for group in ("1", "2", "4"):
            invalid = data.copy()
            invalid[group, "topdown.slots_p"] = 0
            metrics = profile.metrics(invalid)
            if group in ("1", "2"):
                self.assertIsNone(metrics["tma_core_bound"])
            if group in ("1", "4"):
                self.assertIsNone(metrics["tma_light_operations"])

    def test_zen5_topdown_uses_first_group_and_local_split_ratios(self):
        profile = pmu.load_profile(platform="zen5")
        data = counts(profile)
        data.update({
            ("1", "de_no_dispatch_per_slot.no_ops_from_frontend"): 160,
            ("1", "de_no_dispatch_per_slot.backend_stalls"): 320,
            ("1", "de_src_op_disp.all"): 320,
            ("1", "ex_ret_ops"): 200,
            ("2", "de_no_dispatch_per_slot.no_ops_from_frontend"): 400,
            ("2", "custom.de_no_dispatch_per_slot.no_ops_from_frontend.cmask8"): 20,
            ("2", "ex_no_retire.load_not_complete"): 25,
            ("3", "ex_ret_brn_misp"): 30, ("3", "bp_redirects.resync"): 10,
            ("3", "ex_ret_instr"): 2000, ("3", "ex_ret_ucode_ops"): 8,
        })
        metrics = profile.metrics(data)
        for parent, first, second, share, part in [
            ("frontend_bound", "fetch_latency", "fetch_bandwidth", 0.20, 0.08),
            ("backend_bound", "memory_bound", "core_bound", 0.40, 0.10),
            ("bad_speculation", "branch_mispredicts", "machine_clears", 0.15, 0.1125),
            ("retiring", "heavy_operations", "light_operations", 0.25, 0.01),
        ]:
            self.assertAlmostEqual(metrics[parent], share)
            self.assertAlmostEqual(metrics["tma_" + first], part)
            self.assertAlmostEqual(metrics["tma_" + second], share - part)
        self.assertEqual(metrics["branch_mpki"], 15)
        self.assertEqual(metrics["branch_miss_ratio"], 0.3)
        data["2", "de_no_dispatch_per_slot.no_ops_from_frontend"] = 0
        self.assertIsNone(profile.metrics(data)["tma_fetch_latency"])
        self.assertIsNone(profile.metrics(data)["tma_fetch_bandwidth"])

    def test_zen5_sources(self):
        profile = pmu.load_profile(platform="zen5")
        data = counts(profile)
        data.update({
            ("2", "ls_not_halted_cyc"): 200, ("3", "ls_not_halted_cyc"): 400,
            ("6", "ls_dispatch.all"): 450, ("6", "ls_pref_instr_disp.all"): 50,
            ("7", "custom.ls_dmnd_fills_from_sys.all.umask_df"): 110,
            ("7", "ls_dmnd_fills_from_sys.local_l2"): 50,
            ("7", "ls_dmnd_fills_from_sys.local_ccx"): 45,
            ("8", "l2_cache_req_stat.ls_rd_blk_c"): 4,
            ("8", "ls_dispatch.all"): 200,
        })
        metrics = profile.metrics(data)
        self.assertEqual(len(metrics), 33)
        self.assertAlmostEqual(metrics["tma_light_operations"], 100 / 800 - 100 / 3200)
        self.assertAlmostEqual(metrics["l1d_miss_ratio"], 0.25)
        self.assertAlmostEqual(metrics["l3_miss_ratio"], 0.25)
        self.assertAlmostEqual(metrics["l2_miss_ratio"], 0.04)
        self.assertAlmostEqual(metrics["l1_dtlb_miss_ratio"], 100 / 450)
        self.assertAlmostEqual(metrics["dtlb_walk_ratio"], 0.5)
        data["6", "ls_pref_instr_disp.all"] = 450
        data["3", "ls_not_halted_cyc"] = 0
        self.assertIsNone(profile.metrics(data)["l1d_miss_ratio"])
        self.assertIsNone(profile.metrics(data)["tma_light_operations"])

    def test_builder_preserves_streams_and_argv(self):
        ctx = runspec.CommandContext("prog", ["a b", "x;y"], "in", "out", "err",
                                     "/tmp/a b", "/tmp", "505.mcf_r", 2, "2017", "test",
                                     "base", "local", 1, append_stderr=True)
        command = runspec.Command(adapter.build(ctx))
        self.assertEqual(command.argv[-3:], ctx.argv)
        self.assertIn("/tmp/a b.pmu", command.argv)
        self.assertIn("--append-stderr", command.argv)
        self.assertTrue({"--stdin=in", "--stdout=out", "--stderr=err"} <= set(command.argv))
        self.assertIsNone(command.stdin)
        self.assertIsNone(command.stdout)
        self.assertIsNone(command.stderr)
        self.assertNotIn("--benchmark", command.argv)
        self.assertNotIn("--index", command.argv)
        self.assertNotIn("--iteration", command.argv)

    def test_executable_script_outside_repo(self):
        script = Path(worker.__file__).resolve()
        with tempfile.TemporaryDirectory(prefix="pmu cwd ") as cwd:
            for invocation in ([str(script)], [sys.executable, str(script)]):
                proc = subprocess.run([*invocation, "--help"], cwd=cwd,
                                      capture_output=True, text=True, timeout=10)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("--profile", proc.stdout)
                self.assertIn("--report", proc.stdout)

    def test_callback_and_inline_redirection(self):
        calc = """[
            "collect_pmu.py", "--quiet", "--output", log + ".pmu",
            opt("--stdin", stdin), opt("--stdout", stdout), opt("--stderr", stderr),
            "--append-stdout" if append_stdout else None,
            "--append-stderr" if append_stderr else None,
            "--", *argv
        ]"""
        inline = runspec._load_builder(calc, None)
        builder = runspec._load_builder(None, worker.__file__)
        short = runspec._load_builder('__import__("pmu").build(ctx)', None)
        for stdin in [None, "-a file"]:
            ctx = runspec.CommandContext("tool", ["a b", "|"], stdin, "x", "y",
                                         "/tmp/log 1", "/tmp", "example", 1,
                                         "2017", "test", "base", "local", 1,
                                         append_stdout=True, append_stderr=True)
            self.assertEqual(builder(ctx), short(ctx))
            self.assertEqual(Path(builder(ctx)[1]), Path(worker.__file__).resolve())
            self.assertEqual(runspec.Command(inline(ctx)).argv[1:], builder(ctx)[2:])

    def test_generic_and_profile_files(self):
        p = pmu.load_profile(platform="generic")
        self.assertEqual(p.selector("core"), "{cycles,instructions,branches,branch-misses}:uD")
        rows = [dict(group="core", event=name, count=str(v))
                for name, v in zip(p.groups["core"], [50, 100, 20, 1])]
        summed, m = pmu.summarize(p, rows + rows)
        self.assertEqual(summed[0]["count"], 100)
        self.assertEqual(m, {
            "instructions": 200,
            "cycles": 100,
            "ipc": 2,
            "branch_miss_ratio": 0.05,
            "branch_mpki": 10,
        })
        with self.assertRaises(ValueError):
            pmu.summarize(p, rows[:-1])
        with self.assertRaises(ValueError):
            pmu.summarize(p, [*rows, dict(rows[0], platform="gnr")])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "example.py"
            path.write_text("from pmu import Profile\n"
                            "PROFILE = Profile('one', {'a': ['cycles']}, "
                            "lambda d: {'ticks': d['a', 'cycles']})\n")
            custom = pmu.load_profile(path, platform="generic")
            self.assertEqual(custom.metrics({("a", "cycles"): 42}), {"ticks": 42})
            with self.assertRaises(ValueError):
                pmu.load_profile(platform="generic", recorded=str(path))
        with self.assertRaises(ValueError):
            pmu.Profile("bad", {"../escape": ["cycles"]}, lambda d: {})

    def test_reopen_and_append(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "in"
            source.write_bytes(b"abc")
            p = pmu.load_profile(platform="generic")
            out, err = root / "out", root / "err"
            out.write_bytes(b"old")
            err.write_bytes(b"old")
            log = root / "stat"
            log.write_text(perf_text(p, "core"))
            with self.assertRaises(ValueError):
                worker.Streams(source, source, err)

            def fake_perf(argv, *, stdin, stdout, stderr, env):
                self.assertEqual(stdin.read(), b"abc")
                stderr.write(b"Using CPUID x\ncycles -> cpu/cycles/\n")
                stderr.write(b"Control descriptor is not initialized\n")
                if stdout != worker.subprocess.DEVNULL:
                    stdout.write(b"output")
                stderr.write(b"error")
                return worker.subprocess.CompletedProcess(argv, 0)

            with patch.object(worker.subprocess, "run", fake_perf), \
                    patch.object(worker, "workload_status", return_value=0):
                streams = worker.Streams(source, out, err, append_stderr=True)
                for emit in [False, False, True]:
                    worker.measure(p, "perf", ["cmd"], "core", log, streams, emit)
                self.assertEqual(out.read_bytes(), b"output")
                self.assertEqual(err.read_bytes(), b"olderror")
                streams = worker.Streams(source, out, out, True, True)
                worker.measure(p, "perf", ["cmd"], "core", log, streams, True)
                self.assertEqual(out.read_bytes(), b"outputoutputerror")

    def test_runspec_manifest_provides_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "copied"
            root.mkdir()
            info = {"log_dir": "/elsewhere", "iterations": [
                {"iteration": 2, "benchmarks": [
                    {"name": "case", "exit_code": 0, "logs": [
                        "/elsewhere/run_002/unusual_a", "/elsewhere/run_002/unusual_b"
                    ]}
                ]}
            ]}
            Path(str(root) + ".json").write_text(json.dumps(info))
            self.assertEqual(list(adapter.task_logs(root)), [
                (root / "run_002/unusual_a.pmu", ("case", 2, 1)),
                (root / "run_002/unusual_b.pmu", ("case", 2, 2)),
            ])

    def test_iteration_manifest_detects_missing_command_without_suite_json(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / "run_002"
            item = run / "case_1.pmu"
            item.mkdir(parents=True)
            profile = pmu.load_profile(platform="generic")
            meta = dict(**profile.identity, groups=profile.groups, repeat=1)
            (item / "result.json").write_text(json.dumps(meta))
            pmu.write_csv(item / "raw.csv", raw_rows(profile))
            info = dict(log_dir="/original", iteration=2, benchmarks=[
                dict(name="case", exit_code=0, logs=["/original/case_1", "/original/case_2"])
            ])
            (run / "result.json").write_text(json.dumps(info))
            with self.assertRaisesRegex(FileNotFoundError, "case_2"):
                adapter.report(root, quiet=True)
            self.assertFalse((root / "summary").exists())

    def test_incomplete_samples_cannot_compensate_for_each_other(self):
        profile = pmu.load_profile(platform="generic")
        rows = [
            dict(group="core", event=name, count=10)
            for name in profile.groups["core"]
        ]
        # The old union-of-keys check silently doubled IPC when cycles was missing.
        with self.assertRaisesRegex(ValueError, "unequal"):
            pmu.summarize(profile, rows + rows[1:])
        for field in ("index", "iteration", "sample"):
            with self.subTest(field=field):
                partial = [dict(row, **{field: 1 + i % 2}) for i, row in enumerate(rows)]
                with self.assertRaisesRegex(ValueError, "missing counter"):
                    pmu.summarize(profile, partial)

    def test_unordered_groups(self):
        with self.assertRaisesRegex(ValueError, "ordered"):
            pmu.Profile("demo", {"group": {"cycles", "instructions"}}, dict)

    def test_collection_and_reports_omit_cpu(self):
        profile = pmu.load_profile(platform="generic")
        counters = pmu.parse_stat(profile, "core", perf_text(profile, "core"))
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "task"
            with patch.object(worker, "measure", return_value=counters), \
                    patch.object(worker, "adopt_unwaited_children"):
                args = ["--platform", "generic", "-q", "-o", str(dest), "--", "unused"]
                self.assertEqual(worker.main(args), 0)
            self.assertNotIn("cpu", json.loads((dest / "result.json").read_text()))
            # No perf files were created by the mocked collector.
            (dest / "metrics.csv").unlink()
            adapter.report(dest, quiet=True)
            self.assertTrue((dest / "summary/raw.csv").is_file())
            for file in dest.rglob("*.csv"):
                with file.open() as stream:
                    self.assertNotIn("cpu", next(csv.reader(stream)))

    def test_missing_metrics_are_empty_in_csv_and_null_in_json(self):
        profile = pmu.load_profile("branch", platform="v2")
        values = {"br_retired": 0, "br_mis_pred_retired": 0}
        counters = pmu.parse_stat(profile, "1", perf_text(profile, "1", values))
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "task"
            output = io.StringIO()
            with patch.object(worker, "measure", return_value=counters), \
                    patch.object(worker, "adopt_unwaited_children"), \
                    contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                args = ["--platform", "v2", "--profile", "branch", "-o", str(dest), "--", "prog"]
                self.assertEqual(worker.main(args), 0)
            metrics = json.loads((dest / "result.json").read_text())["metrics"]
            self.assertIsNone(metrics["branch_miss_ratio"])
            self.assertEqual(metrics["branch_mpki"], 0)
            adapter.report(dest, quiet=True)
            for path in [dest / "metrics.csv", dest / "summary/metrics.csv",
                         dest / "summary/benchmark_metrics.csv"]:
                row, = csv.DictReader(io.StringIO(path.read_text()))
                self.assertEqual(row["branch_miss_ratio"], "")
                self.assertEqual(row["branch_misses"], "0")
                self.assertEqual(row["branch_mpki"], "0.0")
            self.assertEqual(output.getvalue(), (dest / "metrics.csv").read_text())

    def test_report_quiet_preserves_csv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            profile = pmu.load_profile(platform="generic")
            item = root / "example_1.pmu"
            item.mkdir()
            meta = dict(**profile.identity, groups=profile.groups, repeat=1)
            (item / "result.json").write_text(json.dumps(meta))
            pmu.write_csv(item / "raw.csv", raw_rows(profile))
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(worker.main(["--quiet", "--report", temp]), 0)
            self.assertEqual(out.getvalue(), "")
            self.assertEqual(err.getvalue(), "")
            with (root / "summary/benchmark_metrics.csv").open() as f:
                self.assertEqual(float(next(csv.DictReader(f))["ipc"]), 1.0)
            with (root / "summary/raw.csv").open() as f:
                self.assertNotIn("cpu", next(csv.reader(f)))

    def test_report_only_uses_raw_csv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            item = root / "case_1.pmu"
            item.mkdir()
            p = pmu.load_profile(platform="generic")
            meta = dict(**p.identity, groups=p.groups, repeat=1, metrics={"ipc": 9})
            (item / "result.json").write_text(json.dumps(meta))
            (item / "metrics.csv").write_text("ipc\n8\n")
            (item / "001-core.perf").write_text(perf_text(p, "core", {"instructions": 70}))
            with self.assertRaisesRegex(FileNotFoundError, "raw.csv"):
                adapter.report(root, quiet=True)
            rows = raw_rows(p, {("core", "instructions"): 30})
            pmu.write_csv(item / "raw.csv", rows[::-1])
            with patch.object(pmu, "parse_stat", side_effect=AssertionError("perf read")):
                adapter.report(root, quiet=True)
            with (root / "summary/benchmark_metrics.csv").open() as stream:
                self.assertEqual(float(next(csv.DictReader(stream))["ipc"]), 3)
            with self.assertRaisesRegex(ValueError, "overwrite"):
                adapter.report(root, item, quiet=True)

    def test_bad_csv_is_not_replaced_by_perf(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            item = root / "case_1.pmu"
            item.mkdir()
            p = pmu.load_profile(platform="generic")
            meta = dict(**p.identity, groups=p.groups, repeat=2)
            (item / "result.json").write_text(json.dumps(meta))
            for n in (1, 2):
                (item / f"{n:03d}-core.perf").write_text(perf_text(p, "core"))
            rows = raw_rows(p, repeat=2)
            for key, bad in [
                ("missing sample", rows[:4]),
                ("duplicate", rows + [rows[1]]),
                ("extra sample", rows + [dict(rows[1], sample=3)]),
                ("wrong platform", [dict(rows[0], platform="zen5"), *rows[1:]]),
                ("wrong profile", [dict(rows[0], profile="branch"), *rows[1:]]),
                ("wrong code", [dict(rows[0], raw="rffff"), *rows[1:]]),
                ("multiplexed", [dict(rows[0], running_ns=999), *rows[1:]]),
                ("invalid count", [dict(rows[0], count="n.a."), *rows[1:]]),
                ("empty count", [dict(rows[0], count=""), *rows[1:]]),
                ("zero group", [dict(r, count=0) for r in rows]),
            ]:
                with self.subTest(reason=key):
                    pmu.write_csv(item / "raw.csv", bad)
                    with self.assertRaisesRegex(ValueError, "raw.csv"):
                        adapter.report(root, quiet=True)
                    self.assertFalse((root / "summary").exists())

    def test_perf_reports_success_without_waiting(self):
        for perf_rc, wait_status, expected in [(0, 17 << 8, 17), (0, 9, -9), (1, 0, 1)]:
            exits = [(42, wait_status), ChildProcessError]
            with patch.object(worker.os, "waitpid", side_effect=exits):
                self.assertEqual(worker.workload_status(perf_rc), expected)

    def test_replay_and_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "task"
            seen = []

            def measure(profile, perf, argv, group, path, streams, emit):
                seen.append((group, streams.stdin.read_bytes(), emit))
                if group == "3":
                    raise ValueError("missing perf data")
                return pmu.parse_stat(profile, group, perf_text(profile, group))

            with patch.object(worker, "measure", measure), \
                    patch.object(worker, "adopt_unwaited_children"), \
                    patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"payload"))), \
                    contextlib.redirect_stderr(io.StringIO()):
                argv = ["--platform", "gnr", "--stdin", "-", "-o", str(output), "--", "unused"]
                rc = worker.main(argv)
            self.assertNotEqual(rc, 0)
            self.assertEqual(seen, [(g, b"payload", False) for g in ("1", "2", "3")])
            self.assertFalse((output / "result.json").exists())

    def test_summary_sums_by_group_before_division(self):
        profile = pmu.load_profile(platform="zen5")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for index, (ins, cycles) in enumerate([(100, 50), (300, 300)], 1):
                item = root / f"task_{index}.pmu"
                item.mkdir()
                meta = dict(**profile.identity, groups=profile.groups, repeat=1)
                (item / "result.json").write_text(json.dumps(meta))
                data = raw_rows(profile, {
                    ("1", "ex_ret_instr"): ins,
                    ("1", "ls_not_halted_cyc"): cycles,
                })
                pmu.write_csv(item / "raw.csv", [dict(row, group_ipc=99) for row in data])
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(io.StringIO()):
                adapter.report(root, None)
            rows = list(csv.DictReader(io.StringIO(stream.getvalue())))
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["instructions"], rows[0]["cycles"]), ("400", "350"))
            self.assertAlmostEqual(float(rows[0]["ipc"]), 400 / 350)
            with (root / "summary/metrics.csv").open() as f:
                commands = list(csv.DictReader(f))
            self.assertEqual(
                [(r["instructions"], r["cycles"]) for r in commands],
                [("100", "50"), ("300", "300")],
            )
            with (root / "summary/benchmark_raw.csv").open() as f:
                raw = list(csv.DictReader(f))
                self.assertEqual(len(raw), 45)
                ipc = {row["group"]: float(row["group_ipc"]) for row in raw if row["group_ipc"]}
                self.assertEqual(len(ipc), 8)
                self.assertAlmostEqual(ipc["1"], 400 / 350)
                self.assertEqual(ipc["3"], 1)
            with (root / "summary/raw.csv").open() as f:
                ipc = [float(r["group_ipc"]) for r in csv.DictReader(f)
                       if r["group"] == "1" and r["group_ipc"]]
                self.assertEqual(ipc, [2, 1])
            (item / "raw.csv").unlink()
            with self.assertRaises(FileNotFoundError):
                adapter.report(root, None)


if __name__ == "__main__":
    unittest.main()
