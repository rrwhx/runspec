"""AMD Zen 5 event encodings and measurement profiles."""

from . import branch_metrics, execution_metrics, miss_metrics, ratio

INSTRUCTIONS = "ex_ret_instr"
CYCLES = "ls_not_halted_cyc"
BRANCHES = "ex_ret_brn"
MISPREDICTED = "ex_ret_brn_misp"

EVENTS = {
    INSTRUCTIONS: "r00c0",
    CYCLES: "r0076",
    "de_no_dispatch_per_slot.no_ops_from_frontend": "r1000001a0",
    "custom.de_no_dispatch_per_slot.no_ops_from_frontend.cmask8": "r1080001a0",
    BRANCHES: "r00c2",
    MISPREDICTED: "r00c3",
    "de_src_op_disp.all": "r07aa",
    "ex_ret_ops": "r00c1",
    "bp_redirects.resync": "r019f",
    "de_no_dispatch_per_slot.backend_stalls": "r100001ea0",
    "ex_no_retire.load_not_complete": "ra2d6",
    "ex_no_retire.not_complete": "r02d6",
    "ex_ret_ucode_ops": "r1000000c2",
    "ic_cache_fill_l2": "r0082",
    "ic_cache_fill_sys": "r0083",
    "ic_tag_hit_miss.all_instruction_cache_accesses": "r100001f8e",
    "bp_l1_tlb_fetch_hit.all": "r0794",
    "bp_l1_tlb_miss_l2_tlb_hit": "r0084",
    "bp_l1_tlb_miss_l2_tlb_miss.all": "r0f85",
    "ls_dispatch.all": "r0729",
    "ls_pref_instr_disp.all": "r074b",
    "custom.ls_dmnd_fills_from_sys.all.umask_df": "rdf43",
    "ls_l1_d_tlb_miss.all": "rff45",
    "ls_dmnd_fills_from_sys.local_l2": "r0143",
    "ls_dmnd_fills_from_sys.local_ccx": "r0243",
    "l2_cache_req_stat.ls_rd_blk_c": "r0864",
    "l2_cache_req_stat.dc_access_in_l2": "rf864",
    "ls_l1_d_tlb_miss.all_l2_miss": "rf045",
}

# Each pass measures instructions and cycles. Numeric suffixes denote the
# execution supplying a denominator. Normalize before combining passes.
DEFAULT_GROUPS = {
    "1": (
        INSTRUCTIONS, CYCLES,
        "de_no_dispatch_per_slot.no_ops_from_frontend",
        "custom.de_no_dispatch_per_slot.no_ops_from_frontend.cmask8",
        BRANCHES, MISPREDICTED,
    ),
    "2": (
        INSTRUCTIONS, CYCLES,
        "de_src_op_disp.all",
        "ex_ret_ops",
        MISPREDICTED,
        "bp_redirects.resync",
    ),
    "3": (
        INSTRUCTIONS, CYCLES,
        "de_no_dispatch_per_slot.backend_stalls",
        "ex_no_retire.load_not_complete",
        "ex_no_retire.not_complete",
        "ex_ret_ucode_ops",
    ),
    "4": (
        INSTRUCTIONS, CYCLES,
        "ic_cache_fill_l2",
        "ic_cache_fill_sys",
        "ic_tag_hit_miss.all_instruction_cache_accesses",
    ),
    "5": (
        INSTRUCTIONS, CYCLES,
        "bp_l1_tlb_fetch_hit.all",
        "bp_l1_tlb_miss_l2_tlb_hit",
        "bp_l1_tlb_miss_l2_tlb_miss.all",
    ),
    "6": (
        INSTRUCTIONS, CYCLES,
        "ls_dispatch.all",
        "ls_pref_instr_disp.all",
        "custom.ls_dmnd_fills_from_sys.all.umask_df",
        "ls_l1_d_tlb_miss.all",
    ),
    "7": (
        INSTRUCTIONS, CYCLES,
        "custom.ls_dmnd_fills_from_sys.all.umask_df",
        "ls_dmnd_fills_from_sys.local_l2",
        "ls_dmnd_fills_from_sys.local_ccx",
    ),
    "8": (
        INSTRUCTIONS, CYCLES,
        "l2_cache_req_stat.ls_rd_blk_c",
        "l2_cache_req_stat.dc_access_in_l2",
        "ls_dispatch.all",
        "ls_l1_d_tlb_miss.all_l2_miss",
    ),
}

BRANCH_GROUPS = {
    "1": (INSTRUCTIONS, CYCLES, BRANCHES, MISPREDICTED),
}


