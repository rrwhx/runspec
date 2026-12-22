"""Built-in PMU profiles. Group order controls scheduling, not metric formulas."""

from . import Profile, execution_metrics, ratio


_CPU_MODELS = {
    ("AuthenticAMD", "26", "2"): "zen5",
    ("GenuineIntel", "6", "173"): "gnr",
}


def platform_id(cpuinfo):
    first_cpu = cpuinfo.split("\n\n", 1)[0]
    fields = {}
    for line in first_cpu.splitlines():
        key, separator, value = line.partition(":")
        if separator:
            fields[key.strip()] = value.strip()
    signature = (fields.get("vendor_id"), fields.get("cpu family"), fields.get("model"))
    return _CPU_MODELS.get(signature, "generic")


def _miss_metrics(key, misses, accesses, instructions, *, rate_name=None):
    """An unavailable access count still allows MPKI to be reported."""
    return {
        rate_name or f"{key}_miss_ratio": None if accesses is None else ratio(misses, accesses),
        f"{key}_mpki": ratio(1000 * misses, instructions),
    }


# Each pass measures instructions and cycles. Numeric suffixes denote the
# execution supplying a denominator. Normalize before combining passes.
ZEN5_GROUPS = {
    "1": {
        "ex_ret_instr": "r00c0",
        "ls_not_halted_cyc": "r0076",
        "de_no_dispatch_per_slot.no_ops_from_frontend": "r1000001a0",
        "custom.de_no_dispatch_per_slot.no_ops_from_frontend.cmask8": "r1080001a0",
        "ex_ret_brn": "r00c2",
        "ex_ret_brn_misp": "r00c3",
    },
    "2": {
        "ex_ret_instr": "r00c0",
        "ls_not_halted_cyc": "r0076",
        "de_src_op_disp.all": "r07aa",
        "ex_ret_ops": "r00c1",
        "ex_ret_brn_misp": "r00c3",
        "bp_redirects.resync": "r019f",
    },
    "3": {
        "ex_ret_instr": "r00c0",
        "ls_not_halted_cyc": "r0076",
        "de_no_dispatch_per_slot.backend_stalls": "r100001ea0",
        "ex_no_retire.load_not_complete": "ra2d6",
        "ex_no_retire.not_complete": "r02d6",
        "ex_ret_ucode_ops": "r1000000c2",
    },
    "4": {
        "ex_ret_instr": "r00c0",
        "ls_not_halted_cyc": "r0076",
        "ic_cache_fill_l2": "r0082",
        "ic_cache_fill_sys": "r0083",
        "ic_tag_hit_miss.all_instruction_cache_accesses": "r100001f8e",
    },
    "5": {
        "ex_ret_instr": "r00c0",
        "ls_not_halted_cyc": "r0076",
        "bp_l1_tlb_fetch_hit.all": "r0794",
        "bp_l1_tlb_miss_l2_tlb_hit": "r0084",
        "bp_l1_tlb_miss_l2_tlb_miss.all": "r0f85",
    },
    "6": {
        "ex_ret_instr": "r00c0",
        "ls_not_halted_cyc": "r0076",
        "ls_dispatch.all": "r0729",
        "ls_pref_instr_disp.all": "r074b",
        "custom.ls_dmnd_fills_from_sys.all.umask_df": "rdf43",
        "ls_l1_d_tlb_miss.all": "rff45",
    },
    "7": {
        "ex_ret_instr": "r00c0",
        "ls_not_halted_cyc": "r0076",
        "custom.ls_dmnd_fills_from_sys.all.umask_df": "rdf43",
        "ls_dmnd_fills_from_sys.local_l2": "r0143",
        "ls_dmnd_fills_from_sys.local_ccx": "r0243",
    },
    "8": {
        "ex_ret_instr": "r00c0",
        "ls_not_halted_cyc": "r0076",
        "l2_cache_req_stat.ls_rd_blk_c": "r0864",
        "l2_cache_req_stat.dc_access_in_l2": "rf864",
        "ls_dispatch.all": "r0729",
        "ls_l1_d_tlb_miss.all_l2_miss": "rf045",
    },
}


