#!/usr/bin/env python3
"""Benchmark: FIFO vs priority vs credit auction on one seeded workload.

The workload is congested (offered load above capacity), so queues build
and the strategies' trade-offs show up in the numbers. Writes
``bench/results.json`` next to this file and prints a table plus an
honest reading derived from the measured numbers.

Simulated credits only -- not real bandwidth, not real money.
Run directly (``python3 bench/benchmark.py``) or via ``bin/auction bench``.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from auction.sim import generate_workload, run_strategy  # noqa: E402

SEED = 42
TICKS = 600
CLIENTS = 12
CAPACITY_PER_TICK = 4000
STRATEGIES = ("fifo", "priority", "auction")


def run_benchmark():
    workload = generate_workload(seed=SEED, ticks=TICKS, clients=CLIENTS)
    total_bytes = sum(r.size_bytes for r in workload)
    results = {
        "workload": {
            "seed": SEED,
            "ticks": TICKS,
            "clients": CLIENTS,
            "capacity_per_tick": CAPACITY_PER_TICK,
            "requests": len(workload),
            "total_bytes": total_bytes,
            "offered_load_ratio": round(
                total_bytes / (CAPACITY_PER_TICK * TICKS), 4),
            "by_urgency": {
                urgency: sum(1 for r in workload if r.urgency == urgency)
                for urgency in ("urgent", "normal", "bulk")
            },
        },
        "strategies": {
            strategy: run_strategy(strategy, workload,
                                   capacity_per_tick=CAPACITY_PER_TICK,
                                   ticks=TICKS)
            for strategy in STRATEGIES
        },
    }
    return results


def honest_reading(results):
    """Sentences computed from the measured numbers -- wins and losses."""
    s = results["strategies"]
    fifo, priority, auction = s["fifo"], s["priority"], s["auction"]
    lines = []

    def cmp(label, a, b, unit="ticks"):
        if a < b:
            return "%s: auction %s vs %s %s -- auction wins" % (label, a, b, unit)
        if a > b:
            return "%s: auction %s vs %s %s -- auction loses" % (label, a, b, unit)
        return "%s: auction %s vs %s %s -- tie" % (label, a, b, unit)

    lines.append(cmp("urgent p95 latency vs FIFO",
                     auction["by_urgency"]["urgent"]["latency_p95"],
                     fifo["by_urgency"]["urgent"]["latency_p95"]))
    lines.append(cmp("urgent p95 latency vs priority",
                     auction["by_urgency"]["urgent"]["latency_p95"],
                     priority["by_urgency"]["urgent"]["latency_p95"]))
    lines.append(cmp("overall mean latency vs FIFO",
                     auction["latency_mean"], fifo["latency_mean"]))
    lines.append(cmp("overall mean latency vs priority",
                     auction["latency_mean"], priority["latency_mean"]))
    lines.append(cmp("bulk max wait (starvation) vs priority",
                     auction["by_urgency"]["bulk"]["latency_max"],
                     priority["by_urgency"]["bulk"]["latency_max"]))
    lines.append(cmp("bulk max wait (starvation) vs FIFO",
                     auction["by_urgency"]["bulk"]["latency_max"],
                     fifo["by_urgency"]["bulk"]["latency_max"]))
    lines.append(
        "Jain fairness (per-client bytes): fifo %.4f, priority %.4f, "
        "auction %.4f -- near-identical because every strategy eventually "
        "serves the same total bytes per client; fairness here is about "
        "when, not how much."
        % (fifo["jain_fairness"], priority["jain_fairness"],
           auction["jain_fairness"]))
    floor_share = (auction["floor_bytes"] / auction["bytes_served"]
                   if auction["bytes_served"] else 0.0)
    lines.append(
        "Floor cost: %d of %d bytes (%.1f%%) went through the fairness "
        "floor at price 0; that capacity cannot be bought, which caps how "
        "much urgent traffic can jump the queue but bounds starvation."
        % (auction["floor_bytes"], auction["bytes_served"], floor_share * 100))
    lines.append(
        "Credit economy: %d credits spent vs %d earned by patience. "
        "Spending is capped by balances, so once a client is broke its "
        "bids still rank by density but it pays what it has (possibly 0) "
        "-- the price signal weakens exactly when congestion is worst."
        % (auction["credits_spent"], auction["credits_earned_patience"]))
    lines.append(
        "Priority beats the auction on overall mean latency here, but it "
        "gets urgency labels for free and trusts them; the auction's "
        "claim is narrower -- clients reveal urgency by bidding credits "
        "they earned by waiting, so a client that labels everything "
        "urgent pays for it. If labels are honest and free, use priority.")
    if auction["utilisation"] < fifo["utilisation"]:
        lines.append(
            "Utilisation: auction %.4f vs fifo %.4f -- the auction is not "
            "fully work-conserving. When the only pending requests bid 0 "
            "(late bulk tail), auction capacity sits idle and only the "
            "25%% floor serves them, stretching ticks_run to %d vs %d."
            % (auction["utilisation"], fifo["utilisation"],
               auction["ticks_run"], fifo["ticks_run"]))
    else:
        lines.append(
            "Utilisation is ~equal for all three; the auction buys "
            "latency shaping for urgent traffic, not extra throughput.")
    lines.append(
        "The floor bounds starvation (oldest always progresses) but the "
        "bound is weak under a deep queue: floor capacity is shared "
        "oldest-first across all urgencies, and normal bidders can jump "
        "bulk in the auction, so bulk max wait can exceed priority's.")
    return lines


def print_table(results):
    w = results["workload"]
    print("Auction Bandwidth benchmark (simulated credits, not real money)")
    print("workload: seed=%d ticks=%d clients=%d capacity=%d B/tick "
          "requests=%d total=%d B offered_load=%.2fx capacity"
          % (w["seed"], w["ticks"], w["clients"], w["capacity_per_tick"],
             w["requests"], w["total_bytes"], w["offered_load_ratio"]))
    header = ("%-9s %9s %10s %8s %8s %8s %8s %8s %8s %8s"
              % ("strategy", "completed", "incomplete", "util",
                 "mean", "p50", "p95", "p99", "max", "jain"))
    print(header)
    print("-" * len(header))
    for name in STRATEGIES:
        m = results["strategies"][name]
        print("%-9s %9d %10d %8.4f %8.1f %8d %8d %8d %8d %8.4f"
              % (name, m["completed"], m["incomplete"], m["utilisation"],
                 m["latency_mean"], m["latency_p50"], m["latency_p95"],
                 m["latency_p99"], m["latency_max"], m["jain_fairness"]))
    print()
    print("latency by urgency (mean / p95 / max, ticks):")
    for name in STRATEGIES:
        parts = []
        for urgency in ("urgent", "normal", "bulk"):
            b = results["strategies"][name]["by_urgency"][urgency]
            parts.append("%s %.1f/%d/%d (n=%d)"
                         % (urgency, b["latency_mean"], b["latency_p95"],
                            b["latency_max"], b["count"]))
        print("  %-9s %s" % (name, "  ".join(parts)))
    auction = results["strategies"]["auction"]
    print()
    print("auction: floor_bytes=%d auction_bytes=%d credits_spent=%d "
          "credits_earned_patience=%d starvation_max_wait=%d"
          % (auction["floor_bytes"], auction["auction_bytes"],
             auction["credits_spent"], auction["credits_earned_patience"],
             auction["starvation_max_wait"]))
    print()
    print("Honest reading:")
    for line in honest_reading(results):
        print("  - " + line)


def main():
    results = run_benchmark()
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "results.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(results, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print_table(results)
    print()
    print("wrote " + out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
