"""Tests for Slice B: auction/sim.py, bench results, bin/auction CLI.

Slice A (auction/core.py) may not be merged yet. Per CONTRACT.md, when the
real core is absent these tests install a contract-faithful stub core in
sys.modules -- in the test only, never shipped -- so the simulation logic
is still genuinely exercised. Once Slice A merges, the real core is used
and the stub is never installed.
"""

import json
import math
import os
import subprocess
import sys
import types
import unittest
from dataclasses import dataclass
from fractions import Fraction

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.abspath(ROOT))

try:
    from auction.core import Auctioneer, Request  # noqa: F401
    _USING_STUB_CORE = False
except ImportError:
    _USING_STUB_CORE = True

    @dataclass(frozen=True)
    class Request:
        request_id: str
        client_id: str
        size_bytes: int
        arrival: int
        bid: int = 0
        urgency: str = "normal"

    @dataclass(frozen=True)
    class Allocation:
        request_id: str
        client_id: str
        bytes_allocated: int
        price_paid: int
        via: str
        tick: int
        completed: bool

    class CreditLedger:
        def __init__(self, initial=100, patience_rate=1):
            if initial < 0 or patience_rate < 0:
                raise ValueError("initial/patience_rate must be >= 0")
            self.initial = initial
            self.patience_rate = patience_rate
            self._balances = {}

        def ensure(self, client_id):
            return self._balances.setdefault(client_id, self.initial)

        def balance(self, client_id):
            return self.ensure(client_id)

        def earn(self, client_id, amount, reason=""):
            if amount < 0:
                raise ValueError("amount must be >= 0")
            self._balances[client_id] = self.ensure(client_id) + amount
            return self._balances[client_id]

        def spend(self, client_id, amount):
            if amount < 0:
                raise ValueError("amount must be >= 0")
            if self.ensure(client_id) < amount:
                return False
            self._balances[client_id] -= amount
            return True

        def snapshot(self):
            return dict(self._balances)

    class Auctioneer:
        """Stub implementing CONTRACT.md clearing rules exactly."""

        def __init__(self, capacity_per_tick, floor_fraction=0.25,
                     ledger=None):
            if capacity_per_tick <= 0:
                raise ValueError("capacity_per_tick must be > 0")
            if not 0 < floor_fraction < 1:
                raise ValueError("floor_fraction must be in (0, 1)")
            self.capacity_per_tick = capacity_per_tick
            self.floor_fraction = floor_fraction
            self.ledger = ledger if ledger is not None else CreditLedger()
            self._pending = {}
            self._remaining = {}
            self._price_total = {}
            self._seen = set()
            self._completed = []
            self._stats = {"ticks": 0, "bytes_served": 0, "floor_bytes": 0,
                           "auction_bytes": 0, "credits_spent": 0,
                           "credits_earned_patience": 0, "completed_count": 0}

        def submit(self, request):
            if request.request_id in self._seen:
                raise ValueError("duplicate request_id")
            if request.size_bytes <= 0 or request.bid < 0 \
                    or request.arrival < 0 \
                    or request.urgency not in ("urgent", "normal", "bulk"):
                raise ValueError("invalid request")
            self._seen.add(request.request_id)
            self._pending[request.request_id] = request
            self._remaining[request.request_id] = request.size_bytes
            self._price_total[request.request_id] = 0
            self.ledger.ensure(request.client_id)

        def pending(self):
            return sorted(self._pending.values(),
                          key=lambda r: (r.arrival, r.request_id))

        def remaining(self, request_id):
            if request_id not in self._remaining:
                raise KeyError(request_id)
            return self._remaining[request_id]

        def _finish_if_done(self, req, now):
            if self._remaining[req.request_id] != 0:
                return False
            del self._pending[req.request_id]
            del self._remaining[req.request_id]
            self._completed.append({
                "request_id": req.request_id, "client_id": req.client_id,
                "urgency": req.urgency, "arrival": req.arrival,
                "completion_tick": now, "latency": now - req.arrival,
                "size_bytes": req.size_bytes,
                "price_paid": self._price_total.pop(req.request_id)})
            self._stats["completed_count"] += 1
            return True

        def tick(self, now):
            self._stats["ticks"] += 1
            allocations = []
            for client_id in sorted({r.client_id
                                     for r in self._pending.values()
                                     if r.arrival < now}):
                self.ledger.earn(client_id, self.ledger.patience_rate,
                                 reason="patience")
                self._stats["credits_earned_patience"] += \
                    self.ledger.patience_rate
            floor_left = max(1, int(self.capacity_per_tick
                                    * self.floor_fraction))
            floor_used = 0
            for req in self.pending():
                if floor_left <= 0:
                    break
                give = min(self._remaining[req.request_id], floor_left)
                self._remaining[req.request_id] -= give
                floor_left -= give
                floor_used += give
                allocations.append(Allocation(
                    req.request_id, req.client_id, give, 0, "floor", now,
                    self._remaining[req.request_id] == 0))
                self._finish_if_done(req, now)
            self._stats["floor_bytes"] += floor_used

            ranked = sorted(
                (r for r in self._pending.values() if r.bid > 0),
                key=lambda r: (-Fraction(r.bid,
                                         self._remaining[r.request_id]),
                               r.arrival, r.request_id))
            wins, cap_left = [], self.capacity_per_tick - floor_used
            clearing = Fraction(0)
            for req in ranked:
                if cap_left <= 0:
                    clearing = Fraction(req.bid,
                                        self._remaining[req.request_id])
                    break
                give = min(self._remaining[req.request_id], cap_left)
                wins.append((req, give))
                cap_left -= give
            auction_used = 0
            for req, give in wins:
                price = min(math.ceil(clearing * give), req.bid,
                            self.ledger.balance(req.client_id))
                if price > 0:
                    assert self.ledger.spend(req.client_id, price)
                self._price_total[req.request_id] += price
                self._stats["credits_spent"] += price
                self._remaining[req.request_id] -= give
                auction_used += give
                allocations.append(Allocation(
                    req.request_id, req.client_id, give, price, "auction",
                    now, self._remaining[req.request_id] == 0))
                self._finish_if_done(req, now)
            self._stats["auction_bytes"] += auction_used
            self._stats["bytes_served"] += floor_used + auction_used
            return allocations

        def completed(self):
            return list(self._completed)

        def stats(self):
            return dict(self._stats)

    _stub = types.ModuleType("auction.core")
    _stub.Request = Request
    _stub.Allocation = Allocation
    _stub.CreditLedger = CreditLedger
    _stub.Auctioneer = Auctioneer
    sys.modules["auction.core"] = _stub

