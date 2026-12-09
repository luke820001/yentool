// Boot the whole phone app (mobile/app.js) in a node vm with a stub DOM and a
// small in-memory IndexedDB, and exercise the capital account (2026-12-09):
//
//   * validateMovement and the account arithmetic (net, equity, available,
//     per slot, risk budget, simple return);
//   * sizePosition is identical to the old fixed-capital sizing when there is
//     no realised P&L, and scales with the equity when there is;
//   * the migration of an existing sizing capital into one 初始投入 movement
//     (idempotent, slots and risk % kept, the sizing mirror equal to the net);
//   * first-time set, add, reduce (with and without the warning), delete, and a
//     reload that finds everything again;
//   * export carries the movements and never the private meta; import validates
//     them; an old backup with no movements imports cleanly.
//
// All numbers are invented. Driven by tests/test_mobile_capital.py (skipped when
// node is missing).   node tests/capital_probe.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..");
const APP_SRC = fs.readFileSync(path.join(ROOT, "mobile", "app.js"), "utf8");
const LIVE = JSON.parse(fs.readFileSync(
  path.join(ROOT, "tests", "fixtures", "mobile", "scan_2026-10-07.json"), "utf8"));

let pass = 0;
const failures = [];
function ok(name, cond, extra) {
  if (cond) pass++;
  else failures.push(name + (extra === undefined ? "" : "  (got " + String(extra).slice(0, 300) + ")"));
}
function eq(name, got, want) {
  const a = JSON.stringify(got), b = JSON.stringify(want);
  ok(name, a === b, a + " != " + b);
}
const tick = () => new Promise((r) => setImmediate(r));

// --- a minimal in-memory IndexedDB (only what app.js uses) -----------------
function newDbState() { return { stores: {}, opened: false }; }

function fakeIndexedDB(state) {
  const clone = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)));
  const keyStr = (k) => (Array.isArray(k) ? JSON.stringify(k) : String(k));
  const keyOf = (st, v) => keyStr(Array.isArray(st.keyPath) ? st.keyPath.map((k) => v[k]) : v[st.keyPath]);
  const request = (compute) => {
    const req = { result: undefined, error: null, onsuccess: null, onerror: null };
    req.result = compute();
    queueMicrotask(() => { if (req.onsuccess) req.onsuccess({ target: req }); });
    return req;
  };
  const storeApi = (st) => ({
    get: (k) => request(() => clone(st.rows.get(keyStr(k)))),
    getAll: () => request(() => clone(Array.from(st.rows.values()))),
    put: (v) => request(() => { st.rows.set(keyOf(st, v), clone(v)); return keyOf(st, v); }),
    delete: (k) => request(() => { st.rows.delete(keyStr(k)); }),
    index: (name) => ({
      getAll: (key) => request(() => clone(Array.from(st.rows.values()).filter((r) => r[st.indexes[name]] === key))),
    }),
  });
  const makeDb = () => ({
    objectStoreNames: { contains: (n) => n in state.stores },
    createObjectStore(name, opts) {
      const st = { keyPath: opts.keyPath, indexes: {}, rows: new Map() };
      state.stores[name] = st;
      return { createIndex(iname, kp) { st.indexes[iname] = kp; } };
    },
    transaction(name) {
      const st = state.stores[name];
      const tx = { oncomplete: null, onerror: null, onabort: null, error: null, objectStore: () => storeApi(st) };
      setImmediate(() => { if (tx.oncomplete) tx.oncomplete(); });
      return tx;
    },
  });
  return {
    open() {
      const req = { result: null, error: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      setImmediate(() => {
        req.result = makeDb();
        if (!state.opened) { state.opened = true; if (req.onupgradeneeded) req.onupgradeneeded({}); }
        if (req.onsuccess) req.onsuccess({});
      });
      return req;
    },
  };
}

function dbRows(state, store) {
  const st = state.stores[store];
  return st ? Array.from(st.rows.values()).map((v) => JSON.parse(JSON.stringify(v))) : [];
}
function dbPutRaw(state, store, row) {
  if (!state.stores[store]) {
    const kp = { positions: "position_id", executions: "execution_id", meta: "key" }[store];
    state.stores[store] = { keyPath: kp, indexes: {}, rows: new Map() };
  }
  const st = state.stores[store];
  st.rows.set(String(row[st.keyPath]), JSON.parse(JSON.stringify(row)));
}

function makeEl(id) {
  return {
    id, innerHTML: "", textContent: "", hidden: false, value: "", dataset: {}, style: {},
    addEventListener() {}, removeEventListener() {}, focus() {}, setSelectionRange() {},
    querySelector() { return null; }, querySelectorAll() { return []; },
    setAttribute() {}, getAttribute() { return null; }, hasAttribute() { return false; },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  };
}

