# Auction Bandwidth

```
Project:        Auction Bandwidth (GeltraxGT/auction-bandwidth)
Category:       Experimental / Informational
Status:         Draft specification for a simulation
```

## Status of This Memo

This document is written in the style of an RFC so that the design can be
read, criticised, and implemented precisely. **It is not an IETF document.**
It has not been submitted to, reviewed by, or published by the Internet
Engineering Task Force, it has no RFC number, and it describes no Internet
standard. Nothing here is a proposal to change any real network protocol.

The system specified here is a simulation. Credits are simulated, the link
is simulated, and no real bandwidth or money changes hands.

## Abstract

Auction Bandwidth is a scheduling discipline for a single scarce link.
Clients submit requests for bytes and may bid latency credits for faster
service. Time is divided into discrete ticks, each with a fixed byte
capacity. Every tick is cleared in two phases: a fairness floor first
reserves a fraction of capacity for the oldest waiting requests, free of
charge; the remaining capacity is then auctioned to the highest bid
densities at a single uniform clearing price. Credits are endowed at the
start, earned by patience while waiting, and spent by winning auction
capacity. The floor gives every request a bid-independent completion
bound; the auction lets urgency be expressed where clients are willing to
pay for it, in a currency that waiting itself replenishes.

## Table of Contents

1. Introduction and Motivation
2. Terminology
3. Model
4. Bid Format
5. Credit Economy
6. Tick Clearing Algorithm
7. Fairness Floor and Starvation Bound
8. Gaming and Security Considerations
9. Comparison with FIFO, Priority, and Weighted Fair Queueing
10. Determinism and Implementation Notes
11. Honest Limits
12. References

## 1. Introduction and Motivation

A congested link must decide, repeatedly, whose bytes go next. The classic
answers each encode one value and sacrifice the others:

- First-in-first-out (FIFO) is simple and starvation-free, but a bulk
  transfer that arrived a moment earlier blocks a small urgent request
  behind it (head-of-line blocking).
- Strict priority serves urgent traffic first, but bulk traffic can wait
  indefinitely under sustained urgent load, and every client is tempted to
  label everything urgent.
- Weighted fair queueing (WFQ) shares capacity in fixed proportions, but
  the weights are set by an administrator, not by how much a particular
  request matters right now.

Auction Bandwidth tries to combine two mechanisms that correct each other:

1. **A fairness floor.** A fixed fraction of every tick is reserved for
   the oldest waiting requests, in arrival order, regardless of bids.
   This is the starvation guarantee: nobody can be priced out of progress.
2. **An auction for the rest.** The remaining capacity goes to the
   requests whose clients bid the most credits per byte. This is the
   urgency channel: a client that cares intensely about one request can
   say so, and the cost is real within the system because credits are
   scarce.

The currency is designed so that the system is not simply "rich clients
win". Credits are earned by patience: a client whose requests wait
accumulates credits and can later spend them to jump the queue. Waiting
and paying are two ways to buy the same thing — latency — and a client
that has waited a long time is exactly the client holding the most
credits. The intended dynamic is closer to a rotating priority than to a
permanent aristocracy, although Section 8 is explicit about the ways that
intention can be gamed.

This document specifies the model, the bid format, the clearing
algorithm, and the credit economy exactly as implemented by the reference
core (`auction/core.py`, see `CONTRACT.md`), so that independent
implementations produce identical allocations for identical inputs.

The key words "MUST", "MUST NOT", "SHOULD", and "MAY" in this document are
to be interpreted as requirement levels for an implementation claiming
conformance with this specification: MUST is absolute, SHOULD may be
departed from only for a documented reason, and MAY is genuinely optional.

## 2. Terminology

- **Tick**: one discrete scheduling round. Ticks are numbered from 0.
- **Capacity** (`capacity_per_tick`): the maximum number of bytes the link
  serves in one tick.