def zen5_metrics(counts):
    slots_1 = 8 * counts["1", "ls_not_halted_cyc"]
    frontend = counts["1", "de_no_dispatch_per_slot.no_ops_from_frontend"]
    latency = 8 * counts["1", "custom.de_no_dispatch_per_slot.no_ops_from_frontend.cmask8"]

    slots_2 = 8 * counts["2", "ls_not_halted_cyc"]
    retired = counts["2", "ex_ret_ops"]
    wasted = counts["2", "de_src_op_disp.all"] - retired
    mispredicted = counts["2", "ex_ret_brn_misp"]
    redirects = counts["2", "bp_redirects.resync"]
    recovery_events = mispredicted + redirects

    slots_3 = 8 * counts["3", "ls_not_halted_cyc"]
    backend = counts["3", "de_no_dispatch_per_slot.backend_stalls"]
    waiting_load = counts["3", "ex_no_retire.load_not_complete"]
    stalled = counts["3", "ex_no_retire.not_complete"]
    retiring = ratio(retired, slots_2)
    heavy = ratio(counts["3", "ex_ret_ucode_ops"], slots_3)
    light = retiring - heavy if retiring is not None and heavy is not None else None

    icache_fills = counts["4", "ic_cache_fill_l2"] + counts["4", "ic_cache_fill_sys"]
    icache_accesses = counts["4", "ic_tag_hit_miss.all_instruction_cache_accesses"]
    instructions_5 = counts["5", "ex_ret_instr"]
    itlb_walks = counts["5", "bp_l1_tlb_miss_l2_tlb_miss.all"]
    itlb_misses = counts["5", "bp_l1_tlb_miss_l2_tlb_hit"] + itlb_walks
    itlb_accesses = counts["5", "bp_l1_tlb_fetch_hit.all"] + itlb_misses

    instructions_6 = counts["6", "ex_ret_instr"]
    demand_accesses = counts["6", "ls_dispatch.all"] - counts["6", "ls_pref_instr_disp.all"]
    demand_fills = counts["6", "custom.ls_dmnd_fills_from_sys.all.umask_df"]
    dtlb_misses = counts["6", "ls_l1_d_tlb_miss.all"]

    # Group 7 repeats the total alongside its local sources.
    fills_7 = counts["7", "custom.ls_dmnd_fills_from_sys.all.umask_df"]
    beyond_l2 = fills_7 - counts["7", "ls_dmnd_fills_from_sys.local_l2"]
    outside_ccx = beyond_l2 - counts["7", "ls_dmnd_fills_from_sys.local_ccx"]

    instructions_8 = counts["8", "ex_ret_instr"]
    l2_misses = counts["8", "l2_cache_req_stat.ls_rd_blk_c"]
    l2_accesses = counts["8", "l2_cache_req_stat.dc_access_in_l2"]
    dtlb_walks = counts["8", "ls_l1_d_tlb_miss.all_l2_miss"]

    return {
        **execution_metrics(counts["1", "ex_ret_instr"], counts["1", "ls_not_halted_cyc"]),
        "frontend_bound": ratio(frontend, slots_1),
        "backend_bound": ratio(backend, slots_3),
        "bad_speculation": ratio(wasted, slots_2),
        "retiring": retiring,
        "tma_fetch_latency": ratio(latency, slots_1),
        "tma_fetch_bandwidth": ratio(frontend - latency, slots_1),
        "tma_core_bound": ratio(backend * (stalled - waiting_load), slots_3 * stalled),
        "tma_memory_bound": ratio(backend * waiting_load, slots_3 * stalled),
        "tma_branch_mispredicts": ratio(wasted * mispredicted, slots_2 * recovery_events),
        "tma_machine_clears": ratio(wasted * redirects, slots_2 * recovery_events),
        "tma_light_operations": light,
        "tma_heavy_operations": heavy,
        **_miss_metrics(
            "branch", counts["1", "ex_ret_brn_misp"], counts["1", "ex_ret_brn"],
            counts["1", "ex_ret_instr"], rate_name="branch_mispredict_rate",
        ),
        **_miss_metrics("l1i", icache_fills, icache_accesses, counts["4", "ex_ret_instr"]),
        **_miss_metrics("l1_itlb", itlb_misses, itlb_accesses, instructions_5),
        **_miss_metrics(
            "itlb_walk", itlb_walks, itlb_accesses, instructions_5, rate_name="itlb_walk_rate"
        ),
        **_miss_metrics("l1d", demand_fills, demand_accesses, instructions_6),
        **_miss_metrics("l1_dtlb", dtlb_misses, counts["6", "ls_dispatch.all"], instructions_6),
        **_miss_metrics(
            "dtlb_walk", dtlb_walks, counts["8", "ls_dispatch.all"], instructions_8,
            rate_name="dtlb_walk_rate",
        ),
        **_miss_metrics("l2", l2_misses, l2_accesses, instructions_8),
        **_miss_metrics(
            "l3", outside_ccx, beyond_l2 if outside_ccx >= 0 else None, counts["7", "ex_ret_instr"]
        ),
    }


