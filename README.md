# Auction Bandwidth

Bandwidth auctioned per request: clients bid latency credits for scarce link
capacity, a fairness floor guarantees the oldest requests always progress,
and credits are earned by patience.

> Simulation with simulated credits — not real bandwidth, not real money.

**Live demo:** https://geltraxgt.github.io/auction-bandwidth/
**Spec:** [SPEC.md](SPEC.md) · **Contract:** [CONTRACT.md](CONTRACT.md)

![Auction floor demo](docs/screenshots/demo.png)
![Ticks clearing](docs/screenshots/auction-floor.gif)

## The idea

Queues allocate scarce bandwidth by arrival order (FIFO) or by labels the
sender asserts (priority). Auction Bandwidth allocates it by revealed
urgency: each request carries a bid in latency credits, and every tick of
link capacity clears in two phases —

1. **Fairness floor.** A reserved fraction of the tick (default 25%) serves
   the oldest waiting requests first, free. Nobody can be bought out of the
   floor, so the oldest request always progresses and starvation is bounded
   no matter how rich the competition is.
2. **Auction.** The remaining capacity goes to the highest bid densities
   (bid ÷ remaining bytes). All winners pay one uniform clearing price set
   by the first losing bidder, capped at their bid and their balance.

Credits close the loop: clients start with an endowment, **earn credits by
waiting** (patience, once per client per tick), and spend them winning
auction capacity. Labelling everything urgent is possible — you just pay
for it until you are broke, and then you wait and earn.

## Benchmark (real run, `bench/results.json`)

Seed 42, 747 requests, 3,365,332 bytes, offered load 1.40× capacity,
4,000 B/tick, same workload for every strategy. Reproduce:
`python3 bench/benchmark.py` (or `./bin/auction bench`).

| strategy | completed | util | mean | p50 | p95 | p99 | max wait | Jain |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| fifo | 747 | 0.9875 | 129.7 | 126 | 232 | 243 | 252 | 0.9711 |
| priority | 747 | 0.9875 | 43.5 | 1 | 316 | 372 | 398 | 0.9711 |
| auction | 747 | 0.9670 | 53.6 | 1 | 342 | 408 | 426 | 0.9711 |

Latency by urgency (mean / p95 / max, ticks): FIFO urgent 126.8/230/243,
priority urgent 0.0/0/0, **auction urgent 0.0/0/2**; bulk mean/max: FIFO
129.8/252, priority 257.4/398, auction 224.1/426. Auction economy: floor
bytes 862,675 (25.6%), auction bytes 2,502,657, credits spent 5,758,
credits earned by patience 8,686.

### Honest reading

- Auction crushes FIFO where it matters: urgent p95 latency **0 vs 230
  ticks**, overall mean 53.6 vs 129.7.
- **Auction loses to priority** on overall mean (53.6 vs 43.5) and bulk max
  wait (426 vs 398). Priority gets urgency labels for free and trusts them;
  the auction's claim is narrower — clients reveal urgency by spending
  credits they earned waiting. If labels are honest and free, use priority.
- The floor bounds starvation but the bound is weak in a deep queue: floor
  capacity is shared oldest-first across all urgencies, and normal bidders
  jump bulk in the auction, so bulk max wait (426) exceeds even FIFO (252).
- Auction is not work-conserving: utilisation 0.9670 vs 0.9875, because
  bid-0 tail requests get only the 25% floor while auction capacity idles.
- Jain fairness is identical everywhere (0.9711) — every strategy
  eventually serves the same bytes per client; the difference is *when*.
- The price signal weakens under congestion: payment is balance-capped, so
  a broke client's bid still ranks by density while it pays what it has,
  possibly 0.

## Quickstart

```sh
git clone https://github.com/GeltraxGT/auction-bandwidth.git
cd auction-bandwidth
./bin/auction demo     # scripted auction: allocations + balances
./bin/auction bench    # FIFO vs priority vs auction, writes bench/results.json
python3 -m unittest discover -s tests -v
```

Python 3.10+ stdlib only; no dependencies.

## Layout

- `auction/core.py` — `Request`, `Allocation`, `CreditLedger`, `Auctioneer`
  (floor-then-auction clearing, uniform price, patience credits).
- `auction/sim.py` — seeded workload + FIFO/priority/auction strategies.
- `bench/benchmark.py` — benchmark harness, `bench/results.json` output.
- `bin/auction` — CLI (`demo`/`bench`, exit 0/2/1).
- `SPEC.md` — RFC-style specification (not an IETF document): bid format,
  clearing algorithm, credit economy, starvation bound, gaming analysis.
- `web/` — self-contained interactive auction-floor demo (simulation,
  labelled as such; strategy toggle, congestion/floor sliders).

## Honest limits

Simulated credits on a single simulated link with discrete ticks — no real
network, no real money, no identity system. Sybil clients could farm
patience credits, rich clients can buy the auction share (never the floor),
and bid shading/collusion are discussed in SPEC.md, not solved. This is a
research example of allocation by revealed urgency, not a production
scheduler.

## Future work

Work-conserving floor spillover, per-client floor shares, escrowed bids,
second-price variants with budget pacing, multi-link clearing, and a
learned bidding agent that prices its own urgency.

MIT licence.
