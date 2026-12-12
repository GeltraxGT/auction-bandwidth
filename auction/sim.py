"""Simulation harness for Auction Bandwidth (Slice B).

Runs three allocation strategies -- FIFO, strict priority, and the credit
auction from ``auction.core`` (Slice A) -- over the same seeded, congested
workload so their latency / fairness trade-offs can be compared honestly.

Simulated credits only; no real money, no real network. Stdlib only.
"""

import math
import random
from collections import defaultdict

from auction.core import Auctioneer, Request

STRATEGIES = ("fifo", "priority", "auction")
URGENCIES = ("urgent", "normal", "bulk")
_URGENCY_RANK = {"urgent": 0, "normal": 1, "bulk": 2}


def generate_workload(seed=42, ticks=600, clients=12):
    """Deterministic congested workload.

    Mix of urgent small, normal medium and bulk large requests with
    arrivals spread over ``ticks`` ticks. Bids correlate with urgency but
    carry noise, and a minority of bulk requests are rich bidders offering
    far more than typical urgent bids (gaming pressure on the auction).
    Offered load is deliberately above the default capacity of
    4000 bytes/tick (roughly 1.4-1.5x), so queues build and the
    strategies actually differ.
    """
    if ticks <= 0:
        raise ValueError("ticks must be > 0")
    if clients <= 0:
        raise ValueError("clients must be > 0")
    rng = random.Random(seed)
    workload = []
    seq = 0
    for tick in range(ticks):
        # Mean 1.2 arrivals/tick: 0/1/2/3 with p = .25/.40/.25/.10.
        roll = rng.random()
        if roll < 0.25:
            arrivals = 0
        elif roll < 0.65:
            arrivals = 1
        elif roll < 0.90:
            arrivals = 2
        else:
            arrivals = 3
        for _ in range(arrivals):
            client_id = "client-%02d" % rng.randrange(clients)
            kind = rng.random()
            if kind < 0.35:
                urgency = "urgent"
                size = rng.randint(400, 1600)
                bid = rng.randint(12, 45)
            elif kind < 0.80:
                urgency = "normal"
                size = rng.randint(1500, 6000)
                bid = rng.randint(3, 22)
            else:
                urgency = "bulk"
                size = rng.randint(8000, 20000)
                if rng.random() < 0.18:
                    # Rich bulk bidder: tries to buy its way past urgent.
                    bid = rng.randint(50, 130)
                else:
                    bid = rng.randint(0, 10)
            workload.append(Request(
                request_id="r%05d" % seq,
                client_id=client_id,
                size_bytes=size,
                arrival=tick,
                bid=bid,
                urgency=urgency,
            ))
            seq += 1
    return workload


def _percentile(sorted_values, pct):
    """Nearest-rank percentile of an already-sorted list; 0 if empty."""
    if not sorted_values:
        return 0
    rank = math.ceil(pct / 100.0 * len(sorted_values))
    return sorted_values[max(0, min(rank, len(sorted_values)) - 1)]


def _latency_block(latencies):
    ordered = sorted(latencies)
    return {
        "count": len(ordered),
        "latency_mean": round(sum(ordered) / len(ordered), 3) if ordered else 0.0,
        "latency_p50": _percentile(ordered, 50),
        "latency_p95": _percentile(ordered, 95),
        "latency_p99": _percentile(ordered, 99),
        "latency_max": ordered[-1] if ordered else 0,
    }


def metrics(strategy, completed_records, per_client_bytes, all_clients,
            bytes_served, capacity_per_tick, ticks_run, total_requests,
            extra=None):
    """Build the JSON-serialisable metrics dict for one strategy run.

    ``completed_records`` items need ``latency`` and ``urgency`` keys.
    Latency statistics cover completed requests only; ``incomplete``
    reports the rest honestly rather than hiding them.
    """
    overall = _latency_block([r["latency"] for r in completed_records])
    by_urgency = {}
    for urgency in URGENCIES:
        block = _latency_block(
            [r["latency"] for r in completed_records if r["urgency"] == urgency])
        by_urgency[urgency] = {
            "count": block["count"],
            "latency_mean": block["latency_mean"],
            "latency_p95": block["latency_p95"],
            "latency_max": block["latency_max"],
        }

    served = [per_client_bytes.get(c, 0) for c in all_clients]
    total_served = sum(served)
    squares = sum(x * x for x in served)
    if total_served == 0 or squares == 0:
        jain = 1.0  # nobody served: vacuously equal
    else:
        jain = (total_served ** 2) / (len(served) * squares)

    denominator = capacity_per_tick * ticks_run
    utilisation = bytes_served / denominator if denominator else 0.0

    result = {
        "strategy": strategy,
        "completed": len(completed_records),
        "incomplete": total_requests - len(completed_records),
        "ticks_run": ticks_run,
        "bytes_served": bytes_served,
        "utilisation": round(min(1.0, utilisation), 4),
        "latency_mean": overall["latency_mean"],
        "latency_p50": overall["latency_p50"],
        "latency_p95": overall["latency_p95"],
        "latency_p99": overall["latency_p99"],
        "latency_max": overall["latency_max"],
        "by_urgency": by_urgency,
        "jain_fairness": round(jain, 4),
        "starvation_max_wait": overall["latency_max"],
    }
    if extra:
        result.update(extra)
    return result