# Granite Rapids: keep the PMC0-only event first and the other low-PMC
# events ahead of unrestricted events. The instruction counter uses fixed 0.
GNR_GROUPS = {
    "1": {
        "topdown.br_mispredict_slots": "r08a4",
        "topdown.slots_p": "r01a4",
        "topdown.backend_bound_slots": "r02a4",
        "uops_retired.slots": "r02c2",
        "idq_bubbles.core": "r019c",
        "int_misc.uop_dropping": "r10ad",
        "idq_bubbles.cycles_0_uops_deliv.core": "r0600019c",
        "cpu_clk_unhalted.thread_p": "r003c",
        "inst_retired.any_p": "r00c0",
    },
    "2": {
        "offcore_requests.demand_data_rd": "r0121",
        "offcore_requests.l3_miss_demand_data_rd": "r1021",
        "itlb_misses.stlb_hit": "r2011",
        "itlb_misses.walk_completed": "r0e11",
        "topdown.slots_p": "r01a4",
        "topdown.backend_bound_slots": "r02a4",
        "topdown.memory_bound_slots": "r10a4",
        "cpu_clk_unhalted.thread_p": "r003c",
        "inst_retired.any_p": "r00c0",
    },
    "3": {
        "l2_rqsts.all_code_rd": "re424",
        "dtlb_load_misses.stlb_hit": "r2012",
        "dtlb_store_misses.stlb_hit": "r2013",
        "mem_inst_retired.any": "r83d0",
        "br_inst_retired.all_branches": "r00c4",
        "br_misp_retired.all_branches": "r00c5",
        "cpu_clk_unhalted.thread_p": "r003c",
        "inst_retired.any_p": "r00c0",
    },
    "4": {
        "l2_rqsts.all_demand_data_rd": "re124",
        "l2_rqsts.all_rfo": "re224",
        "l2_rqsts.demand_data_rd_miss": "r2124",
        "l2_rqsts.rfo_miss": "r2224",
        "topdown.slots_p": "r01a4",
        "uops_retired.slots": "r02c2",
        "uops_retired.heavy": "r01c2",
        "cpu_clk_unhalted.thread_p": "r003c",
        "inst_retired.any_p": "r00c0",
    },
    "5": {
        "dtlb_load_misses.walk_completed": "r0e12",
        "dtlb_store_misses.walk_completed": "r0e13",
        "mem_inst_retired.any": "r83d0",
        "cpu_clk_unhalted.thread_p": "r003c",
        "inst_retired.any_p": "r00c0",
    },
}


