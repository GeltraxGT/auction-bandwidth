"use strict";
/*
 * Auction Bandwidth demo — simulation only.
 * Simulated credits, not real bandwidth or money.
 *
 * Clearing mirrors SPEC.md / CONTRACT.md:
 *   1. patience: +1 credit per client with a request pending since
 *      before this tick (auction strategy only);
 *   2. fairness floor: floor fraction of capacity to oldest first, free;
 *   3. auction: remaining capacity by bid density (bid / bytes remaining),
 *      uniform clearing price set by the first losing bidder, capped at
 *      the winner's bid and balance; an underfunded winner pays its whole
 *      balance and keeps the allocation.
 * FIFO and priority strategies use the whole capacity in one phase and do
 * not earn or spend credits.
 */

var CAPACITY = 4000;
var INITIAL_CREDITS = 100;
var PATIENCE_RATE = 1;
var SEED = 42;
var MAX_QUEUE_ROWS = 22;

var CLIENT_DEFS = [
  { id: "video-call", name: "Video call", urgency: "urgent", profile: "urgent, small" },
  { id: "game", name: "Game", urgency: "urgent", profile: "urgent, small" },
  { id: "web", name: "Web browsing", urgency: "normal", profile: "normal, medium" },
  { id: "chat-sync", name: "Chat sync", urgency: "normal", profile: "normal, medium" },
  { id: "backup", name: "Backup", urgency: "bulk", profile: "bulk, large, sometimes rich" },
  { id: "photo-upload", name: "Photo upload", urgency: "bulk", profile: "bulk, large, patient" }
];
var URGENCY_RANK = { urgent: 0, normal: 1, bulk: 2 };