- **Client**: an identity that submits requests and holds a credit
  balance. The simulation takes client identity as given; see Section 8.1
  for why that assumption matters.
- **Request**: a unit of demand: a number of bytes a client wants served,
  with an arrival tick, a bid, and an urgency label.
- **Bid**: the maximum number of credits a client offers for auction
  capacity for one request. A bid of 0 means "floor only".
- **Bid density**: `bid / remaining_bytes` for a request at clearing time.
  Density, not raw bid, is the ranking key, so a small urgent request can
  outrank a large mildly-urgent one.
- **Floor capacity**: `max(1, int(capacity_per_tick * floor_fraction))`
  bytes per tick reserved for oldest-first allocation.
- **Clearing density**: the bid density of the first losing bidder in a
  tick, which sets the uniform price every winner pays per byte.
- **Latency**: `completion_tick - arrival` for a completed request.

## 3. Model

### 3.1 The link

There is exactly one link with a fixed capacity per tick. Capacity does
not carry over between ticks: unused capacity in a tick is lost. Requests
are partially allocatable — a request may receive some bytes in one tick
and the rest in later ticks — and an allocation never exceeds the bytes a
request still needs. The total allocated in any tick MUST NOT exceed
`capacity_per_tick`.

### 3.2 Time

Time is discrete. Requests arrive at a tick, wait in a pending set, and
are served over one or more ticks. There is no notion of arrival within a
tick, transmission delay, propagation, loss, or retransmission. This is a
scheduler model, not a network model (Section 11).

### 3.3 Clients and requests

Each request belongs to one client. A client MAY have many requests
pending at once. Credit balances are per client, not per request: winning
auction capacity for one request spends from the same balance that backs
the client's other bids. Urgency (`urgent`, `normal`, `bulk`) is carried
as metadata. Notably, the auction clearing algorithm itself does not rank
by urgency — urgency influences outcomes only insofar as clients bid more
for urgent requests. (The priority comparison strategy in Section 9 does
rank by urgency, which is precisely the contrast.)

## 4. Bid Format

A request — which is also the bid, since the bid travels with the demand —
has the following fields:

| Field        | Type    | Constraint                              |
|--------------|---------|-----------------------------------------|
| `request_id` | string  | unique among all submitted requests     |
| `client_id`  | string  | identifies the credit balance charged   |
| `size_bytes` | integer | > 0                                     |
| `arrival`    | integer | tick >= 0                               |
| `bid`        | integer | >= 0; maximum credits offered           |
| `urgency`    | string  | one of `urgent`, `normal`, `bulk`       |

Example, in JSON notation for readability (the reference implementation
uses a Python dataclass with the same fields):

```json
{
  "request_id": "req-1042",
  "client_id": "video-call",
  "size_bytes": 1200,
  "arrival": 17,
  "bid": 64,
  "urgency": "urgent"
}
```

Semantics of the bid:

- The bid is a **maximum**, not a price. Under uniform clearing
  (Section 6.3) a winner usually pays less than its bid.
- The bid covers the whole request, but it is re-evaluated each tick
  against the bytes still remaining: bid density rises as a request is
  partially served, because the same bid is divided by fewer bytes.
- A bid is not escrowed. The client's balance is checked at payment time,
  and the insufficient-balance rule of Section 5.3 applies. A client MAY
  therefore have outstanding bids whose total exceeds its balance; only
  wins are charged.
- Duplicate `request_id` values MUST be rejected, as MUST invalid fields
  (non-positive size, negative bid, unknown urgency).

## 5. Credit Economy

### 5.1 Endowment

Each client starts with an initial endowment of credits (100 in the
reference configuration) the first time it is seen. The endowment exists
so that a new client can bid before it has ever waited. It is also, as
Section 8.1 discusses, the root of the Sybil problem: if identities are
free, endowments are free.

### 5.2 Patience earnings