async function boot(opts) {
  const o = opts || {};
  const db = o.db || newDbState();
  const store = o.storage || {};
  const els = {};
  const el = (k) => els[k] || (els[k] = makeEl(k));
  const localStorage = {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  };
  const env = { db, store, els, confirmAnswer: true, confirms: [], exported: "", importBox: { files: [] }, importErr: makeEl("importErr") };
  const document = {
    getElementById: (id) => (id === "importFile" ? env.importBox : id === "importErr" ? env.importErr
      : String(id).startsWith("page-") ? el(id) : null),
    querySelector: (s) => (["#tabs", "#notices", "#asof", "#status", "#toast", "#modal"].includes(s) ? el(s) : null),
    querySelectorAll: () => [],
    addEventListener() {},
    createElement: () => ({ click() {}, style: {} }),
    body: { appendChild() {}, removeChild() {} },
    visibilityState: "visible", hidden: false,
  };
  const body = JSON.stringify(o.payload || LIVE);
  const fetch = async (url) => {
    if (String(url).startsWith("./scan_result.json")) {
      return { ok: true, status: 200, text: async () => body, json: async () => JSON.parse(body) };
    }
    return { ok: false, status: 404, text: async () => "", json: async () => ({}) };
  };
  class Blob { constructor(parts) { this.text = parts.join(""); } }
  const sandbox = {
    document, localStorage, fetch, navigator: {}, console, indexedDB: fakeIndexedDB(db),
    Blob, URL: { createObjectURL(b) { env.exported = b.text; return "blob:x"; }, revokeObjectURL() {} },
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    confirm: (msg) => { env.confirms.push(String(msg)); return env.confirmAnswer; },
    alert() {}, location: { reload() {}, href: "https://example.test/" },
    isSecureContext: false, addEventListener() {}, scrollTo() {},
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(APP_SRC, sandbox, { filename: "app.js" });
  env.YT = sandbox.YT;
  for (let i = 0; i < 800 && !env.YT.STATE.loadedAt; i++) await tick();
  env.modal = (fields) => {
    const m = el("#modal");
    const sink = {};
    m.querySelectorAll = (sel) => (sel === "input"
      ? Object.entries(fields).map(([name, value]) => ({ name, value, type: "text" })) : []);
    m.querySelector = (sel) => {
      const k = /data-err="([^"]+)"/.exec(sel);
      return k ? (sink[k[1]] || (sink[k[1]] = { textContent: "" })) : null;
    };
    env.errs = sink;
  };
  return env;
}

