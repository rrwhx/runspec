"""Intel Granite Rapids event encodings and measurement profiles."""

from . import branch_metrics, execution_metrics, miss_metrics, ratio

INSTRUCTIONS = "inst_retired.any_p"
CYCLES = "cpu_clk_unhalted.thread_p"
BRANCHES = "br_inst_retired.all_branches"
MISPREDICTED = "br_misp_retired.all_branches"

EVENTS = {
    "topdown.br_mispredict_slots": "r08a4",
    "topdown.slots_p": "r01a4",
    "topdown.backend_bound_slots": "r02a4",
    "uops_retired.slots": "r02c2",
    "idq_bubbles.core": "r019c",
    "int_misc.uop_dropping": "r10ad",
    "idq_bubbles.cycles_0_uops_deliv.core": "r0600019c",
    CYCLES: "r003c",
    INSTRUCTIONS: "r00c0",
    "offcore_requests.demand_data_rd": "r0121",
    "offcore_requests.l3_miss_demand_data_rd": "r1021",
    "itlb_misses.stlb_hit": "r2011",
    "itlb_misses.walk_completed": "r0e11",
    "topdown.memory_bound_slots": "r10a4",
    "l2_rqsts.all_code_rd": "re424",
    "dtlb_load_misses.stlb_hit": "r2012",
    "dtlb_store_misses.stlb_hit": "r2013",
    "mem_inst_retired.any": "r83d0",
    BRANCHES: "r00c4",
    MISPREDICTED: "r00c5",
    "l2_rqsts.all_demand_data_rd": "re124",
    "l2_rqsts.all_rfo": "re224",
    "l2_rqsts.demand_data_rd_miss": "r2124",
    "l2_rqsts.rfo_miss": "r2224",
    "uops_retired.heavy": "r01c2",
    "dtlb_load_misses.walk_completed": "r0e12",
    "dtlb_store_misses.walk_completed": "r0e13",
}

# Granite Rapids: keep the PMC0-only event first and the other low-PMC
# events ahead of unrestricted events. The instruction counter uses fixed 0.
DEFAULT_GROUPS = {
    "1": (
        "topdown.br_mispredict_slots",
        "topdown.slots_p",
        "topdown.backend_bound_slots",
        "uops_retired.slots",
        "idq_bubbles.core",
        "int_misc.uop_dropping",
        "idq_bubbles.cycles_0_uops_deliv.core",
        CYCLES, INSTRUCTIONS,
    ),
    "2": (
        "offcore_requests.demand_data_rd",
        "offcore_requests.l3_miss_demand_data_rd",
        "itlb_misses.stlb_hit",
        "itlb_misses.walk_completed",
        "topdown.slots_p",
        "topdown.backend_bound_slots",
        "topdown.memory_bound_slots",
        CYCLES, INSTRUCTIONS,
    ),
    "3": (
        "l2_rqsts.all_code_rd",
        "dtlb_load_misses.stlb_hit",
        "dtlb_store_misses.stlb_hit",
        "mem_inst_retired.any",
        BRANCHES, MISPREDICTED,
        CYCLES, INSTRUCTIONS,
    ),
    "4": (
        "l2_rqsts.all_demand_data_rd",
        "l2_rqsts.all_rfo",
        "l2_rqsts.demand_data_rd_miss",
        "l2_rqsts.rfo_miss",
        "topdown.slots_p",
        "uops_retired.slots",
        "uops_retired.heavy",
        CYCLES, INSTRUCTIONS,
    ),
    "5": (
        "dtlb_load_misses.walk_completed",
        "dtlb_store_misses.walk_completed",
        "mem_inst_retired.any",
        CYCLES, INSTRUCTIONS,
    ),
}

BRANCH_GROUPS = {
    "1": (BRANCHES, MISPREDICTED, CYCLES, INSTRUCTIONS),
}


def _remainder(total, part):
    if total is None or part is None:
        return None
    return max(0, total - part)


def default_metrics(counts):
    slots_1 = counts["1", "topdown.slots_p"]
    branch_slots = counts["1", "topdown.br_mispredict_slots"]
    backend = counts["1", "topdown.backend_bound_slots"]
    retired = counts["1", "uops_retired.slots"]
    bubbles = counts["1", "idq_bubbles.core"]
    dropped = counts["1", "int_misc.uop_dropping"]
    empty_slots = 6 * counts["1", "idq_bubbles.cycles_0_uops_deliv.core"]
    wasted = max(0, slots_1 - (bubbles - dropped + backend + retired))

    slots_2 = counts["2", "topdown.slots_p"]
    memory_bound = ratio(counts["2", "topdown.memory_bound_slots"], slots_2)
    instructions_2 = counts["2", INSTRUCTIONS]
    itlb_walks = counts["2", "itlb_misses.walk_completed"]
    itlb_misses = counts["2", "itlb_misses.stlb_hit"] + itlb_walks
    l3_misses = counts["2", "offcore_requests.l3_miss_demand_data_rd"]
    l3_accesses = counts["2", "offcore_requests.demand_data_rd"]

    instructions_3 = counts["3", INSTRUCTIONS]
    mispredicted = counts["3", MISPREDICTED]
    branches = counts["3", BRANCHES]

    slots_4 = counts["4", "topdown.slots_p"]
    heavy = ratio(counts["4", "uops_retired.heavy"], slots_4)
    instructions_4 = counts["4", INSTRUCTIONS]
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
    instructions_5 = counts["5", INSTRUCTIONS]

    # Subtract fractions, never counts from two different executions.
    backend_bound = ratio(backend, slots_1)
    retiring = ratio(retired, slots_1)
    return {
        **execution_metrics(counts["1", INSTRUCTIONS], counts["1", CYCLES]),
        "frontend_bound": ratio(bubbles - dropped, slots_1),
        "backend_bound": backend_bound,
        "bad_speculation": ratio(wasted, slots_1),
        "retiring": retiring,
        "tma_fetch_latency": ratio(empty_slots - dropped, slots_1),
        "tma_fetch_bandwidth": ratio(max(0, bubbles - empty_slots), slots_1),
        "tma_core_bound": _remainder(backend_bound, memory_bound),
        "tma_memory_bound": memory_bound,
        "tma_branch_mispredicts": ratio(branch_slots, slots_1),
        "tma_machine_clears": ratio(max(0, wasted - branch_slots), slots_1),
        "tma_light_operations": _remainder(retiring, heavy),
        "tma_heavy_operations": heavy,
        **miss_metrics(
            "branch", mispredicted, branches, instructions_3, rate_name="branch_mispredict_rate"
        ),
        **miss_metrics("l1i", counts["3", "l2_rqsts.all_code_rd"], None, instructions_3),
        **miss_metrics("l1_itlb", itlb_misses, None, instructions_2),
        **miss_metrics("itlb_walk", itlb_walks, None, instructions_2, rate_name="itlb_walk_rate"),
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
        **miss_metrics("dtlb_walk", walks, mem_ops_5, instructions_5, rate_name="dtlb_walk_rate"),
        **miss_metrics("l2", l2_misses, l2_accesses, instructions_4),
        **miss_metrics("l3", l3_misses, l3_accesses, instructions_2),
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