At the start of each tick `now`, every client with at least one pending
request whose `arrival < now` earns `patience_rate` credits (1 in the
reference configuration), **once per client per tick**, not once per
request. A request that arrived in the current tick earns nothing yet;
waiting must actually have happened.

Patience earnings are minted: they increase the total credit supply.
Auction payments are burned: they decrease it. The economy is therefore
not conservative, and no invariant ties total balances to total endowment.
With no cap and no decay, a client that waits a long time under heavy
congestion can accumulate a large balance (Section 8.3).

The once-per-client rule is a deliberate anti-farming measure within a
single identity: splitting one large request into many small ones does
not multiply patience earnings. It does nothing against splitting across
identities (Section 8.1).

### 5.3 Spending

Winners pay the uniform clearing price described in Section 6.3, deducted
from their ledger balance. Balances MUST never go negative. Two caps
apply to every payment:

1. A winner never pays more than its bid.
2. A winner never pays more than its current balance.

If the capped price still exceeds what the balance covers — that is, the
clearing price capped at the bid is more than the client holds — the
winner pays its whole balance and **the allocation stands**. The request
keeps the bytes; the shortfall is forgiven. This rule is a pragmatic
choice for a simulation (the alternative, revoking allocations and
re-clearing, complicates the algorithm considerably), but implementers
should note it plainly: a client can win capacity it cannot fully pay
for, once, at the cost of its entire balance. Section 8.4 returns to the
incentive this creates.

Floor allocations are always free: `price_paid = 0`.

## 6. Tick Clearing Algorithm

Each tick `now` MUST be cleared in exactly this order. The order is the
design: fairness first, market second, so that no bid can buy the floor's
bytes and no auction outcome can delay the oldest request.

### 6.1 Step 0 — patience

Credit patience earnings per Section 5.2 to clients with requests that
arrived before `now` and are still pending.

### 6.2 Step 1 — fairness floor

Compute `floor_capacity = max(1, int(capacity_per_tick *
floor_fraction))`, with `0 < floor_fraction < 1` (0.25 in the reference
configuration). Allocate floor capacity to pending requests oldest first
— ordered by `(arrival, request_id)` — allowing partial allocation, at
price 0. A request completed by the floor leaves the pending set.

Unused floor capacity is not wasted: if the pending queue needs fewer
bytes than the floor offers, the remainder flows into the auction phase.
Formally the auction offers `capacity_per_tick - floor_used` bytes, where
`floor_used` is what the floor actually allocated. The floor is a
reservation, not a partition; it costs nothing when the link is
uncongested.

### 6.3 Step 2 — auction

The remaining capacity is offered to still-pending requests with
`bid > 0`, ranked by bid density `bid / remaining_bytes` descending, ties
broken by `(arrival, request_id)`. Capacity is allocated greedily in rank
order; a request may win at most the bytes it still needs, and the last
winner may be partially filled. A request that received floor bytes in
this same tick MAY also win auction bytes in this tick.

**Uniform clearing price.** Every winner pays the same price per byte:
the bid density of the **first losing bidder** — the highest-ranked
bidder that received zero auction bytes this tick — or 0 if there is no
losing bidder (every bidder won something, or there were no bidders).
Each winner's payment is:

```
price_paid = min(bid, balance, ceil(clearing_density * bytes_won))
```

with the insufficient-balance rule of Section 5.3: if the price capped at
the bid exceeds the balance, the winner pays its whole balance and keeps
the allocation.

Uniform pricing is chosen over pay-your-bid for the usual reason: a
winner's payment is set by the competition it displaced, not by its own
bid, so bidding one's true valuation is closer to a dominant strategy and
clients need not guess the market to participate. Section 8.2 discusses
why "closer" is not "exactly" here.

### 6.4 Step 3 — completion

A request whose remaining bytes reach 0 completes at tick `now`, with
`latency = now - arrival` and total `price_paid` summed across all its
allocations, floor and auction, over all ticks.

### 6.5 Worked example