function mulberry32(seed) {
  var a = seed >>> 0;
  return function () {
    a = (a + 0x6d2b79f5) >>> 0;
    var t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

var els = {};
[
  "loading", "app", "play-button", "step-button", "reset-button",
  "reduce-motion", "congestion", "congestion-value", "floor-fraction",
  "floor-value", "tick-status", "clients", "queue-body", "queue-note", "log",
  "stat-tick", "stat-completed", "stat-waiting", "stat-bytes",
  "stat-floor-bytes", "stat-auction-bytes", "stat-credits-spent",
  "stat-patience", "stat-avg-latency", "stat-longest-wait",
  "stat-max-latency", "stat-clearing"
].forEach(function (id) { els[id] = document.getElementById(id); });

var state = null;
var playing = false;
var playTimer = null;
var stepping = false;

function strategy() {
  var checked = document.querySelector('input[name="strategy"]:checked');
  return checked ? checked.value : "auction";
}
function congestionFactor() { return Number(els["congestion"].value) / 100; }
function floorFraction() { return Number(els["floor-fraction"].value) / 100; }
function reduceMotion() { return els["reduce-motion"].checked; }
function fmt(n) { return n.toLocaleString("en-GB"); }

function reset() {
  stopPlaying();
  state = {
    rng: mulberry32(SEED),
    tick: 0,
    seq: 0,
    clients: {},
    pending: [],
    recentlyDone: [],
    lastStatus: {},       // request_id -> {label, detail}
    bytesServed: 0,
    floorBytes: 0,
    auctionBytes: 0,
    creditsSpent: 0,
    patienceEarned: 0,
    completedCount: 0,
    latencySum: 0,
    latencyMax: null,
    lastClearing: null,
    log: []
  };
  CLIENT_DEFS.forEach(function (def) {
    state.clients[def.id] = {
      id: def.id, name: def.name, urgency: def.urgency,
      profile: def.profile, balance: INITIAL_CREDITS, completed: 0
    };
  });
  generateArrivals(state.tick);
  addLog("Reset. Seed 42 arrivals replayed; every client starts with " +
    INITIAL_CREDITS + " simulated credits.");
  setStatus("Simulation ready at tick 0. Press Play or Step one tick. " +
    state.pending.length + " requests are waiting.");
  render();
}

function generateArrivals(tick) {
  var expected = 1.6 * congestionFactor();
  var count = Math.floor(expected);
  if (state.rng() < expected - count) { count += 1; }
  var arrived = [];
  for (var i = 0; i < count; i += 1) {
    var def = CLIENT_DEFS[Math.floor(state.rng() * CLIENT_DEFS.length)];
    var urgency = def.urgency;
    var size, bid;
    if (urgency === "urgent") {
      size = 400 + Math.floor(state.rng() * 600);
      bid = 50 + Math.floor(state.rng() * 61);
    } else if (urgency === "normal") {
      size = 900 + Math.floor(state.rng() * 1100);
      bid = 20 + Math.floor(state.rng() * 41);
    } else {
      size = 2200 + Math.floor(state.rng() * 2000);
      bid = Math.floor(state.rng() * 26);
      // Rich bulk bidder: gaming pressure, as in the benchmark workload.
      if (def.id === "backup" && state.rng() < 0.25) {
        bid = 90 + Math.floor(state.rng() * 71);
      }
    }
    state.seq += 1;
    var req = {
      id: "req-" + state.seq,
      clientId: def.id,
      size: size,
      remaining: size,
      arrival: tick,
      bid: bid,
      urgency: urgency,
      pricePaid: 0
    };
    state.pending.push(req);
    arrived.push(req);
  }
  return arrived;
}

function byArrival(a, b) {
  if (a.arrival !== b.arrival) { return a.arrival - b.arrival; }
  return a.id < b.id ? -1 : 1;
}

/* Plan one tick without mutating request sizes. Returns allocations in
 * phases so the UI can show floor first, then auction. */
function planTick(now, strat) {
  var pending = state.pending.slice().sort(byArrival);
  var remainingAfter = {};
  pending.forEach(function (r) { remainingAfter[r.id] = r.remaining; });

  if (strat !== "auction") {
    var ordered = pending.slice();
    if (strat === "priority") {
      ordered.sort(function (a, b) {
        if (URGENCY_RANK[a.urgency] !== URGENCY_RANK[b.urgency]) {
          return URGENCY_RANK[a.urgency] - URGENCY_RANK[b.urgency];
        }
        return byArrival(a, b);
      });
    }
    var capacityLeft = CAPACITY;
    var allocs = [];
    ordered.forEach(function (r) {
      if (capacityLeft <= 0) { return; }
      var bytes = Math.min(capacityLeft, remainingAfter[r.id]);
      if (bytes > 0) {
        allocs.push({ req: r, bytes: bytes, price: 0, via: strat });
        remainingAfter[r.id] -= bytes;
        capacityLeft -= bytes;
      }
    });
    return { patienceClients: [], phases: [{ name: strat, allocs: allocs }],
             clearingDensity: null };
  }

  // Auction strategy.
  var patienceClients = [];
  var seen = {};
  pending.forEach(function (r) {
    if (r.arrival < now && !seen[r.clientId]) {
      seen[r.clientId] = true;
      patienceClients.push(r.clientId);
    }
  });

  var floorCapacity = Math.max(1, Math.floor(CAPACITY * floorFraction()));
  var floorLeft = floorCapacity;
  var floorAllocs = [];
  pending.forEach(function (r) {
    if (floorLeft <= 0) { return; }
    var bytes = Math.min(floorLeft, remainingAfter[r.id]);
    if (bytes > 0) {
      floorAllocs.push({ req: r, bytes: bytes, price: 0, via: "floor" });
      remainingAfter[r.id] -= bytes;
      floorLeft -= bytes;
    }
  });
  var floorUsed = floorCapacity - floorLeft;

  var auctionCapacity = CAPACITY - floorUsed;
  var bidders = pending.filter(function (r) {
    return r.bid > 0 && remainingAfter[r.id] > 0;
  });
  bidders.sort(function (a, b) {
    var densityA = a.bid / remainingAfter[a.id];
    var densityB = b.bid / remainingAfter[b.id];
    if (densityA !== densityB) { return densityB - densityA; }
    return byArrival(a, b);
  });

  var wins = {}; // request_id -> bytes won
  var auctionLeft = auctionCapacity;
  bidders.forEach(function (r) {
    if (auctionLeft <= 0) { wins[r.id] = 0; return; }
    var bytes = Math.min(auctionLeft, remainingAfter[r.id]);
    wins[r.id] = bytes;
    auctionLeft -= bytes;
  });

  var clearingDensity = 0;
  for (var i = 0; i < bidders.length; i += 1) {
    if (!wins[bidders[i].id]) {
      clearingDensity = bidders[i].bid / remainingAfter[bidders[i].id];
      break;
    }
  }

  // Balances after patience, so caps match what payment will see.
  var balanceAfter = {};
  Object.keys(state.clients).forEach(function (id) {
    balanceAfter[id] = state.clients[id].balance;
  });
  patienceClients.forEach(function (id) { balanceAfter[id] += PATIENCE_RATE; });

  var auctionAllocs = [];
  bidders.forEach(function (r) {
    var bytes = wins[r.id] || 0;
    if (bytes <= 0) { return; }
    var price = Math.ceil(clearingDensity * bytes);
    price = Math.min(price, r.bid, balanceAfter[r.clientId]);
    balanceAfter[r.clientId] -= price;
    auctionAllocs.push({ req: r, bytes: bytes, price: price, via: "auction" });
    remainingAfter[r.id] -= bytes;
  });

  return {
    patienceClients: patienceClients,
    phases: [
      { name: "floor", allocs: floorAllocs },
      { name: "auction", allocs: auctionAllocs }
    ],
    clearingDensity: bidders.length ? clearingDensity : null,
    floorCapacity: floorCapacity
  };
}

function applyPhase(phase, now) {
  phase.allocs.forEach(function (alloc) {
    var req = alloc.req;
    req.remaining -= alloc.bytes;
    req.pricePaid += alloc.price;
    state.bytesServed += alloc.bytes;
    if (alloc.via === "floor") { state.floorBytes += alloc.bytes; }
    if (alloc.via === "auction") {
      state.auctionBytes += alloc.bytes;
      state.creditsSpent += alloc.price;
      state.clients[req.clientId].balance -= alloc.price;
    }
    var done = req.remaining === 0;
    var label = done ? "DONE" : alloc.via.toUpperCase();
    var detail = alloc.via.toUpperCase() + " +" + fmt(alloc.bytes) + " bytes";
    if (alloc.via === "auction") {
      detail += ", paid " + alloc.price + " credits";
    }
    if (done) { detail += "; completed at tick " + now; }
    state.lastStatus[req.id] = { label: label, detail: detail };
  });
}

function wait(ms) {
  return new Promise(function (resolve) { setTimeout(resolve, ms); });
}

function stepTick() {
  if (stepping || !state) { return Promise.resolve(); }
  stepping = true;
  var now = state.tick;
  var strat = strategy();
  state.recentlyDone = [];
  state.lastStatus = {};
  var plan = planTick(now, strat);
  var phaseDelay = reduceMotion() ? 0 : 450;
  var summaryParts = [];

  if (strat === "auction" && plan.patienceClients.length) {
    plan.patienceClients.forEach(function (id) {
      state.clients[id].balance += PATIENCE_RATE;
    });
    state.patienceEarned += plan.patienceClients.length * PATIENCE_RATE;
    summaryParts.push(plan.patienceClients.length +
      " waiting client(s) earned patience credits");
  }

  var chain = Promise.resolve();
  plan.phases.forEach(function (phase, index) {
    chain = chain.then(function () {
      if (index > 0 && phaseDelay) { return wait(phaseDelay); }
      return null;
    }).then(function () {
      applyPhase(phase, now);
      var bytes = phase.allocs.reduce(function (sum, a) { return sum + a.bytes; }, 0);
      var names = phase.allocs.map(function (a) { return a.req.id; }).join(", ");
      if (phase.name === "floor") {
        summaryParts.push("floor served " + fmt(bytes) + " bytes to the oldest requests" +
          (names ? " (" + names + ")" : ""));
        setStatus("Tick " + now + ", floor phase: " + fmt(bytes) +
          " free bytes to the oldest waiting requests" +
          (names ? " — " + names : "") + ".");
      } else if (phase.name === "auction") {
        var paid = phase.allocs.reduce(function (sum, a) { return sum + a.price; }, 0);
        summaryParts.push("auction served " + fmt(bytes) + " bytes for " +
          paid + " credits at a uniform clearing price" +
          (names ? " to " + names : ""));
        setStatus("Tick " + now + ", auction phase: " + fmt(bytes) +
          " bytes to the highest bid densities" +
          (names ? " — " + names : "") + ", paid " + paid + " credits total.");
      } else {
        summaryParts.push(phase.name.toUpperCase() + " served " + fmt(bytes) +
          " bytes" + (names ? " to " + names : "") +
          "; credits are not earned or spent under this strategy");
        setStatus("Tick " + now + ", " + phase.name.toUpperCase() + " phase: " +
          fmt(bytes) + " bytes served" + (names ? " — " + names : "") + ".");
      }
      render();
    });
  });

  return chain.then(function () {
    if (plan.clearingDensity !== null && plan.clearingDensity !== undefined) {
      state.lastClearing = plan.clearingDensity;
    }
    var stillPending = [];
    state.pending.forEach(function (req) {
      if (req.remaining === 0) {
        var latency = now - req.arrival;
        state.completedCount += 1;
        state.latencySum += latency;
        state.latencyMax = state.latencyMax === null
          ? latency : Math.max(state.latencyMax, latency);
        state.clients[req.clientId].completed += 1;
        state.recentlyDone.push(req);
      } else {
        stillPending.push(req);
      }
    });
    state.pending = stillPending;
    state.tick = now + 1;
    var arrived = generateArrivals(state.tick);
    if (arrived.length) {
      summaryParts.push(arrived.length + " new request(s) arrived for tick " +
        state.tick);
    }
    summaryParts.push(state.pending.length + " request(s) still waiting");
    addLog("Tick " + now + " (" + strat + "): " + summaryParts.join("; ") + ".");
    setStatus("Tick " + now + " cleared with the " + strat + " strategy: " +
      summaryParts.join("; ") + ".");
    stepping = false;
    render();
  });
}

function setStatus(text) { els["tick-status"].textContent = text; }

function addLog(text) {
  state.log.unshift(text);
  state.log = state.log.slice(0, 8);
}

function render() {
  if (!state) { return; }
  els["stat-tick"].textContent = String(state.tick);
  els["stat-completed"].textContent = fmt(state.completedCount);
  els["stat-waiting"].textContent = fmt(state.pending.length);
  els["stat-bytes"].textContent = fmt(state.bytesServed);
  els["stat-floor-bytes"].textContent = fmt(state.floorBytes);
  els["stat-auction-bytes"].textContent = fmt(state.auctionBytes);
  els["stat-credits-spent"].textContent = fmt(state.creditsSpent);
  els["stat-patience"].textContent = fmt(state.patienceEarned);
  els["stat-avg-latency"].textContent = state.completedCount
    ? (state.latencySum / state.completedCount).toFixed(1) : "—";
  var longestWait = 0;
  state.pending.forEach(function (r) {
    longestWait = Math.max(longestWait, state.tick - r.arrival);
  });
  els["stat-longest-wait"].textContent = String(longestWait);
  els["stat-max-latency"].textContent = state.latencyMax === null
    ? "—" : String(state.latencyMax);
  els["stat-clearing"].textContent = state.lastClearing === null
    ? "—" : state.lastClearing.toFixed(4);

  // Clients.
  els.clients.innerHTML = "";
  CLIENT_DEFS.forEach(function (def) {
    var client = state.clients[def.id];
    var waiting = state.pending.filter(function (r) {
      return r.clientId === def.id;
    }).length;
    var li = document.createElement("li");
    var pct = Math.min(100, Math.round(client.balance / 2));
    li.innerHTML =
      '<div class="name"></div>' +
      '<div class="profile"></div>' +
      '<div class="balance"></div>' +
      '<div class="balance-bar" aria-hidden="true"><div class="balance-fill"></div></div>' +
      '<div class="counts"></div>';
    li.querySelector(".name").textContent = client.name;
    li.querySelector(".profile").textContent = client.profile;
    li.querySelector(".balance").textContent =
      "Balance: " + fmt(client.balance) + " credits";
    li.querySelector(".balance-fill").style.width = pct + "%";
    li.querySelector(".counts").textContent =
      waiting + " waiting · " + client.completed + " completed";
    els.clients.appendChild(li);
  });

  // Queue: rows served this tick first, then oldest waiting.
  var served = [];
  var waitingRows = [];
  state.recentlyDone.concat(state.pending).forEach(function (req) {
    if (state.lastStatus[req.id]) { served.push(req); }
    else { waitingRows.push(req); }
  });
  waitingRows.sort(byArrival);
  var rows = served.concat(waitingRows);
  var shown = rows.slice(0, MAX_QUEUE_ROWS);
  els["queue-body"].innerHTML = "";
  shown.forEach(function (req) {
    var status = state.lastStatus[req.id] ||
      { label: "WAITING", detail: "WAITING — no bytes this tick yet" };
    var tr = document.createElement("tr");
    var doneBytes = req.size - req.remaining;
    var pct = Math.round((doneBytes / req.size) * 100);
    tr.innerHTML =
      "<td></td><td></td><td></td><td></td>" +
      '<td class="progress"><div class="progress-bar" aria-hidden="true">' +
      '<div class="progress-fill"></div></div>' +
      '<span class="progress-text"></span></td>' +
      "<td></td>" +
      '<td><span class="badge"></span><br><span class="progress-text"></span></td>';
    var cells = tr.querySelectorAll("td");
    cells[0].textContent = req.id;
    cells[1].textContent = state.clients[req.clientId].name;
    cells[2].textContent = req.urgency;
    cells[3].textContent = "tick " + req.arrival;
    tr.querySelector(".progress-fill").style.width = pct + "%";
    tr.querySelector(".progress-text").textContent =
      fmt(doneBytes) + " of " + fmt(req.size) + " bytes served (" + pct + "%)";
    cells[5].textContent = String(req.bid);
    var badge = tr.querySelector(".badge");
    badge.textContent = status.label;
    badge.className = "badge badge-" + status.label.toLowerCase();
    cells[6].querySelector(".progress-text").textContent = status.detail;
    els["queue-body"].appendChild(tr);
  });
  els["queue-note"].textContent = rows.length > shown.length
    ? "Showing " + shown.length + " of " + rows.length +
      " requests; " + (rows.length - shown.length) +
      " more are waiting and are counted in the counters above."
    : "";

  // Log.
  els.log.innerHTML = "";
  state.log.forEach(function (entry) {
    var li = document.createElement("li");
    li.textContent = entry;
    els.log.appendChild(li);
  });
}

function stopPlaying() {
  playing = false;
  if (playTimer !== null) { clearTimeout(playTimer); playTimer = null; }
  els["play-button"].textContent = "Play";
  els["play-button"].setAttribute("aria-pressed", "false");
}

function playLoop() {
  if (!playing) { return; }
  stepTick().then(function () {
    if (!playing) { return; }
    playTimer = setTimeout(playLoop, reduceMotion() ? 700 : 650);
  });
}

function updateSliderLabels() {
  els["congestion-value"].textContent =
    els["congestion"].value + "% of baseline arrivals";
  els["floor-value"].textContent =
    els["floor-fraction"].value +
    "% of each tick reserved for the oldest requests";
}

els["play-button"].addEventListener("click", function () {
  if (playing) {
    stopPlaying();
    setStatus("Paused at tick " + state.tick + ".");
  } else {
    playing = true;
    els["play-button"].textContent = "Pause";
    els["play-button"].setAttribute("aria-pressed", "true");
    setStatus("Playing. Ticks are clearing with the " + strategy() + " strategy.");
    playLoop();
  }
});
els["step-button"].addEventListener("click", function () {
  stopPlaying();
  stepTick();
});
els["reset-button"].addEventListener("click", reset);
els["congestion"].addEventListener("input", updateSliderLabels);
els["floor-fraction"].addEventListener("input", updateSliderLabels);
els["reduce-motion"].addEventListener("change", function () {
  document.body.classList.toggle("reduce-motion", reduceMotion());
  setStatus(reduceMotion()
    ? "Reduced motion on: phases update without animation."
    : "Reduced motion off.");
});
document.querySelectorAll('input[name="strategy"]').forEach(function (radio) {
  radio.addEventListener("change", function () {
    setStatus("Strategy set to " + strategy() +
      "; it applies from the next tick. Reset to replay the same arrivals " +
      "for a clean comparison.");
  });
});

// Loading state first, then reveal the ready simulation.
if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
  els["reduce-motion"].checked = true;
  document.body.classList.add("reduce-motion");
}
updateSliderLabels();
reset();
window.setTimeout(function () {
  els.loading.hidden = true;
  els.app.setAttribute("aria-busy", "false");
}, reduceMotion() ? 0 : 300);