def _run_queue_strategy(strategy, ordered, capacity_per_tick, hard_cap):
    """FIFO / priority: whole capacity each tick, partial service allowed."""
    pending = {}  # request_id -> [request, remaining]
    completed_records = []
    per_client_bytes = defaultdict(int)
    bytes_served = 0
    next_arrival = 0
    ticks_run = 0

    for now in range(hard_cap):
        while next_arrival < len(ordered) and ordered[next_arrival].arrival <= now:
            req = ordered[next_arrival]
            pending[req.request_id] = [req, req.size_bytes]
            next_arrival += 1
        if not pending and next_arrival >= len(ordered):
            break
        ticks_run = now + 1
        if strategy == "fifo":
            queue = sorted(pending.values(),
                           key=lambda item: (item[0].arrival, item[0].request_id))
        else:  # priority: urgent > normal > bulk, then oldest
            queue = sorted(
                pending.values(),
                key=lambda item: (_URGENCY_RANK[item[0].urgency],
                                  item[0].arrival, item[0].request_id))
        capacity_left = capacity_per_tick
        for req, remaining in queue:
            if capacity_left <= 0:
                break
            give = min(remaining, capacity_left)
            capacity_left -= give
            bytes_served += give
            per_client_bytes[req.client_id] += give
            new_remaining = remaining - give
            if new_remaining == 0:
                del pending[req.request_id]
                completed_records.append({
                    "request_id": req.request_id,
                    "client_id": req.client_id,
                    "urgency": req.urgency,
                    "arrival": req.arrival,
                    "completion_tick": now,
                    "latency": now - req.arrival,
                    "size_bytes": req.size_bytes,
                })
            else:
                pending[req.request_id][1] = new_remaining
        if not pending and next_arrival >= len(ordered):
            break

    return completed_records, per_client_bytes, bytes_served, ticks_run, None


def _run_auction(ordered, capacity_per_tick, hard_cap):
    """Auction strategy via Slice A's Auctioneer (floor_fraction=0.25)."""
    auctioneer = Auctioneer(capacity_per_tick, floor_fraction=0.25)
    per_client_bytes = defaultdict(int)
    bytes_served = 0
    next_arrival = 0
    ticks_run = 0

    for now in range(hard_cap):
        while next_arrival < len(ordered) and ordered[next_arrival].arrival <= now:
            auctioneer.submit(ordered[next_arrival])
            next_arrival += 1
        if not auctioneer.pending() and next_arrival >= len(ordered):
            break
        ticks_run = now + 1
        for allocation in auctioneer.tick(now):
            bytes_served += allocation.bytes_allocated
            per_client_bytes[allocation.client_id] += allocation.bytes_allocated
        if not auctioneer.pending() and next_arrival >= len(ordered):
            break

    stats = auctioneer.stats()
    extra = {
        "credits_spent": stats["credits_spent"],
        "credits_earned_patience": stats["credits_earned_patience"],
        "floor_bytes": stats["floor_bytes"],
        "auction_bytes": stats["auction_bytes"],
    }
    return (auctioneer.completed(), per_client_bytes, bytes_served,
            ticks_run, extra)


def run_strategy(strategy, workload, capacity_per_tick=4000, ticks=600):
    """Run one strategy over ``workload`` and return its metrics dict.

    The workload is not mutated. Simulation runs until every request
    completes or a hard cap of ``ticks * 4`` ticks; any requests still
    unfinished at the cap are reported in ``incomplete``.
    """
    if strategy not in STRATEGIES:
        raise ValueError("strategy must be one of %r" % (STRATEGIES,))
    if capacity_per_tick <= 0:
        raise ValueError("capacity_per_tick must be > 0")
    if ticks <= 0:
        raise ValueError("ticks must be > 0")

    ordered = sorted(workload, key=lambda r: (r.arrival, r.request_id))
    all_clients = sorted({r.client_id for r in ordered})
    hard_cap = ticks * 4

    if strategy == "auction":
        records, per_client, served, ticks_run, extra = _run_auction(
            ordered, capacity_per_tick, hard_cap)
    else:
        records, per_client, served, ticks_run, extra = _run_queue_strategy(
            strategy, ordered, capacity_per_tick, hard_cap)

    return metrics(strategy, records, per_client, all_clients, served,
                   capacity_per_tick, ticks_run, len(ordered), extra=extra)