Capacity 4000 bytes/tick, `floor_fraction = 0.25`, so floor capacity is
1000. Four requests are pending, in arrival order:

| Request | Size | Bid | Density (bid/size) |
|---------|------|-----|--------------------|
| R1 bulk | 3000 | 10  | 0.0033             |
| R2 urgent | 1000 | 80 | 0.0800             |
| R3 normal | 2000 | 60 | 0.0300             |
| R4 bulk | 2000 | 20  | 0.0100             |

- **Floor:** R1 is oldest and receives 1000 free bytes; 2000 remain.
- **Auction:** 3000 bytes remain. Densities on remaining bytes: R2
  80/1000 = 0.08, R3 60/2000 = 0.03, R4 20/2000 = 0.01, R1 10/2000 =
  0.005. Ranked R2, R3, R4, R1. R2 wins 1000, R3 wins 2000, capacity is
  exhausted. R4 is the first losing bidder, so the clearing density is
  0.01 credits/byte.
- **Prices:** R2 pays `ceil(0.01 * 1000) = 10` (bid was 80). R3 pays
  `ceil(0.01 * 2000) = 20` (bid was 60). R1 paid 0 for its floor bytes.
  R4 waits, and its client earns patience next tick.

Note what each mechanism did: the auction let the urgent request finish
immediately at a price set by a bulk bidder, while the floor guaranteed
the oldest bulk request made progress no bid could take away.

## 7. Fairness Floor and Starvation Bound

The floor is a FIFO sub-scheduler with a guaranteed service rate of
`floor_capacity` bytes per tick whenever the queue is non-empty. Because
it serves strictly oldest-first, later arrivals queue behind earlier ones
and can never delay them through the floor.

**Bound.** Consider a request R arriving at tick `a`, of size `S` bytes.
Let `A` be the total remaining bytes, at R's arrival, of all requests
ordered before R by `(arrival, request_id)`. The floor alone — ignoring
any auction wins, which can only help — completes R within
`ceil((A + S) / floor_capacity)` ticks of service, i.e. by tick
`a + ceil((A + S) / floor_capacity)` at the latest (plus at most one tick
depending on whether R is eligible for floor service in its arrival
tick). No bid, however large, and no number of later arrivals, can extend
this bound, because auction capacity is what remains *after* the floor,
and later arrivals are behind R in floor order.

Corollaries:

- The oldest pending request receives floor bytes every tick until it
  completes. Starvation in the strict sense — waiting forever — is
  impossible while `floor_fraction > 0`.
- The bound depends on the backlog ahead of R, not on total load. Under
  sustained overload the backlog, and hence latency, still grows without
  bound for *new* arrivals; the floor guarantees progress and order, not
  low latency. No scheduler can do better when offered load exceeds
  capacity permanently.
- Raising `floor_fraction` tightens the bound and strengthens fairness,
  at the cost of shrinking the auction where urgency is expressed. At
  `floor_fraction` near 1 the system degenerates to FIFO; near 0 it
  degenerates to a pure auction with a token guarantee. The reference
  value 0.25 is a starting point for measurement, not a derived optimum.

## 8. Gaming and Security Considerations

This is a simulation with simulated credits, so nothing here protects real
assets. The section exists because the interesting question about any
auction scheduler is how it fails under strategic behaviour, and an honest
specification names the failures.

### 8.1 Sybil clients farming patience credits

Patience is paid per client per tick, and each new client receives an
endowment. If creating a client identity is free, an attacker can create
many identities, keep one small pending request on each, and farm
patience credits (plus endowments) at a rate proportional to the number
of identities, then spend the proceeds — directly, or by submitting the
real requests from whichever identity is richest. The once-per-client
rule stops farming by request-splitting within an identity; it does not
stop farming by identity-splitting.

Mitigations, none implemented in the reference simulation: make identity
costly (accounts, proof of work, stake), pay patience per byte waited
rather than per client (which reintroduces request-size gaming), cap
balances, or decay idle credits. Any real deployment would need an
identity story first; without one, the credit economy is a polite fiction
among cooperating clients.