def default_metrics(counts):
    slots_1 = 8 * counts["1", CYCLES]
    frontend = counts["1", "de_no_dispatch_per_slot.no_ops_from_frontend"]
    latency = 8 * counts["1", "custom.de_no_dispatch_per_slot.no_ops_from_frontend.cmask8"]

    slots_2 = 8 * counts["2", CYCLES]
    retired = counts["2", "ex_ret_ops"]
    wasted = counts["2", "de_src_op_disp.all"] - retired
    mispredicted = counts["2", MISPREDICTED]
    redirects = counts["2", "bp_redirects.resync"]
    recovery_events = mispredicted + redirects

    slots_3 = 8 * counts["3", CYCLES]
    backend = counts["3", "de_no_dispatch_per_slot.backend_stalls"]
    waiting_load = counts["3", "ex_no_retire.load_not_complete"]
    stalled = counts["3", "ex_no_retire.not_complete"]
    retiring = ratio(retired, slots_2)
    heavy = ratio(counts["3", "ex_ret_ucode_ops"], slots_3)
    light = retiring - heavy if retiring is not None and heavy is not None else None

    icache_fills = counts["4", "ic_cache_fill_l2"] + counts["4", "ic_cache_fill_sys"]
    icache_accesses = counts["4", "ic_tag_hit_miss.all_instruction_cache_accesses"]
    instructions_5 = counts["5", INSTRUCTIONS]
    itlb_walks = counts["5", "bp_l1_tlb_miss_l2_tlb_miss.all"]
    itlb_misses = counts["5", "bp_l1_tlb_miss_l2_tlb_hit"] + itlb_walks
    itlb_accesses = counts["5", "bp_l1_tlb_fetch_hit.all"] + itlb_misses

    instructions_6 = counts["6", INSTRUCTIONS]
    demand_accesses = counts["6", "ls_dispatch.all"] - counts["6", "ls_pref_instr_disp.all"]
    demand_fills = counts["6", "custom.ls_dmnd_fills_from_sys.all.umask_df"]
    dtlb_misses = counts["6", "ls_l1_d_tlb_miss.all"]

    # Group 7 repeats the total alongside its local sources.
    fills_7 = counts["7", "custom.ls_dmnd_fills_from_sys.all.umask_df"]
    beyond_l2 = fills_7 - counts["7", "ls_dmnd_fills_from_sys.local_l2"]
    outside_ccx = beyond_l2 - counts["7", "ls_dmnd_fills_from_sys.local_ccx"]

    instructions_8 = counts["8", INSTRUCTIONS]
    l2_misses = counts["8", "l2_cache_req_stat.ls_rd_blk_c"]
    l2_accesses = counts["8", "l2_cache_req_stat.dc_access_in_l2"]
    dtlb_walks = counts["8", "ls_l1_d_tlb_miss.all_l2_miss"]

    return {
        **execution_metrics(counts["1", INSTRUCTIONS], counts["1", CYCLES]),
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
        **miss_metrics(
            "branch", counts["1", MISPREDICTED], counts["1", BRANCHES],
            counts["1", INSTRUCTIONS], rate_name="branch_mispredict_rate",
        ),
        **miss_metrics("l1i", icache_fills, icache_accesses, counts["4", INSTRUCTIONS]),
        **miss_metrics("l1_itlb", itlb_misses, itlb_accesses, instructions_5),
        **miss_metrics(
            "itlb_walk", itlb_walks, itlb_accesses, instructions_5, rate_name="itlb_walk_rate"
        ),
        **miss_metrics("l1d", demand_fills, demand_accesses, instructions_6),
        **miss_metrics("l1_dtlb", dtlb_misses, counts["6", "ls_dispatch.all"], instructions_6),
        **miss_metrics(
            "dtlb_walk", dtlb_walks, counts["8", "ls_dispatch.all"], instructions_8,
            rate_name="dtlb_walk_rate",
        ),
        **miss_metrics("l2", l2_misses, l2_accesses, instructions_8),
        **miss_metrics(
            "l3", outside_ccx, beyond_l2 if outside_ccx >= 0 else None, counts["7", INSTRUCTIONS]
        ),
    }


def branch_only(counts):
    return branch_metrics(
        counts["1", INSTRUCTIONS], counts["1", CYCLES],
        counts["1", BRANCHES], counts["1", MISPREDICTED],
    )


PROFILES = {
    "default": (DEFAULT_GROUPS, default_metrics),
    "branch": (BRANCH_GROUPS, branch_only),
}
