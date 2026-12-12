# Auction Bandwidth — CONTRACT

Binding interface for parallel slices. Do not change signatures without
coordinator approval. Python stdlib only. Simulated credits only — no real
money, no real network. GeltraxGT only.

## Idea

Bandwidth auctioned per request. Clients bid latency credits for scarce link
capacity; a fairness floor reserves part of every tick for the oldest waiting
requests so nobody starves; credits are earned by patience (waiting) and
spent by winning auction capacity.

## Slice A — core (`auction/core.py`, `auction/__init__.py`, `tests/test_core.py`)

```python
@dataclass(frozen=True)
class Request:
    request_id: str
    client_id: str
    size_bytes: int          # > 0
    arrival: int             # tick >= 0
    bid: int = 0             # max credits offered for auction capacity, >= 0
    urgency: str = "normal"  # "urgent" | "normal" | "bulk"

@dataclass(frozen=True)
class Allocation:
    request_id: str
    client_id: str
    bytes_allocated: int
    price_paid: int          # credits actually charged (0 for floor)
    via: str                 # "floor" | "auction"
    tick: int
    completed: bool          # True if this allocation finished the request

class CreditLedger:
    def __init__(self, initial: int = 100, patience_rate: int = 1): ...
    def ensure(self, client_id: str) -> int        # create with initial, return balance
    def balance(self, client_id: str) -> int       # ensure + return
    def earn(self, client_id: str, amount: int, reason: str = "") -> int
    def spend(self, client_id: str, amount: int) -> bool  # False, no change, if insufficient; never negative
    def snapshot(self) -> dict[str, int]

class Auctioneer:
    def __init__(self, capacity_per_tick: int, floor_fraction: float = 0.25,
                 ledger: CreditLedger | None = None): ...
    ledger: CreditLedger
    def submit(self, request: Request) -> None     # ValueError on duplicate id / invalid fields
    def pending(self) -> list[Request]             # arrival order
    def remaining(self, request_id: str) -> int    # bytes left; KeyError if unknown/completed
    def tick(self, now: int) -> list[Allocation]
    def completed(self) -> list[dict]  # {request_id, client_id, urgency, arrival,
                                       #  completion_tick, latency, size_bytes, price_paid}
    def stats(self) -> dict  # ticks, bytes_served, floor_bytes, auction_bytes,
                             # credits_spent, credits_earned_patience, completed_count
```

Clearing rules (deterministic, exactly these):

1. Validation: `capacity_per_tick > 0`, `0 < floor_fraction < 1`,
   `size_bytes > 0`, `bid >= 0`, urgency in the set, unique request_id.
2. Patience: at the start of `tick(now)`, every client with at least one
   pending request whose `arrival < now` earns `patience_rate` credits
   (once per client per tick, not per request). Count in stats.
3. Fairness floor: `floor_capacity = max(1, int(capacity_per_tick *
   floor_fraction))`. Allocate floor capacity to pending requests oldest
   first (`arrival`, then `request_id`), partial allocation allowed,
   `price_paid = 0`, `via = "floor"`.
4. Auction: remaining capacity `capacity_per_tick - floor_used` is offered to
   still-pending requests with `bid > 0`, ranked by bid density
   `bid / remaining_bytes` descending, ties by `arrival` then `request_id`.
   A request may win at most the bytes it still needs. Price: uniform
   clearing — every winner pays `ceil(clearing_density * bytes_won)` where
   `clearing_density` is the bid density of the first losing bidder (the
   highest-ranked bidder that got zero auction bytes this tick), or 0 if
   there is no losing bidder; capped at the winner's `bid` and at its ledger
   balance. If a winner cannot pay the capped price in full it pays its
   whole balance (price may be less; allocation stands — document this).
   Deduct via ledger. `via = "auction"`.
   Note: a request that received floor bytes this tick may also win auction
   bytes in the same tick.
5. Completion: when remaining reaches 0, record completion with
   `latency = now - arrival`, total `price_paid` summed across allocations.
6. Starvation guarantee to test: with floor_fraction > 0, the oldest pending
   request receives floor bytes every tick until done, so any request
   completes within a bounded number of ticks regardless of bids against it.