def gnr_metrics(counts):
    slots_1 = counts["1", "topdown.slots_p"]
    branch_slots = counts["1", "topdown.br_mispredict_slots"]
    backend = counts["1", "topdown.backend_bound_slots"]
    retired = counts["1", "uops_retired.slots"]
    bubbles = counts["1", "idq_bubbles.core"]
    dropped = counts["1", "int_misc.uop_dropping"]
    empty_slots = 6 * counts["1", "idq_bubbles.cycles_0_uops_deliv.core"]
    wasted = max(0, slots_1 - (bubbles - dropped + backend + retired))

    slots_2 = counts["2", "topdown.slots_p"]
    memory = counts["2", "topdown.memory_bound_slots"]
    core = max(0, counts["2", "topdown.backend_bound_slots"] - memory)
    instructions_2 = counts["2", "inst_retired.any_p"]
    itlb_walks = counts["2", "itlb_misses.walk_completed"]
    itlb_misses = counts["2", "itlb_misses.stlb_hit"] + itlb_walks
    l3_misses = counts["2", "offcore_requests.l3_miss_demand_data_rd"]
    l3_accesses = counts["2", "offcore_requests.demand_data_rd"]

    instructions_3 = counts["3", "inst_retired.any_p"]
    mispredicted = counts["3", "br_misp_retired.all_branches"]
    branches = counts["3", "br_inst_retired.all_branches"]

    slots_4 = counts["4", "topdown.slots_p"]
    retired_4 = counts["4", "uops_retired.slots"]
    heavy = counts["4", "uops_retired.heavy"]
    instructions_4 = counts["4", "inst_retired.any_p"]
    l2_accesses = counts["4", "l2_rqsts.all_demand_data_rd"] + counts["4", "l2_rqsts.all_rfo"]
    l2_misses = counts["4", "l2_rqsts.demand_data_rd_miss"] + counts["4", "l2_rqsts.rfo_miss"]

    # Normalize L2 requests and retired memory instructions in their own runs.
    mem_ops_3 = counts["3", "mem_inst_retired.any"]
    l1d_per_ins = ratio(l2_accesses, instructions_4)
    mem_per_ins = ratio(mem_ops_3, instructions_3)
    l1d_ratio = l1d_per_ins / mem_per_ins if l1d_per_ins is not None and mem_per_ins else None

    hits = counts["3", "dtlb_load_misses.stlb_hit"] + counts["3", "dtlb_store_misses.stlb_hit"]
    walks = (
        counts["5", "dtlb_load_misses.walk_completed"]
        + counts["5", "dtlb_store_misses.walk_completed"]
    )
    mem_ops_5 = counts["5", "mem_inst_retired.any"]
    instructions_5 = counts["5", "inst_retired.any_p"]

    return {
        **execution_metrics(
            counts["1", "inst_retired.any_p"], counts["1", "cpu_clk_unhalted.thread_p"]
        ),
        "frontend_bound": ratio(bubbles - dropped, slots_1),
        "backend_bound": ratio(backend, slots_1),
        "bad_speculation": ratio(wasted, slots_1),
        "retiring": ratio(retired, slots_1),
        "tma_fetch_latency": ratio(empty_slots - dropped, slots_1),
        "tma_fetch_bandwidth": ratio(max(0, bubbles - empty_slots), slots_1),
        "tma_core_bound": ratio(core, slots_2),
        "tma_memory_bound": ratio(memory, slots_2),
        "tma_branch_mispredicts": ratio(branch_slots, slots_1),
        "tma_machine_clears": ratio(max(0, wasted - branch_slots), slots_1),
        "tma_light_operations": ratio(max(0, retired_4 - heavy), slots_4),
        "tma_heavy_operations": ratio(heavy, slots_4),
        **_miss_metrics(
            "branch", mispredicted, branches, instructions_3, rate_name="branch_mispredict_rate"
        ),
        **_miss_metrics("l1i", counts["3", "l2_rqsts.all_code_rd"], None, instructions_3),
        **_miss_metrics("l1_itlb", itlb_misses, None, instructions_2),
        **_miss_metrics("itlb_walk", itlb_walks, None, instructions_2, rate_name="itlb_walk_rate"),
        "l1d_miss_ratio": l1d_ratio,
        "l1d_mpki": ratio(1000 * l2_accesses, instructions_4),
        "l1_dtlb_miss_ratio": (
            walks / mem_ops_5 + hits / mem_ops_3
            if mem_ops_5 and mem_ops_3 else None
        ),
        "l1_dtlb_mpki": (
            1000 * (walks / instructions_5 + hits / instructions_3)
            if instructions_5 and instructions_3 else None
        ),
        **_miss_metrics("dtlb_walk", walks, mem_ops_5, instructions_5, rate_name="dtlb_walk_rate"),
        **_miss_metrics("l2", l2_misses, l2_accesses, instructions_4),
        **_miss_metrics("l3", l3_misses, l3_accesses, instructions_2),
    }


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


PROFILES = {
    "generic": Profile("generic", GENERIC_GROUPS, generic_metrics),
    "two_counters": Profile("two_counters", TWO_COUNTER_GROUPS, two_counter_metrics),
    "zen5": Profile(
        "zen5", ZEN5_GROUPS, zen5_metrics,
        ipc_events=("ex_ret_instr", "ls_not_halted_cyc"),
    ),
    "gnr": Profile(
        "gnr", GNR_GROUPS, gnr_metrics,
        ipc_events=("inst_retired.any_p", "cpu_clk_unhalted.thread_p"),
    ),
}