### 8.2 Bid shading

Uniform pricing reduces the incentive to shade bids below true valuation,
but does not eliminate strategy here, for three reasons. First, this is a
multi-unit auction with a budget: a client bidding on several requests
must decide how to spread a finite balance, and shading one bid to fund
another can be rational. Second, ranking is by density, so a client can
manipulate density by splitting a request into a small high-density part
and a large low-density part, buying priority for the first slice cheaply.
Third, the price is set by the first *losing* bidder, so a bidder who
expects to be marginal may shade to lower the price it pays on the bytes
it does win. The mechanism should be described as strategy-resistant, not
strategy-proof.

### 8.3 Rich-client capture

A client that accumulates a large balance — by waiting through a long
congestion episode, or by rarely bidding — can dominate the auction for
an extended period, outbidding everyone until the balance drains. The
floor bounds the harm: other clients still receive floor service and keep
earning patience, so capture is temporary and self-limiting (spending
drains the hoard while waiting refills everyone else). But "temporary"
can be long if balances are uncapped and patience has minted for many
ticks. Balance caps, credit decay (demurrage), or progressive pricing
would soften capture; each adds a policy knob the simulation deliberately
leaves out so the raw dynamic can be observed.

### 8.4 Insolvency and overbidding

Because bids are not escrowed and an underfunded winner keeps its
allocation while paying its whole balance (Section 5.3), a client can bid
far beyond its means, win capacity priced above its balance, and pay only
what it has. The cost is total loss of balance, so this is a once-per-
hoard move, but it is still a way to buy bytes at a discount. Escrowing
bids, or requiring `bid <= balance` at submission, would close it; the
reference rules keep it open and documented rather than hidden.

### 8.5 Collusion

Bidders who coordinate can suppress the clearing price by agreeing to bid
low, rotating wins, or keeping a designated low-density bidder as the
perpetual first loser who sets a cheap price for everyone. Uniform-price
auctions are known to be vulnerable to this demand-reduction behaviour.
In a single-link simulation with a handful of clients, collusion is
trivially easy and undetectable from allocations alone. The floor is
unaffected by collusion, which is again the point of having it.

### 8.6 Flooding and mislabelling

Submitting many requests does not multiply patience (per client, not per
request) and does not help in the floor (oldest first, and one's own
requests queue behind each other). It can, however, fill the floor queue
ahead of later honest arrivals if submitted early — that is simply
arriving first, which FIFO fairness treats as legitimate. Urgency labels
cannot be gamed within the auction because the auction ignores them;
they matter only to the priority baseline, where mislabelling is the
classic failure.

## 9. Comparison with FIFO, Priority, and Weighted Fair Queueing

| Property | FIFO | Strict priority | WFQ | Auction Bandwidth |
|----------|------|-----------------|-----|-------------------|
| Starvation-free | Yes | No (bulk can wait forever) | Yes, per weight | Yes, via floor bound (Sec. 7) |
| Urgent latency under congestion | Poor (head-of-line) | Best | Depends on weights | Good if willing to pay |
| How urgency is expressed | Not at all | Label (free, gameable) | Administrator weights | Bid (costly, self-limiting) |
| Fairness notion | Arrival order | None across classes | Proportional share | Floor progress + patience |
| State required | Queue | Queues per class | Virtual time per flow | Balances, bids, pending set |
| Strategic behaviour | None to game | Mislabelling | Flow-splitting | Sec. 8 (Sybil, shading, …) |

In prose:

- **FIFO** wins on simplicity and predictability, and when requests are
  homogeneous it is hard to beat. It loses exactly when a small urgent
  request queues behind bulk transfers — the motivating case here.
