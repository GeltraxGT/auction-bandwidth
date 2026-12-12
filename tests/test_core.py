"""Slice A tests: auction/core.py exactly per CONTRACT.md."""

import math
import random
import unittest
from dataclasses import FrozenInstanceError

from auction import Allocation, Auctioneer, CreditLedger, Request


def req(request_id, client="c1", size=100, arrival=0, bid=0, urgency="normal"):
    return Request(
        request_id=request_id,
        client_id=client,
        size_bytes=size,
        arrival=arrival,
        bid=bid,
        urgency=urgency,
    )


class TestLedger(unittest.TestCase):
    def test_ensure_balance_and_snapshot(self):
        ledger = CreditLedger(initial=100, patience_rate=1)
        self.assertEqual(ledger.ensure("a"), 100)
        self.assertEqual(ledger.ensure("a"), 100)  # idempotent
        self.assertEqual(ledger.balance("b"), 100)  # creates on demand
        snap = ledger.snapshot()
        self.assertEqual(snap, {"a": 100, "b": 100})
        snap["a"] = -999  # snapshot is a copy
        self.assertEqual(ledger.balance("a"), 100)

    def test_earn_and_spend(self):
        ledger = CreditLedger(initial=10)
        self.assertEqual(ledger.earn("a", 5, "patience"), 15)
        self.assertTrue(ledger.spend("a", 15))
        self.assertEqual(ledger.balance("a"), 0)
        self.assertTrue(ledger.spend("a", 0))

    def test_spend_insufficient_no_change_never_negative(self):
        ledger = CreditLedger(initial=10)
        self.assertFalse(ledger.spend("a", 11))
        self.assertEqual(ledger.balance("a"), 10)

    def test_ledger_validation(self):
        for kwargs in ({"initial": -1}, {"patience_rate": -1},
                       {"initial": 1.5}, {"patience_rate": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                CreditLedger(**kwargs)
        ledger = CreditLedger()
        with self.assertRaises(ValueError):
            ledger.earn("a", -1)
        with self.assertRaises(ValueError):
            ledger.spend("a", -1)
        with self.assertRaises(ValueError):
            ledger.ensure("")


class TestValidation(unittest.TestCase):
    def test_auctioneer_validation(self):
        for cap in (0, -1, 1.5, True, "100"):
            with self.subTest(cap=cap), self.assertRaises(ValueError):
                Auctioneer(cap)
        for frac in (0, 1, -0.1, 1.5, float("nan"), float("inf"), True):
            with self.subTest(frac=frac), self.assertRaises(ValueError):
                Auctioneer(100, floor_fraction=frac)
        Auctioneer(1, floor_fraction=0.99)  # valid extremes do not raise

    def test_submit_validation(self):
        auctioneer = Auctioneer(100)
        bad = [
            req("r", size=0), req("r", size=-5), req("r", bid=-1),
            req("r", arrival=-1), req("r", urgency="high"),
            req("", ), req("r", client=""), req("r", size=True),
        ]
        for request in bad:
            with self.subTest(request=request), self.assertRaises(ValueError):
                auctioneer.submit(request)
        self.assertEqual(auctioneer.pending(), [])

    def test_duplicate_id_rejected_even_after_completion(self):
        auctioneer = Auctioneer(100)
        auctioneer.submit(req("r", size=10))
        with self.assertRaises(ValueError):
            auctioneer.submit(req("r", size=10))
        auctioneer.tick(0)
        self.assertEqual(len(auctioneer.completed()), 1)
        with self.assertRaises(ValueError):
            auctioneer.submit(req("r", size=10))

    def test_tick_validation(self):
        auctioneer = Auctioneer(100)
        with self.assertRaises(ValueError):
            auctioneer.tick(-1)


class TestFloor(unittest.TestCase):
    def test_floor_oldest_first_partial(self):
        auctioneer = Auctioneer(100, floor_fraction=0.25)  # floor = 25
        auctioneer.submit(req("new", size=1000, arrival=1))
        auctioneer.submit(req("old", size=1000, arrival=0))
        allocations = auctioneer.tick(1)
        self.assertEqual(len(allocations), 1)  # bid=0: no auction winners
        only = allocations[0]
        self.assertEqual(
            (only.request_id, only.bytes_allocated, only.price_paid, only.via),
            ("old", 25, 0, "floor"),
        )
        self.assertFalse(only.completed)
        self.assertEqual(auctioneer.remaining("old"), 975)

    def test_floor_spills_to_next_oldest_and_completes(self):
        auctioneer = Auctioneer(100, floor_fraction=0.25)
        auctioneer.submit(req("a", size=10))
        auctioneer.submit(req("b", size=100))
        allocations = auctioneer.tick(0)
        self.assertEqual(
            [(a.request_id, a.bytes_allocated, a.completed) for a in allocations],
            [("a", 10, True), ("b", 15, False)],
        )

    def test_floor_capacity_at_least_one(self):
        auctioneer = Auctioneer(3, floor_fraction=0.25)  # int(0.75)=0 -> 1
        auctioneer.submit(req("a", size=100, bid=0))
        auctioneer.submit(req("b", client="c2", size=100, bid=10))
        allocations = auctioneer.tick(0)
        self.assertEqual(
            [(a.request_id, a.bytes_allocated, a.via) for a in allocations],
            [("a", 1, "floor"), ("b", 2, "auction")],
        )
        self.assertEqual(sum(a.bytes_allocated for a in allocations), 3)

    def test_floor_and_auction_same_tick(self):
        auctioneer = Auctioneer(100, floor_fraction=0.25)
        auctioneer.submit(req("a", size=1000, bid=100))
        allocations = auctioneer.tick(0)
        self.assertEqual(
            [(a.bytes_allocated, a.via, a.price_paid) for a in allocations],
            [(25, "floor", 0), (75, "auction", 0)],  # no loser -> price 0
        )
        self.assertEqual(auctioneer.remaining("a"), 900)

    def test_zero_bid_never_wins_auction(self):
        auctioneer = Auctioneer(100, floor_fraction=0.25)
        auctioneer.submit(req("a", size=1000, bid=0))
        auctioneer.submit(req("b", client="c2", size=1000, bid=0))
        allocations = auctioneer.tick(0)
        self.assertEqual(sum(a.bytes_allocated for a in allocations), 25)
        self.assertTrue(all(a.via == "floor" for a in allocations))

    def test_future_arrival_not_allocated_until_arrival(self):
        auctioneer = Auctioneer(100)
        auctioneer.submit(req("later", size=10, arrival=5, bid=50))
        for now in range(5):
            self.assertEqual(auctioneer.tick(now), [])
        allocations = auctioneer.tick(5)
        self.assertEqual(len(allocations), 1)
        self.assertTrue(allocations[0].completed)
        self.assertEqual(auctioneer.completed()[0]["latency"], 0)
        # No patience was earned: arrival < now never held while pending.
        self.assertEqual(auctioneer.ledger.balance("c1"), 100)


class TestAuction(unittest.TestCase):
    def test_ranked_by_bid_density_uniform_clearing_price(self):
        # Floor 10 goes to a-high (oldest, id first); densities are then
        # a: 100/90, b: 50/100, c: 10/100.  Auction capacity 90 all goes
        # to a; first loser b sets clearing density 0.5 -> price 45.
        auctioneer = Auctioneer(100, floor_fraction=0.1)
        auctioneer.submit(req("a-high", client="a", size=100, bid=100))
        auctioneer.submit(req("b-mid", client="b", size=100, bid=50))
        auctioneer.submit(req("c-low", client="c", size=100, bid=10))
        allocations = auctioneer.tick(0)
        auction = [a for a in allocations if a.via == "auction"]
        self.assertEqual(len(auction), 1)
        self.assertEqual(
            (auction[0].request_id, auction[0].bytes_allocated,
             auction[0].price_paid, auction[0].completed),
            ("a-high", 90, 45, True),
        )
        self.assertEqual(auctioneer.ledger.balance("a"), 55)
        self.assertEqual(auctioneer.ledger.balance("b"), 100)  # loser pays 0

    def test_multiple_winners_pay_same_clearing_density(self):
        # a: floor 10, remaining 40, density 100/40; b: density 40/50;
        # c: density 10/100 is the first loser -> both winners pay
        # ceil(0.1 * bytes_won) despite very different bids.
        auctioneer = Auctioneer(100, floor_fraction=0.1)
        auctioneer.submit(req("a", client="a", size=50, bid=100))
        auctioneer.submit(req("b", client="b", size=50, bid=40))
        auctioneer.submit(req("c", client="c", size=100, bid=10))
        auction = [a for a in auctioneer.tick(0) if a.via == "auction"]
        self.assertEqual(
            [(a.request_id, a.bytes_allocated, a.price_paid) for a in auction],
            [("a", 40, 4), ("b", 50, 5)],
        )

    def test_no_losing_bidder_price_zero(self):
        auctioneer = Auctioneer(100, floor_fraction=0.1)
        auctioneer.submit(req("a", size=50, bid=100))
        auctioneer.submit(req("b", client="c2", size=50, bid=40))
        auction = [a for a in auctioneer.tick(0) if a.via == "auction"]
        self.assertTrue(auction)
        self.assertTrue(all(a.price_paid == 0 for a in auction))
        self.assertEqual(auctioneer.stats()["credits_spent"], 0)

    def test_clearing_price_rounds_up(self):
        # Loser density 101/300; winner takes 90 -> ceil(30.3) = 31.
        auctioneer = Auctioneer(100, floor_fraction=0.1)
        auctioneer.submit(req("a", client="a", size=100, bid=200))
        auctioneer.submit(req("z", client="z", size=300, bid=101))
        auction = [a for a in auctioneer.tick(0) if a.via == "auction"]
        self.assertEqual(
            [(a.request_id, a.bytes_allocated, a.price_paid) for a in auction],
            [("a", 90, 31)],
        )

    def test_price_capped_at_bid(self):
        # Equal densities: clearing density equals the winner's own, so
        # ceil(density * remaining) lands exactly on the bid cap.
        auctioneer = Auctioneer(100, floor_fraction=0.1)
        auctioneer.submit(req("a", client="a", size=100, bid=50))
        auctioneer.submit(req("b", client="b", size=90, bid=50))
        # a: floor 10, remaining 90, density 50/90; b: density 50/90.
        # Tie broken by request_id: a wins all 90, b is first loser.
        auction = [a for a in auctioneer.tick(0) if a.via == "auction"]
        self.assertEqual(
            [(a.request_id, a.price_paid) for a in auction], [("a", 50)]
        )

    def test_price_capped_at_balance_allocation_stands(self):
        # Same shape as the density test (clearing price would be 45),
        # but the winner only has 5 credits: it pays its whole balance
        # and keeps the allocation (contract rule 4).
        auctioneer = Auctioneer(
            100, floor_fraction=0.1, ledger=CreditLedger(initial=5)
        )
        auctioneer.submit(req("a-high", client="a", size=100, bid=100))
        auctioneer.submit(req("b-mid", client="b", size=100, bid=50))
        auction = [a for a in auctioneer.tick(0) if a.via == "auction"]
        self.assertEqual(
            [(a.request_id, a.bytes_allocated, a.price_paid, a.completed)
             for a in auction],
            [("a-high", 90, 5, True)],
        )
        self.assertEqual(auctioneer.ledger.balance("a"), 0)

    def test_same_client_winners_charged_in_rank_order(self):
        # Prices would be 4 then 5 (see uniform-price test); with only 6
        # credits the second winner is capped at the remaining balance 2.
        auctioneer = Auctioneer(
            100, floor_fraction=0.1, ledger=CreditLedger(initial=6)
        )
        auctioneer.submit(req("a", client="x", size=50, bid=100))
        auctioneer.submit(req("b", client="x", size=50, bid=40))
        auctioneer.submit(req("c", client="c", size=100, bid=10))
        auction = [a for a in auctioneer.tick(0) if a.via == "auction"]
        self.assertEqual([a.price_paid for a in auction], [4, 2])
        self.assertEqual(auctioneer.ledger.balance("x"), 0)

    def test_density_tie_broken_by_arrival_then_id(self):
        # Post-floor densities both 0.5; the earlier arrival wins even
        # though its request_id sorts last.
        auctioneer = Auctioneer(100, floor_fraction=0.1)
        auctioneer.submit(req("z-early", client="z", size=100, arrival=0, bid=45))
        auctioneer.submit(req("a-late", client="a", size=100, arrival=1, bid=50))
        auction = [a for a in auctioneer.tick(1) if a.via == "auction"]
        self.assertEqual(
            [(a.request_id, a.bytes_allocated, a.price_paid) for a in auction],
            [("z-early", 90, 45)],
        )


class TestPatience(unittest.TestCase):
    def test_once_per_client_per_tick_only_after_waiting(self):
        ledger = CreditLedger(initial=100, patience_rate=3)
        auctioneer = Auctioneer(10, floor_fraction=0.25, ledger=ledger)
        auctioneer.submit(req("x1", client="x", size=10000))
        auctioneer.submit(req("x2", client="x", size=10000))
        auctioneer.submit(req("y1", client="y", size=10000))
        auctioneer.submit(req("z1", client="z", size=10000, arrival=5))

        auctioneer.tick(0)  # arrival < 0 never true: nobody earns
        self.assertEqual(ledger.snapshot(), {"x": 100, "y": 100, "z": 100})

        auctioneer.tick(1)  # x once (not per request), y once, z not yet
        self.assertEqual(ledger.snapshot(), {"x": 103, "y": 103, "z": 100})
        self.assertEqual(auctioneer.stats()["credits_earned_patience"], 6)

        auctioneer.tick(2)
        self.assertEqual(ledger.balance("x"), 106)
        self.assertEqual(auctioneer.stats()["credits_earned_patience"], 12)

    def test_completed_client_stops_earning(self):
        auctioneer = Auctioneer(100, ledger=CreditLedger(initial=0, patience_rate=7))
        auctioneer.submit(req("a", size=10))
        auctioneer.tick(0)
        auctioneer.tick(1)
        auctioneer.tick(2)
        self.assertEqual(auctioneer.ledger.balance("c1"), 0)
        self.assertEqual(auctioneer.stats()["credits_earned_patience"], 0)


class TestCompletionAndStats(unittest.TestCase):
    def test_completion_record_and_total_price_across_ticks(self):
        # Tick 0: floor 10 + auction 90 (loser b density 0.1 -> price 9).
        # Tick 1: floor 10 + auction 40 completes a (loser c density
        # 0.001 -> price ceil(0.04) = 1).  Total price 10, latency 1.
        auctioneer = Auctioneer(100, floor_fraction=0.1)
        auctioneer.submit(req("a", client="a", size=150, bid=1000, urgency="urgent"))
        auctioneer.submit(req("b", client="b", size=10000, bid=1000))
        auctioneer.submit(req("c", client="c", size=10000, bid=10))
        auctioneer.tick(0)
        self.assertEqual(auctioneer.remaining("a"), 50)
        auctioneer.tick(1)
        self.assertEqual(
            auctioneer.completed(),
            [{
                "request_id": "a", "client_id": "a", "urgency": "urgent",
                "arrival": 0, "completion_tick": 1, "latency": 1,
                "size_bytes": 150, "price_paid": 10,
            }],
        )
        with self.assertRaises(KeyError):
            auctioneer.remaining("a")  # completed
        with self.assertRaises(KeyError):
            auctioneer.remaining("nope")  # unknown

    def test_pending_arrival_order(self):
        auctioneer = Auctioneer(100)
        auctioneer.submit(req("b", arrival=2))
        auctioneer.submit(req("a", arrival=2))
        auctioneer.submit(req("c", arrival=0))
        self.assertEqual(
            [r.request_id for r in auctioneer.pending()], ["c", "a", "b"]
        )

    def test_stats_and_empty_tick(self):
        auctioneer = Auctioneer(100, floor_fraction=0.25)
        self.assertEqual(auctioneer.tick(0), [])
        auctioneer.submit(req("a", size=40, bid=10))
        auctioneer.tick(0)  # floor 25 + auction 15, no loser -> free
        self.assertEqual(
            auctioneer.stats(),
            {
                "ticks": 2, "bytes_served": 40, "floor_bytes": 25,
                "auction_bytes": 15, "credits_spent": 0,
                "credits_earned_patience": 0, "completed_count": 1,
            },
        )

    def test_completed_returns_copies(self):
        auctioneer = Auctioneer(100)
        auctioneer.submit(req("a", size=10))
        auctioneer.tick(0)
        auctioneer.completed()[0]["price_paid"] = 999
        self.assertEqual(auctioneer.completed()[0]["price_paid"], 0)

    def test_dataclasses_frozen(self):
        with self.assertRaises(FrozenInstanceError):
            req("a").bid = 5
        allocation = Allocation("a", "c1", 1, 0, "floor", 0, False)
        with self.assertRaises(FrozenInstanceError):
            allocation.price_paid = 5


class TestStarvationBound(unittest.TestCase):
    def test_oldest_completes_within_bound_despite_rich_bidders(self):
        # Capacity 100, floor 25/tick.  A 250-byte zero-bid bulk request
        # is oldest; every tick a fresh rich urgent bidder arrives.  The
        # floor guarantees 25 bytes/tick, so it must finish within
        # ceil(250/25) = 10 ticks (ticks 0..9) no matter the bids.
        auctioneer = Auctioneer(100, floor_fraction=0.25)
        auctioneer.submit(
            req("old-bulk", client="poor", size=250, bid=0, urgency="bulk")
        )
        bound_ticks = math.ceil(250 / 25)
        completed_at = None
        for now in range(bound_ticks):
            auctioneer.submit(
                req(f"rich-{now}", client=f"rich{now}", size=1000,
                    arrival=now, bid=100000, urgency="urgent")
            )
            allocations = auctioneer.tick(now)
            floor_to_old = [
                a for a in allocations
                if a.request_id == "old-bulk" and a.via == "floor"
            ]
            self.assertEqual(len(floor_to_old), 1, f"tick {now}")
            self.assertEqual(floor_to_old[0].bytes_allocated, 25)
            self.assertLessEqual(
                sum(a.bytes_allocated for a in allocations), 100
            )
            if floor_to_old[0].completed:
                completed_at = now
        self.assertEqual(completed_at, bound_ticks - 1)
        record = auctioneer.completed()[0]
        self.assertEqual(record["request_id"], "old-bulk")
        self.assertEqual(record["latency"], bound_ticks - 1)
        self.assertEqual(record["price_paid"], 0)


class TestInvariantsAndDeterminism(unittest.TestCase):
    def _run(self, workload, capacity=400, floor_fraction=0.25):
        auctioneer = Auctioneer(capacity, floor_fraction=floor_fraction)
        for request in workload:
            auctioneer.submit(request)
        all_allocations = []
        for now in range(500):
            if not auctioneer.pending():
                break
            allocations = auctioneer.tick(now)
            # Capacity invariant, every tick.
            self.assertLessEqual(
                sum(a.bytes_allocated for a in allocations), capacity
            )
            for allocation in allocations:
                self.assertGreater(allocation.bytes_allocated, 0)
                self.assertGreaterEqual(allocation.price_paid, 0)
                if allocation.via == "floor":
                    self.assertEqual(allocation.price_paid, 0)
                self.assertEqual(allocation.tick, now)
            # Non-negative balance invariant, every tick.
            for balance in auctioneer.ledger.snapshot().values():
                self.assertGreaterEqual(balance, 0)
            all_allocations.extend(allocations)
        return auctioneer, all_allocations

    def test_seeded_workload_invariants_and_determinism(self):
        rng = random.Random(20261212)
        workload = [
            req(
                f"r{i:03d}",
                client=f"client-{rng.randrange(8)}",
                size=rng.choice([50, 200, 1000, 5000]),
                arrival=rng.randrange(60),
                bid=rng.choice([0, 5, 50, 500, 5000]),
                urgency=rng.choice(["urgent", "normal", "bulk"]),
            )
            for i in range(60)
        ]
        first, first_allocations = self._run(workload)
        second, second_allocations = self._run(workload)

        # Identical inputs give identical outputs.
        self.assertEqual(first_allocations, second_allocations)
        self.assertEqual(first.completed(), second.completed())
        self.assertEqual(first.stats(), second.stats())
        self.assertEqual(first.ledger.snapshot(), second.ledger.snapshot())

        # Floor guarantee: everything eventually completes.
        self.assertEqual(first.pending(), [])
        stats = first.stats()
        total_size = sum(r.size_bytes for r in workload)
        self.assertEqual(stats["completed_count"], len(workload))
        self.assertEqual(stats["bytes_served"], total_size)
        self.assertEqual(
            stats["floor_bytes"] + stats["auction_bytes"], total_size
        )
        self.assertEqual(
            stats["credits_spent"],
            sum(a.price_paid for a in first_allocations if a.via == "auction"),
        )
        self.assertEqual(
            stats["credits_spent"],
            sum(c["price_paid"] for c in first.completed()),
        )
        for record in first.completed():
            self.assertEqual(
                record["latency"],
                record["completion_tick"] - record["arrival"],
            )
            self.assertGreaterEqual(record["latency"], 0)


if __name__ == "__main__":
    unittest.main()