const today = () => new Date(Date.now() + 8 * 3600e3).toISOString().slice(0, 10);
const NTD = (n) => n * 100;
const JUNK = /NaN|undefined|\[object/;

(async () => {
  // === 1. validation =========================================================
  {
    const env = await boot();
    const Y = env.YT;
    const ctx = (list, extra) => Object.assign({ list: list || [], today: "2026-12-09", equityCents: 0, investedCents: 0 }, extra || {});
    const mv = (n, id) => ({ id: id || "m" + n, date: "2026-11-01", amount_cents: NTD(n), note: "", created_at: "2026-11-01 10:00" });
    const v = (kind, amount, date, list, extra, note) =>
      Y.validateMovement({ kind, amount, date: date === undefined ? "2026-12-09" : date, note: note || "" }, ctx(list, extra));

    let r = v("set", "300,000");
    ok("set 300,000 is accepted as +30,000,000 cents", r.ok && r.value.amount_cents === 30000000 && r.value.date === "2026-12-09" && r.warn === "", JSON.stringify(r));
    for (const bad of ["", "abc", "0", "-5", "1.5", "１２３", "9999", "100000001", "1e6", " "]) {
      ok("set refuses " + JSON.stringify(bad), v("set", bad).ok === false);
    }
    ok("set accepts the bounds 10,000 and 100,000,000", v("set", "10000").ok && v("set", "100000000").ok);
    ok("set refuses when a movement already exists", v("set", "50000", undefined, [mv(100000)]).ok === false);
    ok("add 1 is fine", v("add", "1", undefined, [mv(100000)]).ok);
    ok("add pushing the net over 100,000,000 is refused", v("add", "2", undefined, [mv(99999999)]).ok === false);
    ok("add 1 reaching exactly 100,000,000 is fine", v("add", "1", undefined, [mv(99999999)]).ok);
    r = v("reduce", "40000", undefined, [mv(100000)]);
    ok("reduce is stored negative", r.ok && r.value.amount_cents === NTD(-40000), JSON.stringify(r));
    ok("reduce more than the net is refused", v("reduce", "100001", undefined, [mv(100000)]).ok === false);
    ok("reduce to exactly zero is allowed", v("reduce", "100000", undefined, [mv(100000)]).ok === true);
    ok("reduce with nothing invested has no warning", v("reduce", "40000", undefined, [mv(100000)], { equityCents: NTD(100000), investedCents: 0 }).warn === "");
    r = v("reduce", "40000", undefined, [mv(100000)], { equityCents: NTD(100000), investedCents: NTD(80000) });
    ok("reduce below what is invested is allowed with a warning", r.ok && r.warn.includes("可用資金") && r.warn.includes("20,000"), JSON.stringify(r));
    ok("a bad date is refused", v("add", "100", "2026-02-30", [mv(1000)]).ok === false && v("add", "100", "12/09", [mv(1000)]).ok === false && v("add", "100", "", [mv(1000)]).ok === false);
    ok("a future date is refused", v("add", "100", "2026-12-10", [mv(1000)]).ok === false);
    ok("a 41-character note is refused", v("add", "100", undefined, [mv(1000)], {}, "x".repeat(41)).ok === false);
    ok("an unknown kind is refused", Y.validateMovement({ kind: "bogus", amount: "1", date: "2026-12-09" }, ctx([mv(1000)])).ok === false);
    ok("validateSlotsRisk keeps the slot and risk bounds",
       Y.validateSlotsRisk({ slots: "0", risk_pct: "1" }).ok === false && Y.validateSlotsRisk({ slots: "8", risk_pct: "5.01" }).ok === false &&
       Y.validateSlotsRisk({ slots: "20", risk_pct: "0.1" }).ok === true);
    ok("cleanMovement refuses cents, zero, a bad date and a long note",
       Y.cleanMovement({ id: "a", date: "2026-11-01", amount_cents: 15050, note: "", created_at: "" }) === null &&
       Y.cleanMovement({ id: "a", date: "2026-11-01", amount_cents: 0, note: "", created_at: "" }) === null &&
       Y.cleanMovement({ id: "a", date: "2026-13-01", amount_cents: 100, note: "", created_at: "" }) === null &&
       Y.cleanMovement({ id: "a", date: "2026-11-01", amount_cents: 100, note: "x".repeat(41), created_at: "" }) === null &&
       Y.cleanMovement({ id: "a", date: "2026-11-01", amount_cents: 100, note: "", created_at: "" }) !== null);
  }

  // === 2. the arithmetic =====================================================
  {
    const env = await boot();
    const Y = env.YT;
    const a = Y.capitalMath({ netCents: 50000000, realizedCents: 1234567, unrealizedCents: -234567,
      investedCents: 28000000, slots: 8, riskPct: 1.25 });
    eq("equity = net + realised (unrealised is not in it)", a.equityCents, 51234567);
    eq("available = equity - invested", a.availableCents, 23234567);
    eq("per slot = floor(equity / slots)", a.perSlotCents, 6404320);
    eq("risk budget = floor(equity x risk %)", a.riskCents, 640432);
    eq("pnl = realised + unrealised", a.pnlCents, 1000000);
    eq("account return = pnl / net, a simple rate", a.returnPct, 2);
    const neg = Y.capitalMath({ netCents: NTD(1000), realizedCents: NTD(-3000), unrealizedCents: 0, investedCents: 0, slots: 8, riskPct: 1 });
    ok("a negative equity gives a per-slot and a risk budget of 0, not a negative", neg.equityCents === NTD(-2000) && neg.perSlotCents === 0 && neg.riskCents === 0, JSON.stringify(neg));
    eq("no net, no return rate", Y.capitalMath({ netCents: 0, realizedCents: 0, unrealizedCents: 0, investedCents: 0, slots: 8, riskPct: 1 }).returnPct, null);

    // the account reads the books: one open position, one closed one with realised P&L
    Y.STATE.positions = [
      { position_id: "p1", stock_id: "9001", status: "open", open_shares: 1000, cost_basis: NTD(280000), realized_net: 0 },
      { position_id: "p2", stock_id: "9002", status: "closed", open_shares: 0, cost_basis: 0, realized_net: NTD(12000) },
    ];
    Y.STATE.marksByPos = {
      p1: [{ position_id: "p1", session_date: "2026-12-08", close_price: 29000, data_status: "current", total_book: NTD(-3000), total_gross: NTD(-2800), unrealized_book: NTD(-3000), day_pnl_gross: 0, net_if_liquidated: 0, price_source: "q" }],
      p2: [{ position_id: "p2", session_date: "2026-12-08", close_price: null, data_status: "current", total_book: NTD(12000), total_gross: NTD(12500), unrealized_book: 0, day_pnl_gross: 0, net_if_liquidated: null, price_source: "q" }],
    };
    await Y.commitMovements([{ id: "c1", date: "2026-11-01", amount_cents: NTD(500000), note: "", created_at: "2026-11-01 09:00" }]);
    const acc = Y.capitalAccount();
    ok("the account takes invested from open cost and realised from every non-void position",
       acc.netCents === NTD(500000) && acc.investedCents === NTD(280000) && acc.realizedCents === NTD(12000) &&
       acc.unrealizedCents === NTD(-3000) && acc.equityCents === NTD(512000) && acc.availableCents === NTD(232000),
       JSON.stringify(acc));
    eq("account return = (realised + unrealised) / net", acc.returnPct, 1.8);
    eq("slots used are the open positions", [acc.openCount, acc.slots], [1, 8]);
  }

  // === 3. sizing is unchanged without realised P&L, scaled by equity with it ==
  {
    const env = await boot();
    const Y = env.YT;
    const sched = Y.schedule("tw-equity-v1");
    let n = 0, same = 0;
    for (const capital of [50000, 100000, 300000, 1000000, 5000000]) {
      for (const slots of [3, 5, 8, 20]) {
        for (const risk of [0.1, 0.5, 1, 1.25, 2, 5]) {
          for (const [P, S] of [[10000, 8000], [37200, 29750], [1827500, 1462000], [5000, 4000], [250, 200]]) {
            const old = Y.sizePosition(P, S, { capital, slots, risk_pct: risk }, sched, { openCount: 2 });
            const neu = Y.sizePosition(P, S, { capital, capital_cents: capital * 100, slots, risk_pct: risk }, sched, { openCount: 2 });
            n++;
            if (JSON.stringify(old) === JSON.stringify(neu)) same++;
          }
        }
      }
    }
    ok("sizePosition with capital_cents = capital x 100 equals the old call, " + n + " cases", same === n && n > 500, same + "/" + n);
    const up = Y.sizePosition(10000, 8000, { capital: 300000, capital_cents: 30000000 + 123456, slots: 5, risk_pct: 1 }, sched, {});
    eq("a larger equity moves the per-slot and risk budgets", [up.budgetCents, up.riskCents], [Math.floor(30123456 / 5), Math.floor(30123456 * 100 / 10000)]);

    // through the card path: legacy sizing only (no movements), then realised P&L
    Y.saveSizing({ capital: 300000, slots: 5, risk_pct: 1 });
    const row = Y.listRowFor("8227");
    const s0 = Y.sizingFor(row);
    ok("legacy sizing (no movements) still buys 39 shares of 8227", s0 && s0.shares === 39, s0 && s0.shares);
    const direct = Y.sizePosition(s0.priceCents, s0.stopCents, { capital: 300000, slots: 5, risk_pct: 1 }, sched, { held: false, openCount: 0 });
    ok("sizingFor with zero realised P&L equals the old fixed-capital sizing, field for field",
       ["shares", "lots", "odd", "budgetShares", "riskShares", "budgetCents", "riskCents", "limit", "reason", "maxLossCents", "buyFeeCents"]
         .every((k) => s0[k] === direct[k]), JSON.stringify([s0.budgetCents, direct.budgetCents]));
    Y.STATE.positions = [{ position_id: "p2", stock_id: "9002", status: "closed", open_shares: 0, cost_basis: 0, realized_net: NTD(50000) }];
    Y.STATE.marksByPos = {};
    const s1 = Y.sizingFor(row);
    const want = Y.sizePosition(s0.priceCents, s0.stopCents, { capital: 300000, capital_cents: NTD(350000), slots: 5, risk_pct: 1 }, sched, { held: false, openCount: 0 });
    ok("with +NT$50,000 realised the per-slot amount is (300,000 + 50,000) / 5 and the shares follow",
       s1.budgetCents === NTD(70000) && s1.shares === want.shares && s1.shares > s0.shares, JSON.stringify([s1.budgetCents, s1.shares, s0.shares]));
    Y.STATE.positions = [{ position_id: "p2", stock_id: "9002", status: "closed", open_shares: 0, cost_basis: 0, realized_net: NTD(-400000) }];
    const s2 = Y.sizingFor(row);
    ok("a realised loss bigger than the net buys nothing and says so, no negative shares",
       s2.shares === 0 && s2.budgetCents === 0, JSON.stringify([s2.shares, s2.budgetCents]));
  }

  // === 4. migration ==========================================================
  {
    const db = newDbState();
    dbPutRaw(db, "meta", { key: "sizing", value: { capital_cents: 30000000, max_slots: 5, risk_pct: 1.5 }, updated_at: "2026-10-15 10:00" });
    const storage = {};
    let env = await boot({ db, storage });
    let Y = env.YT;
    let list = Y.capitalMovements();
    ok("an existing sizing capital becomes ONE initial movement", list.length === 1 && list[0].amount_cents === 30000000 && list[0].note === "初始投入", JSON.stringify(list));
    ok("its date is the day the sizing was saved", list[0].date === "2026-10-15", list[0].date);
    const id = list[0].id;
    ok("the row is stored in meta 'capital' as {v: 1, movements}", (() => {
      const r = dbRows(db, "meta").find((x) => x.key === "capital");
      return r && r.value.v === 1 && r.value.movements.length === 1 && r.value.movements[0].id === id;
    })());
    ok("slots and risk % survive and sizing.capital equals the net", (() => {
      const sz = Y.loadSizing();
      return sz.capital === 300000 && sz.slots === 5 && sz.risk_pct === 1.5;
    })());
    eq("running it again creates nothing", await Y.ensureCapital(), false);
    env = await boot({ db, storage });
    list = env.YT.capitalMovements();
    ok("a second boot finds the same single movement (idempotent)", list.length === 1 && list[0].id === id, JSON.stringify(list));
    ok("the sizing meta row is untouched in meaning", (() => {
      const r = dbRows(db, "meta").find((x) => x.key === "sizing");
      return r.value.capital_cents === 30000000 && r.value.max_slots === 5 && r.value.risk_pct === 1.5;
    })());

    // nothing saved: nothing invented
    env = await boot();
    ok("no sizing and no movements: no movement is invented", env.YT.capitalMovements().length === 0 && env.YT.capitalAccount().set === false);
    // movements win over a stale sizing capital
    const db2 = newDbState();
    dbPutRaw(db2, "meta", { key: "sizing", value: { capital_cents: 30000000, max_slots: 6, risk_pct: 1 }, updated_at: "2026-10-15 10:00" });
    dbPutRaw(db2, "meta", { key: "capital", value: { v: 1, movements: [
      { id: "a", date: "2026-10-15", amount_cents: 30000000, note: "初始投入", created_at: "x" },
      { id: "b", date: "2026-11-15", amount_cents: 20000000, note: "", created_at: "y" }] }, updated_at: "z" });
    env = await boot({ db: db2 });
    ok("a stale sizing capital is brought equal to the net of the movements", env.YT.loadSizing().capital === 500000 && env.YT.loadSizing().slots === 6, JSON.stringify(env.YT.loadSizing()));
    // every movement deleted: the old sizing capital must not come back as a new one
    await env.YT.commitMovements([]);
    env = await boot({ db: db2 });
    ok("after deleting every movement the old capital is not re-created", env.YT.capitalMovements().length === 0 && env.YT.capitalAccount().set === false && env.YT.loadSizing().slots === 6,
       JSON.stringify([env.YT.capitalMovements(), env.YT.loadSizing()]));
  }

  // === 5. the actions through the real forms, and a reload ==================
  {
    const db = newDbState();
    const storage = {};
    let env = await boot({ db, storage });
    let Y = env.YT;
    const D = today();
    env.modal({ amount: "400,000", date: D, note: "", slots: "6", risk_pct: "1" });
    await Y.saveCapitalForm("set");
    ok("first-time set creates the first movement and keeps the slot setting",
       Y.capitalMovements().length === 1 && Y.capitalAccount().netCents === NTD(400000) && Y.loadSizing().slots === 6 && Y.loadSizing().capital === 400000,
       JSON.stringify([Y.capitalMovements(), Y.loadSizing()]));
    env.modal({ amount: "abc", date: D, note: "", slots: "6", risk_pct: "1" });
    await Y.saveCapitalForm("set");
    ok("a bad amount shows an error and saves nothing", Y.capitalMovements().length === 1 && env.errs.amount && env.errs.amount.textContent.length > 0, JSON.stringify(env.errs));
    env.modal({ amount: "100000", date: D, note: "加碼" });
    await Y.saveCapitalForm("add");
    eq("add 100,000 -> net 500,000", Y.capitalAccount().netCents, NTD(500000));
    env.modal({ amount: "10000000", date: D, note: "" });
    await Y.saveCapitalForm("reduce");
    ok("a reduction larger than the net is refused", Y.capitalAccount().netCents === NTD(500000) && /超過/.test(env.errs.amount.textContent), env.errs.amount && env.errs.amount.textContent);
    env.modal({ amount: "50000", date: D, note: "" });
    await Y.saveCapitalForm("reduce");
    eq("reduce 50,000 -> net 450,000", Y.capitalAccount().netCents, NTD(450000));
    ok("no confirmation was needed while nothing is invested", env.confirms.length === 0);

    // a held position makes a deep reduction leave equity below invested
    Y.STATE.positions = [{ position_id: "p1", stock_id: "9001", status: "open", open_shares: 1000, cost_basis: NTD(300000), realized_net: 0 }];
    env.modal({ amount: "300000", date: D, note: "" });
    env.confirmAnswer = false;
    await Y.saveCapitalForm("reduce");
    ok("a reduction below what is invested asks first, and 'no' saves nothing", env.confirms.length === 1 && env.confirms[0].includes("可用資金") && Y.capitalAccount().netCents === NTD(450000), env.confirms[0]);
    env.confirmAnswer = true;
    await Y.saveCapitalForm("reduce");
    ok("'yes' saves it: allowed, with available cash now negative",
       Y.capitalAccount().netCents === NTD(150000) && Y.capitalAccount().availableCents === NTD(-150000), JSON.stringify(Y.capitalAccount()));
    Y.STATE.page = "today"; Y.render();
    const today1 = env.els["page-today"].innerHTML;
    ok("the overview shows the negative available cash as a warning, not an error", today1.includes("可用資金是負的") && today1.includes("cap-bar over"));

    // delete: one that would push the net below zero is refused; a safe one needs the confirmation
    const ids = Y.capitalMovements().map((m) => m.id);
    const first = Y.capitalMovements().find((m) => m.amount_cents === NTD(400000));
    env.confirms.length = 0;
    await Y.deleteMovement(first.id);
    ok("deleting the 400,000 deposit would leave a negative net: refused, nothing changes",
       Y.capitalMovements().length === ids.length && env.confirms.length === 0);
    const add = Y.capitalMovements().find((m) => m.amount_cents === NTD(100000));
    env.confirmAnswer = false;
    await Y.deleteMovement(add.id);
    ok("a deletion not confirmed deletes nothing", Y.capitalMovements().length === ids.length && env.confirms.length === 1);
    env.confirmAnswer = true;
    await Y.deleteMovement(add.id);
    ok("a confirmed deletion removes exactly that entry", Y.capitalMovements().length === ids.length - 1 &&
       !Y.capitalMovements().some((m) => m.id === add.id) && Y.capitalAccount().netCents === NTD(50000), JSON.stringify(Y.capitalMovements().map((m) => m.amount_cents)));

    // reload from the same storage
    const before = JSON.stringify(Y.capitalMovements());
    const sizingBefore = JSON.stringify(Y.loadSizing());
    env = await boot({ db, storage });
    ok("a reload finds the movements and the slot setting again", JSON.stringify(env.YT.capitalMovements()) === before && JSON.stringify(env.YT.loadSizing()) === sizingBefore,
       JSON.stringify(env.YT.capitalMovements()) + " vs " + before);
    ok("and the sizing mirror equals the net", env.YT.loadSizing().capital * 100 === env.YT.capitalAccount().netCents);
  }

  // === 6. export and import ==================================================
  {
    const db = newDbState();
    const storage = {};
    const env = await boot({ db, storage });
    const Y = env.YT;
    dbPutRaw(db, "positions", { position_id: "pos-1", stock_id: "9001", stock_name: "測試股", status: "open", open_shares: 1000, origin: "manual" });
    dbPutRaw(db, "executions", { execution_id: "ex-1", position_id: "pos-1", side: "BUY", session_date: "2026-12-01", shares: 1000, price_cents: 10000, fee_cents: 14, tax_cents: 0, is_current: 1, idempotency_key: "k1" });
    dbPutRaw(db, "meta", { key: "gh_dispatch_token", value: "github_pat_SECRETSECRETSECRET00000", updated_at: "x" });
    dbPutRaw(db, "meta", { key: "auto_dispatch", value: { session: "2026-12-01", count: 1 }, updated_at: "x" });
    env.modal({ amount: "300000", date: "2026-11-02", note: "初始投入", slots: "8", risk_pct: "1" });
    await Y.saveCapitalForm("set");
    env.modal({ amount: "80000", date: "2026-11-20", note: "" });
    await Y.saveCapitalForm("add");
    await Y.exportBackup();
    const out = JSON.parse(env.exported);
    const capRow = out.meta.find((m) => m.key === "capital");
    ok("the export carries the movements", capRow && capRow.value.v === 1 && capRow.value.movements.length === 2 &&
       capRow.value.movements.map((m) => m.amount_cents).join() === "30000000,8000000", JSON.stringify(capRow));
    ok("and the sizing row, but never the private meta", out.meta.some((m) => m.key === "sizing") &&
       !out.meta.some((m) => m.key === "gh_dispatch_token" || m.key === "auto_dispatch") && !env.exported.includes("SECRETSECRET"));
    ok("the positions and executions are in it untouched", out.positions.length === 1 && out.executions.length === 1 && out.executions[0].price_cents === 10000);

    const importInto = async (text, db2) => {
      const e2 = await boot({ db: db2 || newDbState() });
      e2.importBox.files = [{ text: async () => text }];
      await e2.YT.runImport();
      for (let i = 0; i < 5; i++) await tick();
      return e2;
    };
    // round trip
    let e2 = await importInto(env.exported);
    ok("round trip: the movements arrive as exported", JSON.stringify(e2.YT.capitalMovements()) === JSON.stringify(Y.capitalMovements()), JSON.stringify(e2.YT.capitalMovements()));
    ok("round trip: net, slots and the sizing mirror agree", e2.YT.capitalAccount().netCents === NTD(380000) && e2.YT.loadSizing().capital === 380000 && e2.YT.loadSizing().slots === 8);
    ok("round trip: the position and its fill are there", dbRows(e2.db, "positions").length === 1 && dbRows(e2.db, "executions").length === 1);
    ok("round trip: the private meta did not travel", !dbRows(e2.db, "meta").some((m) => m.key === "gh_dispatch_token"));
    // importing the same file again changes nothing
    e2.importBox.files = [{ text: async () => env.exported }];
    await e2.YT.runImport();
    ok("importing twice does not duplicate a movement", e2.YT.capitalMovements().length === 2 && dbRows(e2.db, "positions").length === 1);

    // an old backup: no capital row at all
    const old = JSON.parse(env.exported);
    old.meta = old.meta.filter((m) => m.key !== "capital");
    e2 = await importInto(JSON.stringify(old));
    let list = e2.YT.capitalMovements();
    ok("an old-format backup imports cleanly and yields one 初始投入 movement for its sizing capital",
       list.length === 1 && list[0].amount_cents === 38000000 && list[0].note === "初始投入", JSON.stringify(list));
    ok("...and its error box stays empty", e2.importErr.textContent === "", e2.importErr.textContent);
    // importing that old backup again still gives exactly one
    e2.importBox.files = [{ text: async () => JSON.stringify(old) }];
    await e2.YT.runImport();
    ok("...and a second import of it does not add another", e2.YT.capitalMovements().length === 1);
    // an old backup with no sizing either
    const bare = JSON.parse(env.exported);
    bare.meta = bare.meta.filter((m) => m.key !== "capital" && m.key !== "sizing");
    e2 = await importInto(JSON.stringify(bare));
    ok("a backup with no capital at all imports with no movement", e2.YT.capitalMovements().length === 0 && e2.importErr.textContent === "");

    // bad movements reject the whole file before anything is written
    const bad = (mut) => {
      const o = JSON.parse(env.exported);
      mut(o.meta.find((m) => m.key === "capital").value.movements);
      return JSON.stringify(o);
    };
    for (const [name, mut] of [
      ["cents in an amount", (ms) => { ms[0].amount_cents = 15050; }],
      ["a zero amount", (ms) => { ms[0].amount_cents = 0; }],
      ["a string amount", (ms) => { ms[0].amount_cents = "30000000"; }],
      ["a bad date", (ms) => { ms[0].date = "2026-02-30"; }],
      ["a missing id", (ms) => { delete ms[0].id; }],
      ["a duplicate id", (ms) => { ms[1].id = ms[0].id; }],
      ["an absurd amount", (ms) => { ms[0].amount_cents = 100000000 * 100 * 2; }],
    ]) {
      const e3 = await importInto(bad(mut));
      ok("import refuses " + name + " and writes nothing", /投入紀錄/.test(e3.importErr.textContent) &&
         dbRows(e3.db, "positions").length === 0 && e3.YT.capitalMovements().length === 0, e3.importErr.textContent);
    }
    const e4 = await importInto(JSON.stringify(Object.assign(JSON.parse(env.exported), { meta: [{ key: "capital", value: { v: 1, movements: "x" } }] })));
    ok("import refuses a capital row that is not a list", /投入紀錄/.test(e4.importErr.textContent));
    // a net of zero (every movement deleted) exports and imports
    await Y.commitMovements([]);
    await Y.exportBackup();
    e2 = await importInto(env.exported);
    ok("an exported empty account (net 0) imports cleanly", e2.importErr.textContent === "" && e2.YT.capitalMovements().length === 0 && e2.YT.loadSizing().slots === 8,
       e2.importErr.textContent);
  }

  // === 7. the screens ========================================================
  {
    const env = await boot();
    const Y = env.YT;
    const pages = () => {
      const o = {};
      for (const id of ["today", "picks", "positions", "perf", "research"]) {
        Y.STATE.page = id; Y.render(); o[id] = env.els["page-" + id].innerHTML;
      }
      o.tabs = env.els["#tabs"].innerHTML;
      o.notices = env.els["#notices"].innerHTML;
      return o;
    };
    let p = pages();
    ok("unset: the overview leads with the set-amount prompt", p.today.includes("還沒有設定預計投入金額") && p.today.includes('data-act="cap-set"') &&
       p.today.indexOf("還沒有設定預計投入金額") < p.today.indexOf("今天要做的事"));
    ok("unset: the buyable card says no size can be computed and offers to set one", Y.pickCard(Y.listRowFor("8227"), "buy").includes("尚未設定資金"));
    ok("the last tab is 更多, not 研究", p.tabs.includes(">更多<") && !p.tabs.includes(">研究<"));
    ok("every notice is one folded chip in the header, never stacked banners",
       p.notices === "" || (/^<details class="fold alerts/.test(p.notices) && (p.notices.match(/<details/g) || []).length === 1), p.notices.slice(0, 200));
    for (const k of Object.keys(p)) ok("unset: no junk on " + k, !JUNK.test(p[k].replace(/data-[a-z]+="[^"]*"/g, "")), (p[k].match(JUNK) || [])[0]);

    env.modal({ amount: "500000", date: today(), note: "", slots: "8", risk_pct: "1" });
    await Y.saveCapitalForm("set");
    p = pages();
    const t = p.today;
    ok("set: the capital card shows the equity, the bar, slots, per-slot and the three buttons",
       t.includes("帳戶權益") && t.includes("NT$ 500,000") && t.includes("cap-bar") && t.includes("0 / 8") && t.includes("每格資金") &&
       t.includes("NT$ 62,500") && t.includes('data-act="cap-add"') && t.includes('data-act="cap-reduce"') && t.includes('data-act="cap-log"'), "");
    ok("set: the order is status, to-do, capital, P&L, gate", (() => {
      const i = ["statusline", "今天要做的事", 'class="sec cap"', 'class="card pnl"', "<h2>大盤</h2>"].map((s) => t.indexOf(s));
      return i.every((x) => x >= 0) && i.every((x, k) => k === 0 || x > i[k - 1]);
    })(), "");
    const pnl = t.slice(t.indexOf('class="card pnl"'));
    ok("set: the P&L card leads with the book total and the account return, then today and realised",
       pnl.indexOf("帳面總損益") < pnl.indexOf("帳戶報酬率") && pnl.indexOf("帳戶報酬率") < pnl.indexOf("今日損益") && pnl.indexOf("今日損益") < pnl.indexOf("已實現淨損益"));
    ok("set: every definition has a one-line gloss", ["淨投入", "帳戶權益", "已投入", "可用資金", "每格資金", "帳戶報酬率"].every((k) => t.includes(k)) &&
       t.includes("簡單比率，沒有依投入時間加權") && t.includes("不含未實現"));
    ok("set: the buyable card carries the suggested shares on its face", /<div class="suggest"><span class="sg-n">建議股數 \d+ 股/.test(Y.pickCard(Y.listRowFor("8227"), "buy")));
    ok("set: the perf page opens with the account section", p.perf.indexOf("淨投入") >= 0 && p.perf.indexOf("淨投入") < (p.perf.indexOf("系統訊號紀錄") < 0 ? 1e9 : p.perf.indexOf("系統訊號紀錄")) && p.perf.includes("投入紀錄"));
    ok("set: the 更多 page has the capital block, the backup buttons and the folded data status",
       p.research.indexOf("資料更新") < p.research.indexOf("資金與格數") && p.research.indexOf("資金與格數") < p.research.indexOf("備份與費率") &&
       p.research.includes('data-act="export"') && p.research.includes("建議紀錄（meta.rec）"));
    ok("set: the positions page no longer shows the long backup banner but still links to 更多", !p.positions.includes("IndexedDB") && p.positions.includes('data-page="research"'));
    for (const k of Object.keys(p)) ok("set: no junk on " + k, !JUNK.test(p[k].replace(/data-[a-z]+="[^"]*"/g, "")), (p[k].match(JUNK) || [])[0]);
    Y.openCapitalLog();
    ok("the log lists the movements with a delete button each", env.els["#modal"].innerHTML.includes('data-act="cap-del"') && env.els["#modal"].innerHTML.includes("增加 NT$500,000"));
  }

  if (failures.length) {
    console.log("FAIL " + failures.length + " (pass " + pass + ")");
    for (const f of failures) console.log("  - " + f);
    process.exit(1);
  }
  console.log("PASS " + pass);
})().catch((e) => { console.log("ERROR " + (e && e.stack || e)); process.exit(2); });