- **Priority** wins on urgent latency, unconditionally: urgent traffic
  never waits for bulk. It loses on starvation and on trust, since the
  label is free. Auction Bandwidth's urgent latency is worse than strict
  priority whenever urgent clients are credit-poor; that is the price of
  making urgency cost something.
- **WFQ** wins on proportional fairness among persistent flows and needs
  no currency or identity beyond flow classification. It cannot express
  "this one request matters enormously, the next one does not" without
  re-weighting, whereas a bid is per-request by construction. WFQ also
  gives every flow a share every round; the floor here gives bytes to the
  oldest only, which is a latency-order guarantee rather than a share
  guarantee.
- **Auction Bandwidth** wins when urgency is heterogeneous, bursty, and
  known to clients but not to the scheduler. It loses on complexity,
  on identity assumptions, and whenever credits stop tracking real
  urgency — for example when a rich bulk client outbids a poor urgent
  one, which the floor mitigates but does not prevent.

Measured comparisons on a seeded congested workload (FIFO vs priority vs
auction, latency percentiles, Jain fairness, starvation) are produced by
the benchmark slice of this project; this specification makes no numeric
claims of its own.

## 10. Determinism and Implementation Notes

- Clearing MUST be deterministic: identical inputs produce identical
  allocations. All orderings are total — `(arrival, request_id)` for the
  floor and tie-breaking, density then `(arrival, request_id)` for the
  auction — so no iteration-order or floating-point ambiguity decides an
  outcome. Implementations SHOULD compare densities without floating
  point where exactness matters (cross-multiplication of
  `bid_a * remaining_b` vs `bid_b * remaining_a`).
- Validation: `capacity_per_tick > 0`, `0 < floor_fraction < 1`,
  `size_bytes > 0`, `bid >= 0`, urgency in the defined set, unique
  request IDs. Invalid input MUST be rejected, not silently repaired.
- Ledger balances MUST never go negative, and per-tick allocations MUST
  never exceed capacity. These invariants, and the starvation guarantee,
  are the properties the test suite checks.
- Statistics worth exposing: ticks run, bytes served split by floor vs
  auction, credits spent, credits earned by patience, completed count,
  and per-request latency. The floor/auction byte split is the quickest
  check that the floor fraction means what the operator thinks it means.

## 11. Honest Limits

- **Simulation only.** Simulated credits, not real bandwidth or money.
  No real network, no packets, no sockets, no deployment story. The demo
  page carries the same label.
- **Single link.** No topology, routing, multi-hop fairness, or
  interaction between schedulers. Real congestion control (endpoints
  reacting to delay and loss) is entirely absent; clients here do not
  slow down when they lose, they just wait and earn.
- **Discrete ticks.** Real links serve continuously; tick quantisation
  adds up to a tick of artificial latency and makes partial allocation
  look cleaner than packetisation would.
- **Identity is assumed.** Section 8.1 is not a footnote: without costly
  identity, patience farming breaks the economy. The simulation assumes
  a fixed, honest set of clients.
- **Credits are not welfare.** A bid measures willingness to spend a
  simulated currency whose distribution reflects past waiting, not need,
  importance, or any real cost. Conclusions drawn from the simulation
  are about scheduler dynamics, not about what any real traffic deserves.
- **No optimality claim.** The greedy density ranking and uniform price
  are simple and legible, not revenue- or welfare-optimal. The floor
  fraction, endowment, and patience rate are knobs to measure, not
  constants derived from theory.

## 12. References

- `CONTRACT.md` in this repository — the binding interface between the
  implementation slices; where this specification and the contract
  disagree on a signature or rule, the contract governs the code.
- `auction/core.py` — reference implementation of Sections 4–7.
- `web/` — interactive simulation of the clearing algorithm.
- Parekh, A. and Gallager, R., work on weighted fair queueing
  (generalised processor sharing) — the WFQ baseline of Section 9.
- Vickrey, W., work on second-price auctions — the intellectual ancestor
  of the uniform clearing price in Section 6.3.
