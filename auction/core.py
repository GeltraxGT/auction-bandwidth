"""Auction Bandwidth core: patience credits, fairness floor, uniform-price auction.

Simulation with simulated credits only -- no real money, no real network.

Clearing rules are exactly those in CONTRACT.md, in this order per tick:

1. Patience: every client with at least one pending request whose
   ``arrival < now`` earns ``patience_rate`` credits, once per client.
2. Fairness floor: ``max(1, int(capacity * floor_fraction))`` bytes go to
   pending requests oldest first (``arrival``, then ``request_id``),
   partial allocation allowed, free of charge.
3. Auction: the remaining capacity (``capacity - floor_used``, so unused
   floor capacity rolls into the auction) goes to still-pending requests
   with ``bid > 0``, ranked by bid density ``bid / remaining_bytes``
   descending, ties by ``arrival`` then ``request_id``.  Every winner pays
   the uniform clearing price ``ceil(clearing_density * bytes_won)`` where
   ``clearing_density`` is the density of the first losing bidder (the
   highest-ranked bidder that got zero auction bytes this tick), or 0 when
   there is no losing bidder.  The price is capped at the winner's ``bid``
   (per tick) and at its ledger balance; if the balance cap bites, the
   winner pays its whole balance and the allocation stands.

Notes / interpretations where the contract leaves a detail implicit:

* Only requests with ``arrival <= now`` are eligible for allocation in
  ``tick(now)``; a request submitted ahead of its arrival simply waits.
  This also keeps completion latency (``now - arrival``) non-negative.
* Bid density uses the bytes remaining *after* this tick's floor
  allocation, snapshotted before any auction bytes are assigned, so
  ranking and the clearing density are computed from the same numbers.
  Densities are compared as exact rationals (``fractions.Fraction``),
  never floats, so ties and the ``ceil`` are exact.
* Winners are charged in rank order, so a client with several winning
  requests sees its balance fall as each is charged.
* ``tick`` returns floor allocations first (oldest first), then auction
  allocations (rank order).  A request may appear twice in one tick
  (floor + auction).
* Request ids are unique for the life of the ``Auctioneer``, including
  after completion.

Starvation bound: the oldest pending request receives floor bytes every
tick until it completes, so a request of ``S`` bytes that has become the
oldest pending request completes within ``ceil(S / floor_capacity)``
further ticks, regardless of competing bids.  Requests ahead of it in
arrival order are finite, so every request completes in bounded time
whenever ``floor_fraction > 0``.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import ceil

__all__ = ["Request", "Allocation", "CreditLedger", "Auctioneer"]

URGENCIES = ("urgent", "normal", "bulk")


def _is_int(value: object) -> bool:
    """True for real ints; bool is rejected (it is an int subclass)."""
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class Request:
    request_id: str
    client_id: str
    size_bytes: int  # > 0
    arrival: int  # tick >= 0
    bid: int = 0  # max credits offered for auction capacity, >= 0
    urgency: str = "normal"  # "urgent" | "normal" | "bulk"


@dataclass(frozen=True)
class Allocation:
    request_id: str
    client_id: str
    bytes_allocated: int
    price_paid: int  # credits actually charged (0 for floor)
    via: str  # "floor" | "auction"
    tick: int
    completed: bool  # True if this allocation finished the request


class CreditLedger:
    """Simulated credit balances.  Balances never go negative."""

    def __init__(self, initial: int = 100, patience_rate: int = 1) -> None:
        if not _is_int(initial) or initial < 0:
            raise ValueError("initial must be an int >= 0")
        if not _is_int(patience_rate) or patience_rate < 0:
            raise ValueError("patience_rate must be an int >= 0")
        self.initial = initial
        self.patience_rate = patience_rate
        self._balances: dict[str, int] = {}

    @staticmethod
    def _check_client(client_id: str) -> None:
        if not isinstance(client_id, str) or not client_id:
            raise ValueError("client_id must be a non-empty string")

    def ensure(self, client_id: str) -> int:
        """Create the client with the initial endowment if new; return balance."""
        self._check_client(client_id)
        if client_id not in self._balances:
            self._balances[client_id] = self.initial
        return self._balances[client_id]

    def balance(self, client_id: str) -> int:
        """Ensure the client exists and return its balance."""
        return self.ensure(client_id)

    def earn(self, client_id: str, amount: int, reason: str = "") -> int:
        """Credit ``amount`` (>= 0) and return the new balance.

        ``reason`` is accepted for call-site documentation; it is not stored.
        """
        if not _is_int(amount) or amount < 0:
            raise ValueError("amount must be an int >= 0")
        self.ensure(client_id)
        self._balances[client_id] += amount
        return self._balances[client_id]

    def spend(self, client_id: str, amount: int) -> bool:
        """Debit ``amount`` if affordable.

        Returns False with no change when the balance is insufficient;
        the balance never goes negative.
        """
        if not _is_int(amount) or amount < 0:
            raise ValueError("amount must be an int >= 0")
        self.ensure(client_id)
        if amount > self._balances[client_id]:
            return False
        self._balances[client_id] -= amount
        return True

    def snapshot(self) -> dict[str, int]:
        """A copy of all balances; mutating it does not affect the ledger."""
        return dict(self._balances)


class Auctioneer:
    """Per-tick clearing: patience, then fairness floor, then auction."""

    def __init__(
        self,
        capacity_per_tick: int,
        floor_fraction: float = 0.25,
        ledger: CreditLedger | None = None,
    ) -> None:
        if not _is_int(capacity_per_tick) or capacity_per_tick <= 0:
            raise ValueError("capacity_per_tick must be an int > 0")
        if (
            isinstance(floor_fraction, bool)
            or not isinstance(floor_fraction, (int, float))
            or not 0 < floor_fraction < 1
        ):
            raise ValueError("floor_fraction must satisfy 0 < floor_fraction < 1")
        self.capacity_per_tick = capacity_per_tick
        self.floor_fraction = float(floor_fraction)
        self.ledger: CreditLedger = ledger if ledger is not None else CreditLedger()

        self._pending: dict[str, Request] = {}
        self._remaining: dict[str, int] = {}
        self._seen_ids: set[str] = set()
        self._price_paid_total: dict[str, int] = {}
        self._completed: list[dict] = []

        self._ticks = 0
        self._bytes_served = 0
        self._floor_bytes = 0
        self._auction_bytes = 0
        self._credits_spent = 0
        self._credits_earned_patience = 0

    # -- intake ---------------------------------------------------------

    def submit(self, request: Request) -> None:
        """Queue a request.  ValueError on duplicate id / invalid fields."""
        if not isinstance(request, Request):
            raise ValueError("request must be a Request")
        if not isinstance(request.request_id, str) or not request.request_id:
            raise ValueError("request_id must be a non-empty string")
        if not isinstance(request.client_id, str) or not request.client_id:
            raise ValueError("client_id must be a non-empty string")
        if not _is_int(request.size_bytes) or request.size_bytes <= 0:
            raise ValueError("size_bytes must be an int > 0")
        if not _is_int(request.arrival) or request.arrival < 0:
            raise ValueError("arrival must be an int >= 0")
        if not _is_int(request.bid) or request.bid < 0:
            raise ValueError("bid must be an int >= 0")
        if request.urgency not in URGENCIES:
            raise ValueError(f"urgency must be one of {URGENCIES}")
        if request.request_id in self._seen_ids:
            raise ValueError(f"duplicate request_id: {request.request_id!r}")

        self._seen_ids.add(request.request_id)
        self._pending[request.request_id] = request
        self._remaining[request.request_id] = request.size_bytes
        self._price_paid_total[request.request_id] = 0
        self.ledger.ensure(request.client_id)

    def pending(self) -> list[Request]:
        """Pending requests in arrival order (``arrival``, then ``request_id``)."""
        return sorted(
            self._pending.values(), key=lambda r: (r.arrival, r.request_id)
        )

    def remaining(self, request_id: str) -> int:
        """Bytes left for a pending request; KeyError if unknown/completed."""
        if request_id not in self._remaining:
            raise KeyError(request_id)
        return self._remaining[request_id]

    # -- clearing -------------------------------------------------------

    def tick(self, now: int) -> list[Allocation]:
        """Run one clearing tick at time ``now`` and return its allocations."""
        if not _is_int(now) or now < 0:
            raise ValueError("now must be an int >= 0")
        self._ticks += 1
        allocations: list[Allocation] = []

        # 1. Patience: once per client with a pending request that has
        #    already waited (arrival < now).  Sorted for determinism.
        waiting_clients = sorted(
            {r.client_id for r in self._pending.values() if r.arrival < now}
        )
        for client_id in waiting_clients:
            self.ledger.earn(client_id, self.ledger.patience_rate, "patience")
            self._credits_earned_patience += self.ledger.patience_rate

        eligible = [r for r in self.pending() if r.arrival <= now]

        # 2. Fairness floor, oldest first, partial allocation allowed.
        floor_capacity = max(1, int(self.capacity_per_tick * self.floor_fraction))
        floor_left = floor_capacity
        floor_used = 0
        for request in eligible:
            if floor_left <= 0:
                break
            if request.request_id not in self._pending:
                continue
            grant = min(floor_left, self._remaining[request.request_id])
            if grant <= 0:
                continue
            floor_left -= grant
            floor_used += grant
            self._floor_bytes += grant
            allocations.append(self._allocate(request, grant, 0, "floor", now))

        # 3. Auction over whatever capacity the floor did not use.
        auction_capacity = self.capacity_per_tick - floor_used
        if auction_capacity > 0:
            allocations.extend(self._run_auction(eligible, auction_capacity, now))

        return allocations

    def _run_auction(
        self, eligible: list[Request], capacity: int, now: int
    ) -> list[Allocation]:
        # Snapshot remaining bytes (post-floor) for density + ranking.
        bidders = [
            r
            for r in eligible
            if r.request_id in self._pending and r.bid > 0
        ]
        if not bidders:
            return []
        density = {
            r.request_id: Fraction(r.bid, self._remaining[r.request_id])
            for r in bidders
        }
        ranked = sorted(
            bidders,
            key=lambda r: (-density[r.request_id], r.arrival, r.request_id),
        )

        # Greedy fill in rank order; a request wins at most what it needs.
        wins: list[tuple[Request, int]] = []
        left = capacity
        first_loser: Request | None = None
        for request in ranked:
            if left <= 0:
                first_loser = request
                break
            grant = min(left, self._remaining[request.request_id])
            wins.append((request, grant))
            left -= grant
        # If capacity ran out exactly on a winner, the next ranked bidder
        # (if any) is the first loser; the loop above only sees it when
        # left hits 0 before its turn, which is exactly that case.  When
        # every bidder won something there is no loser and the price is 0.
        clearing_density = (
            density[first_loser.request_id] if first_loser is not None else Fraction(0)
        )

        allocations: list[Allocation] = []
        for request, grant in wins:
            # ceil(clearing_density * grant), exact via Fraction.
            raw_price = ceil(clearing_density * grant)
            price = min(raw_price, request.bid, self.ledger.balance(request.client_id))
            if price > 0:
                # price <= balance by the cap, so this always succeeds; if
                # the balance cap bit, the winner pays its whole balance
                # and the allocation stands (contract rule 4).
                paid = self.ledger.spend(request.client_id, price)
                assert paid  # invariant: capped price is always affordable
            self._auction_bytes += grant
            self._credits_spent += price
            allocations.append(
                self._allocate(request, grant, price, "auction", now)
            )
        return allocations

    def _allocate(
        self, request: Request, grant: int, price: int, via: str, now: int
    ) -> Allocation:
        self._remaining[request.request_id] -= grant
        self._price_paid_total[request.request_id] += price
        self._bytes_served += grant
        completed = self._remaining[request.request_id] == 0
        if completed:
            del self._pending[request.request_id]
            del self._remaining[request.request_id]
            self._completed.append(
                {
                    "request_id": request.request_id,
                    "client_id": request.client_id,
                    "urgency": request.urgency,
                    "arrival": request.arrival,
                    "completion_tick": now,
                    "latency": now - request.arrival,
                    "size_bytes": request.size_bytes,
                    "price_paid": self._price_paid_total.pop(request.request_id),
                }
            )
        return Allocation(
            request_id=request.request_id,
            client_id=request.client_id,
            bytes_allocated=grant,
            price_paid=price,
            via=via,
            tick=now,
            completed=completed,
        )

    # -- reporting ------------------------------------------------------

    def completed(self) -> list[dict]:
        """Completion records in completion order (copies)."""
        return [dict(record) for record in self._completed]

    def stats(self) -> dict:
        return {
            "ticks": self._ticks,
            "bytes_served": self._bytes_served,
            "floor_bytes": self._floor_bytes,
            "auction_bytes": self._auction_bytes,
            "credits_spent": self._credits_spent,
            "credits_earned_patience": self._credits_earned_patience,
            "completed_count": len(self._completed),
        }