7. No allocation in a tick may exceed `capacity_per_tick` in total; ledger
   balances never go negative; identical inputs give identical outputs.

`auction/__init__.py` re-exports `Request`, `Allocation`, `CreditLedger`,
`Auctioneer`.

## Slice B — simulation / benchmark / CLI

Files: `auction/sim.py`, `bench/benchmark.py`, `bench/results.json`
(generated), `bin/auction` (executable, mode 100755 in git),
`tests/test_sim.py`.

```python
# auction/sim.py
def generate_workload(seed: int = 42, ticks: int = 600,
                      clients: int = 12) -> list[Request]
    # deterministic; mix of urgent small, normal medium, bulk large;
    # arrivals spread over ticks; bids correlate with urgency but with
    # noise and some rich bulk bidders (gaming pressure)

def run_strategy(strategy: str, workload: list[Request],
                 capacity_per_tick: int = 4000, ticks: int = 600) -> dict
    # strategy in {"fifo", "priority", "auction"}
    # fifo: oldest first, whole capacity. priority: urgent>normal>bulk,
    # then oldest. auction: Auctioneer with floor_fraction=0.25.
    # Returns metrics dict (below). Must not mutate the workload.
    # Simulation runs until all complete or ticks*4 hard cap; report
    # incomplete count honestly.

def metrics(...) -> dict  # internal, free shape
```

Metrics dict keys (all strategies, JSON-serialisable):
`strategy, completed, incomplete, utilisation` (bytes served /
(capacity * ticks_run), capped reporting), `latency_mean, latency_p50,
latency_p95, latency_p99, latency_max`, `by_urgency` mapping urgency ->
`{count, latency_mean, latency_p95, latency_max}`, `jain_fairness`
(per-client bytes served), `starvation_max_wait` (max latency),
plus for auction only: `credits_spent, credits_earned_patience,
floor_bytes, auction_bytes`.

`bench/benchmark.py`: runs all three strategies on the same seeded workload
under congestion (offered load > capacity), writes `bench/results.json`
with workload parameters + per-strategy metrics, prints a table. Honest
reading required in output/README integration: where auction wins, where
FIFO/priority win, what the floor costs.

CLI `bin/auction`: `demo` (small scripted auction, prints allocations +
balances), `bench` (runs benchmark), exit codes 0/2/1 (ok/usage/error).
Shebang `#!/usr/bin/env python3`, executable bit set.

Slice B may import Slice A API exactly as specified; if A is not merged yet,
test against a local stub in the test only — do not ship a stub core.

## Slice C — SPEC + demo

Files: `SPEC.md`, `index.html` (redirect or landing linking web/),
`web/index.html`, `web/auction.js`, `web/style.css` (or inline),
`tests/test_demo.py`.

- `SPEC.md`: RFC-style (explicitly not an IETF document): motivation, model,
  bid format, tick clearing algorithm (floor then auction, uniform clearing
  price), credit economy (initial endowment, patience earnings, spending),
  fairness floor + starvation bound argument, gaming/security (Sybil
  clients farming patience credits, bid shading, rich-client capture,
  collusion), comparison with FIFO/priority/weighted fair queueing, honest
  limits (simulated credits, single link, discrete ticks, no real network).
- Demo: self-contained vanilla JS/CSS, no external resources. Auction floor
  for packets: clients with credit balances, requests arriving, each tick
  floor allocation then auction clearing animated, latency/starvation
  counters, strategy toggle (auction vs FIFO vs priority) if feasible,
  sliders for congestion/floor fraction. Loading state first,
  reduced-motion respected, keyboard accessible, status in words not colour
  alone. Labelled honestly: "simulation — simulated credits, not real
  bandwidth or money".
- `tests/test_demo.py`: asserts files exist, demo labels present, no
  external http(s) resources in web/, SPEC sections present.

## Shared rules

- Tests: `python -m unittest discover -s tests -v` green on 3.10 + 3.12.
- Real PRs/issues only, no backdating. Merge only after green CI.
- Never read/print/commit credentials. MIT licence.
