"""Arm Neoverse V2 and V3. Raw codes follow Linux perf's arm64 event tables."""

from . import branch_metrics, execution_metrics, miss_metrics, ratio

INSTRUCTIONS = "inst_retired"
CYCLES = "cpu_cycles"
BRANCHES = "br_retired"
MISPREDICTED = "br_mis_pred_retired"

EVENTS = {
    INSTRUCTIONS: "r08",
    CYCLES: "r11",
    "stall_slot_frontend": "r3e",
    "stall_slot_backend": "r3d",
    "op_retired": "r3a",
    "op_spec": "r3b",
    "br_mis_pred": "r10",
    "stall_frontend_flush": "r8162",
    BRANCHES: "r21",
    MISPREDICTED: "r22",
    "l1i_cache": "r14",
    "l1i_cache_refill": "r01",
    "l1i_tlb": "r26",
    "l1i_tlb_rd": "r8131",
    "l1i_tlb_refill": "r02",
    "itlb_walk": "r35",
    "itlb_walk_rd": "r813d",
    "l1d_cache": "r04",
    "l1d_cache_refill": "r03",
    "l1d_cache_rw": "r8140",
    "l1d_cache_miss": "r8144",
    "l1d_tlb": "r25",
    "l1d_tlb_rw": "r8130",
    "l1d_tlb_refill": "r05",
    "dtlb_walk": "r34",
    "dtlb_walk_rw": "r813c",
    "l2d_cache": "r16",
    "l2d_cache_refill": "r17",
    "ll_cache_rd": "r36",
    "ll_cache_miss_rd": "r37",
}

# A cycle counter and at most six programmable counters. STALL_SLOT equals
# STALL_SLOT_FRONTEND + STALL_SLOT_BACKEND on both cores.
_IPC = (INSTRUCTIONS, CYCLES)
_SLOTS = (*_IPC, "stall_slot_frontend", "stall_slot_backend", "op_retired", "op_spec")
_BRANCH = (*_IPC, BRANCHES, MISPREDICTED)
_ICACHE = (*_IPC, "l1i_cache", "l1i_cache_refill")
_OUTER = (*_IPC, "l2d_cache", "l2d_cache_refill", "ll_cache_rd", "ll_cache_miss_rd")

V2_GROUPS = {
    "1": (*_SLOTS, "br_mis_pred"),
    "2": _BRANCH,
    "3": (*_ICACHE, "l1i_tlb", "l1i_tlb_refill", "itlb_walk"),
    "4": (*_IPC, "l1d_cache", "l1d_cache_refill", "l1d_tlb", "l1d_tlb_refill", "dtlb_walk"),
    "5": _OUTER,
}

V3_GROUPS = {
    "1": (*_SLOTS, "stall_frontend_flush"),
    "2": _BRANCH,
    "3": (*_ICACHE, "l1i_tlb_rd", "l1i_tlb_refill", "itlb_walk_rd"),
    "4": (*_IPC, "l1d_cache_rw", "l1d_cache_miss", "l1d_tlb_rw", "l1d_tlb_refill", "dtlb_walk_rw"),
    "5": _OUTER,
}


def _topdown(counts, width, frontend_recovery, backend_recovery):
    """Arm Topdown Level 1, in fractions of all slots. Recovery terms are cycles."""
    slots = width * counts["1", CYCLES]
    frontend = counts["1", "stall_slot_frontend"]
    backend = counts["1", "stall_slot_backend"]
    used = slots - frontend - backend
    retired = counts["1", "op_retired"]
    issued = counts["1", "op_spec"]
    recovery = width * (frontend_recovery + backend_recovery)
    return {
        "frontend_bound": ratio(frontend - width * frontend_recovery, slots),
        "backend_bound": ratio(backend - width * backend_recovery, slots),
        "bad_speculation": ratio(used * (issued - retired) + recovery * issued, slots * issued),
        "retiring": ratio(used * retired, slots * issued),
        # Arm's stall-cycle breakdowns are not shares of all slots.
        "tma_fetch_latency": None,
        "tma_fetch_bandwidth": None,
        "tma_core_bound": None,
        "tma_memory_bound": None,
        "tma_branch_mispredicts": None,
        "tma_machine_clears": None,
        "tma_light_operations": None,
        "tma_heavy_operations": None,
    }


def _metrics(counts, topdown, *, itlb, itlb_walk, l1d, l1d_miss, dtlb, dtlb_walk):
    def miss(group, key, event, accesses, rate_name=None):
        return miss_metrics(key, counts[group, event], counts[group, accesses],
                            counts[group, INSTRUCTIONS], rate_name=rate_name)

    return {
        **execution_metrics(counts["1", INSTRUCTIONS], counts["1", CYCLES]),
        **topdown,
        **miss("2", "branch", MISPREDICTED, BRANCHES, "branch_mispredict_rate"),
        **miss("3", "l1i", "l1i_cache_refill", "l1i_cache"),
        **miss("3", "l1_itlb", "l1i_tlb_refill", itlb),
        **miss("3", "itlb_walk", itlb_walk, itlb, "itlb_walk_rate"),
        **miss("4", "l1d", l1d_miss, l1d),
        **miss("4", "l1_dtlb", "l1d_tlb_refill", dtlb),
        **miss("4", "dtlb_walk", dtlb_walk, dtlb, "dtlb_walk_rate"),
        **miss("5", "l2", "l2d_cache_refill", "l2d_cache"),
        **miss("5", "l3", "ll_cache_miss_rd", "ll_cache_rd"),
    }


def v2_metrics(counts):
    # Only the slot correction uses speculative mispredictions.
    mispredicted = counts["1", "br_mis_pred"]
    return _metrics(
        counts, _topdown(counts, 8, mispredicted, 3 * mispredicted),
        itlb="l1i_tlb", itlb_walk="itlb_walk", l1d="l1d_cache", l1d_miss="l1d_cache_refill",
        dtlb="l1d_tlb", dtlb_walk="dtlb_walk",
    )


def v3_metrics(counts):
    return _metrics(
        counts, _topdown(counts, 10, counts["1", "stall_frontend_flush"], 0),
        itlb="l1i_tlb_rd", itlb_walk="itlb_walk_rd", l1d="l1d_cache_rw", l1d_miss="l1d_cache_miss",
        dtlb="l1d_tlb_rw", dtlb_walk="dtlb_walk_rw",
    )


def branch_only(counts):
    return branch_metrics(
        counts["1", INSTRUCTIONS], counts["1", CYCLES],
        counts["1", BRANCHES], counts["1", MISPREDICTED],
    )


V2_PROFILES = {"default": (V2_GROUPS, v2_metrics), "branch": ({"1": _BRANCH}, branch_only)}
V3_PROFILES = {"default": (V3_GROUPS, v3_metrics), "branch": ({"1": _BRANCH}, branch_only)}