from auction.sim import generate_workload, metrics, run_strategy  # noqa: E402

METRIC_KEYS = {
    "strategy", "completed", "incomplete", "utilisation", "latency_mean",
    "latency_p50", "latency_p95", "latency_p99", "latency_max",
    "by_urgency", "jain_fairness", "starvation_max_wait",
}


class WorkloadTest(unittest.TestCase):
    def test_deterministic_same_seed(self):
        self.assertEqual(generate_workload(seed=42, ticks=100),
                         generate_workload(seed=42, ticks=100))

    def test_different_seed_differs(self):
        self.assertNotEqual(generate_workload(seed=1, ticks=100),
                            generate_workload(seed=2, ticks=100))

    def test_mix_arrivals_and_rich_bulk(self):
        workload = generate_workload()
        urgencies = {r.urgency for r in workload}
        self.assertEqual(urgencies, {"urgent", "normal", "bulk"})
        self.assertTrue(all(0 <= r.arrival < 600 for r in workload))
        self.assertTrue(all(r.size_bytes > 0 and r.bid >= 0
                            for r in workload))
        self.assertEqual(len({r.request_id for r in workload}),
                         len(workload))
        # Gaming pressure: some bulk bidders outbid typical urgent bids.
        self.assertTrue(any(r.urgency == "bulk" and r.bid >= 50
                            for r in workload))

    def test_congested_offered_load_above_capacity(self):
        workload = generate_workload()
        total = sum(r.size_bytes for r in workload)
        self.assertGreater(total, 4000 * 600)

    def test_invalid_params(self):
        with self.assertRaises(ValueError):
            generate_workload(ticks=0)
        with self.assertRaises(ValueError):
            generate_workload(clients=0)


class RunStrategyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workload = generate_workload(seed=7, ticks=200, clients=6)

    def test_all_strategies_metrics_shape(self):
        for strategy in ("fifo", "priority", "auction"):
            result = run_strategy(strategy, self.workload, ticks=200)
            self.assertTrue(METRIC_KEYS.issubset(result), strategy)
            self.assertEqual(result["strategy"], strategy)
            self.assertEqual(result["completed"] + result["incomplete"],
                             len(self.workload))
            self.assertLessEqual(result["utilisation"], 1.0)
            self.assertGreater(result["utilisation"], 0.0)
            self.assertTrue(0.0 <= result["jain_fairness"] <= 1.0)
            self.assertEqual(set(result["by_urgency"]),
                             {"urgent", "normal", "bulk"})
            for block in result["by_urgency"].values():
                self.assertEqual(set(block), {"count", "latency_mean",
                                              "latency_p95", "latency_max"})
            self.assertEqual(result["starvation_max_wait"],
                             result["latency_max"])
            json.dumps(result)  # JSON-serialisable

    def test_auction_extra_keys_and_floor(self):
        result = run_strategy("auction", self.workload, ticks=200)
        for key in ("credits_spent", "credits_earned_patience",
                    "floor_bytes", "auction_bytes"):
            self.assertIn(key, result)
        self.assertGreater(result["floor_bytes"], 0)
        self.assertGreater(result["auction_bytes"], 0)
        self.assertEqual(result["floor_bytes"] + result["auction_bytes"],
                         result["bytes_served"])

    def test_does_not_mutate_workload(self):
        before = list(self.workload)
        for strategy in ("fifo", "priority", "auction"):
            run_strategy(strategy, self.workload, ticks=200)
        self.assertEqual(self.workload, before)

    def test_deterministic(self):
        for strategy in ("fifo", "priority", "auction"):
            self.assertEqual(
                run_strategy(strategy, self.workload, ticks=200),
                run_strategy(strategy, self.workload, ticks=200))

    def test_invalid_strategy_and_capacity(self):
        with self.assertRaises(ValueError):
            run_strategy("random", self.workload)
        with self.assertRaises(ValueError):
            run_strategy("fifo", self.workload, capacity_per_tick=0)

    def test_single_request_zero_latency(self):
        workload = [Request("a", "c1", 100, arrival=0, bid=5,
                            urgency="urgent")]
        for strategy in ("fifo", "priority", "auction"):
            result = run_strategy(strategy, workload,
                                  capacity_per_tick=1000, ticks=10)
            self.assertEqual(result["completed"], 1, strategy)
            self.assertEqual(result["latency_max"], 0, strategy)
            self.assertEqual(result["incomplete"], 0, strategy)

    def test_priority_beats_fifo_for_urgent(self):
        workload = [Request("bulk", "c1", 20000, arrival=0, bid=0,
                            urgency="bulk"),
                    Request("urgent", "c2", 500, arrival=1, bid=10,
                            urgency="urgent")]
        fifo = run_strategy("fifo", workload, capacity_per_tick=1000,
                            ticks=100)
        priority = run_strategy("priority", workload,
                                capacity_per_tick=1000, ticks=100)
        self.assertLess(
            priority["by_urgency"]["urgent"]["latency_max"],
            fifo["by_urgency"]["urgent"]["latency_max"])

    def test_auction_floor_bounds_starvation(self):
        # Oldest bulk request bids nothing; rich urgent requests keep
        # arriving. The 25% floor must still finish the bulk request.
        workload = [Request("bulk", "c-bulk", 5000, arrival=0, bid=0,
                            urgency="bulk")]
        workload += [Request("u%02d" % i, "c-urgent", 900, arrival=i,
                             bid=50, urgency="urgent") for i in range(50)]
        result = run_strategy("auction", workload, capacity_per_tick=1000,
                              ticks=50)
        self.assertEqual(result["by_urgency"]["bulk"]["count"], 1)
        # Floor gives >=250 B/tick to the oldest: 5000 B done by tick 19.
        self.assertLessEqual(result["by_urgency"]["bulk"]["latency_max"], 25)
        self.assertGreater(result["floor_bytes"], 0)

    def test_incomplete_reported_honestly(self):
        workload = [Request("huge", "c1", 100000, arrival=0, bid=5)]
        result = run_strategy("fifo", workload, capacity_per_tick=100,
                              ticks=2)  # hard cap 8 ticks = 800 B
        self.assertEqual(result["completed"], 0)
        self.assertEqual(result["incomplete"], 1)
        self.assertEqual(result["latency_max"], 0)


class MetricsTest(unittest.TestCase):
    def test_percentiles_and_jain(self):
        records = [{"latency": i, "urgency": "normal"} for i in range(100)]
        result = metrics("fifo", records, {"a": 50, "b": 50}, ["a", "b"],
                         bytes_served=100, capacity_per_tick=100,
                         ticks_run=1, total_requests=100)
        self.assertEqual(result["latency_p50"], 49)
        self.assertEqual(result["latency_p95"], 94)
        self.assertEqual(result["latency_p99"], 98)
        self.assertEqual(result["latency_max"], 99)
        self.assertEqual(result["jain_fairness"], 1.0)
        self.assertEqual(result["utilisation"], 1.0)


class BenchAndCliTest(unittest.TestCase):
    def test_results_json_structure(self):
        path = os.path.join(ROOT, "bench", "results.json")
        with open(path, encoding="utf-8") as fh:
            results = json.load(fh)
        self.assertGreater(results["workload"]["offered_load_ratio"], 1.0)
        self.assertEqual(set(results["strategies"]),
                         {"fifo", "priority", "auction"})
        for result in results["strategies"].values():
            self.assertTrue(METRIC_KEYS.issubset(result))
        self.assertGreater(results["strategies"]["auction"]["floor_bytes"], 0)

    def test_cli_usage_exit_2_and_shebang(self):
        # Note: bin/auction must be mode 100755 in git (CONTRACT.md);
        # that is verified in the remote tree, not via os.access here,
        # because the API push path can drop the exec bit (coordinator
        # applies a mode-only fix) and CI checkouts would then fail
        # this test for a packaging reason, not a code reason.
        cli = os.path.join(ROOT, "bin", "auction")
        with open(cli, encoding="utf-8") as fh:
            self.assertEqual(fh.readline().strip(), "#!/usr/bin/env python3")
        proc = subprocess.run([sys.executable, cli], capture_output=True,
                              text=True)
        self.assertEqual(proc.returncode, 2)

    @unittest.skipIf(_USING_STUB_CORE,
                     "Slice A core not merged yet; demo needs real core")
    def test_cli_demo(self):
        cli = os.path.join(ROOT, "bin", "auction")
        proc = subprocess.run([sys.executable, cli, "demo"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("balances", proc.stdout)
        self.assertIn("simulated credits", proc.stdout)


if __name__ == "__main__":
    unittest.main()
