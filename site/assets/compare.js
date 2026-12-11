// Compare Cities: two cities side by side, county totals and a city-by-city table, from data/compare-cities.json.
// Every number comes from that file (pipeline/compare_cities.py); this page only picks, sums and ranks.
import { asOfLine, clear, date, el, fail, getJSON, num, params, place, segmented, setParams } from "./common.js";

const p = params();
const state = { a: p.get("a"), b: p.get("b"), size: p.get("size") || "1_6", scope: p.get("scope") || "regular",
  open: new Set((p.get("open") || "").split(",").filter(Boolean)), sort: { key: "active", dir: "desc" } };
let D;

const F = (name) => D.fields.indexOf(name);
const signed = (n) => (n == null ? "not available" : n === 0 ? "0" : `${n > 0 ? "+" : "−"}${num(Math.abs(n))}`);
const cityLabel = (key) => { const c = D.cities[key]; return c ? `${c.city} (${place(c.county)})` : key; };

/** The stored numbers for one city in the current scope and size, as an object (zeros when none). */
export function values(data, key, scope, size) {
  const v = data.cities[key]?.values[`${scope}|${size}`];
  const out = {};
  data.fields.forEach((f, i) => { out[f] = v ? v[i] : (f.startsWith("active_") ? 0 : 0); });
  for (const c of data.comparisons) if (!c.date) out[`active_${c.id}`] = null;
  return out;
}

/** Rank by active homes among cities CDSS lists in the same county; ties share a rank. */
export function rankInCounty(data, key, scope, size) {
  const county = data.cities[key]?.county;
  const n = values(data, key, scope, size).active;
  const peers = Object.keys(data.cities).filter((k) => data.cities[k].county === county)
    .map((k) => values(data, k, scope, size).active).filter((x) => x > 0);
  return n > 0 ? { rank: 1 + peers.filter((x) => x > n).length, of: peers.length } : { rank: null, of: peers.length };
}

/** County totals: the sum of its cities (CDSS county label). */
export function countyTotals(data, county, scope, size) {
  const t = Object.fromEntries(data.fields.map((f) => [f, 0]));
  for (const [k, c] of Object.entries(data.cities)) {
    if (c.county !== county) continue;
    const v = values(data, k, scope, size);
    for (const f of data.fields) if (v[f] != null && t[f] != null) t[f] += v[f]; else t[f] = null;
  }
  return t;
}

function cityOptions(selected) {
  const byCounty = {};
  for (const [k, c] of Object.entries(D.cities)) (byCounty[c.county] ||= []).push([k, c.city]);
  return el("select", { onchange: null }, Object.keys(byCounty).sort().map((county) =>
    el("optgroup", { label: `${place(county)} County` }, byCounty[county].sort((x, y) => x[1].localeCompare(y[1]))
      .map(([k, name]) => el("option", { value: k, selected: k === selected, text: `${name} (${place(county)})` })))));
}

function picker(label, key, which) {
  const s = cityOptions(key);
  s.addEventListener("change", (e) => { state[which] = e.target.value; render(); });
  return el("label", { class: "control" }, el("span", { text: label }), s);
}

function compText(c) { return c.date ? `vs. ${date(c.date)} (${c.days} days earlier)` : `vs. about ${c.target_days} days earlier`; }

function renderControls() {
  clear(document.getElementById("controls"),
    picker("First city", state.a, "a"), picker("Second city", state.b, "b"),
    segmented("size", "Licensed capacity", D.bands.map((b) => [b.id, b.id === "all" ? b.label : `${b.label} residents`]), state.size, (v) => { state.size = v; render(); }),
    segmented("scope", "Facility types", Object.entries(D.scopes), state.scope, (v) => { state.scope = v; render(); }));
}

function renderPair() {
  const A = values(D, state.a, state.scope, state.size), B = values(D, state.b, state.scope, state.size);
  const ra = rankInCounty(D, state.a, state.scope, state.size), rb = rankInCounty(D, state.b, state.scope, state.size);
  const head = el("tr", {}, el("th", { scope: "col", text: "" }), el("th", { scope: "col", class: "num", text: cityLabel(state.a) }),
    el("th", { scope: "col", class: "num", text: cityLabel(state.b) }), el("th", { scope: "col", class: "num", text: "Difference" }));
  const row = (label, a, b, fmt = num, diff = true) => el("tr", {}, el("th", { scope: "row", text: label }),
    el("td", { class: "num", text: fmt(a) }), el("td", { class: "num", text: fmt(b) }),
    el("td", { class: "num", text: diff && a != null && b != null ? signed(b - a) : "" }));
  const rows = [
    row("Active licensed homes", A.active, B.active),
    row("Licensed capacity (residents)", A.capacity, B.capacity),
    row("Pending applications (not counted as active)", A.pending, B.pending),
    row("Rank in its county, by active homes", ra.rank, rb.rank, (r) => (r == null ? "—" : `#${r}`), false),
  ];
  for (const c of D.comparisons) {
    const k = `active_${c.id}`;
    rows.push(row(`Net change in active homes ${compText(c)}`, A[k] == null ? null : A.active - A[k], B[k] == null ? null : B.active - B[k], signed, false));
  }
  clear(document.querySelector("#pair-table thead"), head);
  clear(document.querySelector("#pair-table tbody"), rows);
  const d = B.active - A.active;
  const [hi, lo] = d >= 0 ? [state.b, state.a] : [state.a, state.b];
  document.getElementById("summary").textContent = d === 0
    ? `${cityLabel(state.a)} and ${cityLabel(state.b)} have the same number of active homes (${num(A.active)}).`
    : `${cityLabel(hi)} has ${num(Math.abs(d))} more active licensed homes than ${cityLabel(lo)} (${num(Math.max(A.active, B.active))} vs. ${num(Math.min(A.active, B.active))}).`;
  const na = D.comparisons.filter((c) => !c.date).map((c) => c.reason);
  if (na.length) document.getElementById("summary").append(el("span", { class: "note", text: ` ${na.join(" ")}` }));
}

function renderLicensing() {
  const w = D.licensing_window;
  document.getElementById("lic-note").textContent =
    `License records with a License First Date from ${date(w.start)} to ${date(w.end)}, in any current status, split by what the ` +
    `CDSS files show at the same street address. "Apparent new site": no other license record found there. "Prior license at the ` +
    `address": another license was there first. "Unclear": the address is incomplete, or a similar address has another license. ` +
    `A new license number is not confirmed as a new opening, a purchase or an ownership change.`;
  const cols = [["licensed_12m", "Dated license records"], ["new_site", "Apparent new sites"], ["prior_address", "Prior license at the address"], ["unclear", "Unclear"]];
  clear(document.querySelector("#lic-table thead"), el("tr", {}, el("th", { scope: "col", text: "City" }), cols.map(([, l]) => el("th", { scope: "col", class: "num", text: l }))));
  clear(document.querySelector("#lic-table tbody"), [state.a, state.b].map((k) => {
    const v = values(D, k, state.scope, state.size);
    return el("tr", {}, el("th", { scope: "row", text: cityLabel(k) }), cols.map(([f]) => el("td", { class: "num", text: num(v[f]) })));
  }));
}

const TABLE_COLS = () => [["active", "Active homes"], ["capacity", "Licensed capacity"], ["pending", "Pending apps"],
  ...D.comparisons.map((c) => [`chg_${c.id}`, c.date ? `Change since ${date(c.date).replace(/, \d{4}$/, "")}` : `~${c.target_days}-day change`]),
  ["licensed_12m", "Licensed, last 12 mo."], ["new_site", "Apparent new sites"], ["prior_address", "Prior license at address"], ["unclear", "Unclear"]];
function cells(v) {
  const out = { ...v };
  for (const c of D.comparisons) out[`chg_${c.id}`] = v[`active_${c.id}`] == null ? null : v.active - v[`active_${c.id}`];
  return TABLE_COLS().map(([f]) => el("td", { class: "num", text: f.startsWith("chg_") ? signed(out[f]) : num(out[f]) }));
}

// One row per focus county; tapping it opens that county's cities inline (several can be open at once).
function renderCounties() {
  const cols = TABLE_COLS();
  clear(document.querySelector("#county-table thead"), el("tr", {},
    el("th", { scope: "col", text: "County (CDSS county label) — tap to see its cities" }), cols.map(([, l]) => el("th", { scope: "col", class: "num", text: l }))));
  const rows = [];
  for (const c of D.focus_counties) {
    const open = state.open.has(c);
    const id = `cities-${c.replace(/\W+/g, "-").toLowerCase()}`;
    const toggle = () => { open ? state.open.delete(c) : state.open.add(c); render(); document.getElementById(`btn-${id}`)?.focus(); };
    rows.push(el("tr", { class: `county-row${open ? " open" : ""}`, onclick: (e) => { if (e.target.tagName !== "BUTTON") toggle(); } },
      el("th", { scope: "row" }, el("button", { type: "button", class: "county-toggle", id: `btn-${id}`, "aria-expanded": String(open), "aria-controls": id, onclick: toggle },
        el("span", { class: "caret", "aria-hidden": "true", text: open ? "▾" : "▸" }), `${place(c)} County`)),
      cells(countyTotals(D, c, state.scope, state.size))));
    if (open) rows.push(el("tr", { class: "county-detail", id }, el("td", { colspan: String(cols.length + 1) }, cityTable(c))));
  }
  clear(document.querySelector("#county-table tbody"), rows);
}

const sortValue = (row, key) => {
  if (key === "city") return row.label;
  const v = row.v[key];
  return v == null ? -Infinity : v;
};

/** Every CDSS-reported city in the county (plus verified zero cities), sortable; "City unknown" and the total stay at the bottom. */
export function cityRows(data, county, scope, size) {
  const rows = [], unknown = [];
  for (const [k, c] of Object.entries(data.cities)) {
    if (c.county !== county) continue;
    const v = values(data, k, scope, size);
    for (const x of data.comparisons) v[`chg_${x.id}`] = v[`active_${x.id}`] == null ? null : v.active - v[`active_${x.id}`];
    (c.unknown ? unknown : rows).push({ key: k, label: c.city, v, unknown: !!c.unknown });
  }
  for (const z of data.zero_cities.filter((z) => z.county === county)) {
    const v = Object.fromEntries(data.fields.map((f) => [f, 0]));
    for (const x of data.comparisons) v[`chg_${x.id}`] = null;
    rows.push({ key: null, label: z.city, v, zero: true });
  }
  return { rows, unknown };
}

function cityTable(county) {
  const cols = TABLE_COLS();
  const { rows, unknown } = cityRows(D, county, state.scope, state.size);
  const { key, dir } = state.sort;
  rows.sort((x, y) => {
    const a = sortValue(x, key), b = sortValue(y, key);
    const c = typeof a === "string" ? a.localeCompare(b) : a - b;
    return (dir === "asc" ? c : -c) || x.label.localeCompare(y.label);
  });
  const sortHead = (k, label, cls) => {
    const on = key === k;
    return el("th", { scope: "col", class: cls, "aria-sort": on ? (dir === "asc" ? "ascending" : "descending") : null },
      el("button", { type: "button", class: "sort", onclick: () => { state.sort = { key: k, dir: on && dir === "desc" ? "asc" : (on ? "desc" : (k === "city" ? "asc" : "desc")) }; render(); } },
        label));
  };
  const fmt = (f, v) => (f.startsWith("chg_") ? signed(v) : num(v));
  const line = (r, extra) => {
    const picked = r.key && (r.key === state.a || r.key === state.b);
    return el("tr", { class: [picked ? "hl" : "", r.unknown ? "unknown" : ""].join(" ").trim() || null },
      el("th", { scope: "row" }, r.label, r.zero ? el("small", { text: " (verified zero)" }) : null, extra),
      cols.map(([f]) => el("td", { class: "num", text: r.zero && f.startsWith("chg_") ? "—" : fmt(f, r.v[f]) })),
      el("td", {}, r.key && !r.unknown
        ? el("button", { type: "button", class: `pick${picked ? " on" : ""}`, "aria-pressed": String(!!picked), disabled: picked,
            "aria-label": `${picked ? "Comparing" : "Compare"} ${r.label}`, onclick: () => pick(r.key) }, picked ? "Comparing" : "Compare")
        : null));
  };
  const body = rows.map((r) => line(r));
  for (const u of unknown) body.push(line(u, el("small", { text: " (no usable city in the CDSS address)" })));
  const total = countyTotals(D, county, state.scope, state.size);
  return el("div", { class: "table-wrap nested" }, el("table", { class: "cmp-wide city-table" },
    el("caption", { class: "skip", text: `Cities in ${place(county)} County` }),
    el("thead", {}, el("tr", {}, sortHead("city", "City (CDSS mailing city)"), cols.map(([f, l]) => sortHead(f, l, "num")), el("th", { scope: "col", text: "" }))),
    el("tbody", {}, body),
    el("tfoot", {}, el("tr", {}, el("th", { scope: "row", text: `${place(county)} County total` }), cells(total), el("td", {})))));
}

/** Put a city into the comparison: it becomes the second city and the previous second city moves to first. */
function pick(key) {
  if (key === state.a || key === state.b) return;
  state.a = state.b; state.b = key;
  render();
  const s = document.getElementById("pair-h");
  s.scrollIntoView({ behavior: "smooth", block: "start" });
  document.getElementById("summary").prepend(el("span", { class: "picked", role: "status", text: `Now comparing ${cityLabel(state.a)} and ${cityLabel(state.b)}. ` }));
}

function zeroNote() {
  const skipped = Object.entries(D.zero_cities_skipped || {});
  const base = `"Verified zero" rows are incorporated cities (U.S. Census list) where no active RCFE of any size lists the city and none is located within its limits.`;
  if (!skipped.length) return base;
  return `${base} Not shown this week for ${skipped.map(([c, n]) => `${place(c)} (${num(n)} active ${n === 1 ? "home" : "homes"} not yet placed on the map)`).join(", ")}: until every home in a county has a location, a city with no listing can't be confirmed as having none.`;
}

function renderNotes() {
  const c = D.coverage;
  clear(document.getElementById("notes"),
    el("h2", { text: "About these numbers" }),
    el("ul", {},
      el("li", { text: "Active licensed homes: Facility Status Licensed or On Probation. Pending applications are shown separately and are not counted as active." }),
      el("li", { text: "Licensed capacity is the number of residents each home is licensed for, from the CDSS file." }),
      el("li", { text: "Cities are the city in each home's CDSS mailing address, matched together with its CDSS county label, so two cities with the same name in different counties are kept apart. A mailing city is not the same as city limits: a home outside a city can carry that city's name." }),
      el("li", { text: "Tap a county to see every city CDSS lists there. \"City unknown\" holds homes whose CDSS address has no usable city, so the city rows add up to the county total. Compare puts a city into the side-by-side view above." }),
      el("li", { text: zeroNote() }),
      el("li", { text: `Net changes compare the saved weekly CDSS files themselves. ${D.comparisons.map((x) => x.date ? `About ${x.target_days} days: the file dated ${date(x.date)} (${x.days} days earlier).` : `About ${x.target_days} days: ${x.reason}`).join(" ")} License issue dates are never used to estimate missing history.` }),
      el("li", { text: `Address history checks ${num(c.license_records_checked)} license records in ${c.snapshots.length} saved CDSS files (${date(c.snapshots[0])} to ${date(c.snapshots.at(-1))}). Closed licenses in those files go back to ${date(c.oldest_closed_date_in_files)}, so an older license at the same address may not appear, and an "apparent new site" may have had a license before then.` }),
      el("li", { text: "Address matching is done privately on the full CDSS records; this page shows only counts. Street addresses, administrator names and phone numbers are never published." }),
      el("li", { text: D.note }),
    ));
}

function render() {
  setParams({ a: state.a, b: state.b, size: state.size === "1_6" ? "" : state.size, scope: state.scope === "regular" ? "" : state.scope, open: [...state.open].join(",") });
  document.getElementById("subtitle").textContent =
    `CDSS licensing file dated ${date(D.as_of)} · ${D.scopes[state.scope]} · ${state.size === "all" ? "all sizes" : `licensed for ${D.bands.find((b) => b.id === state.size).label} residents`}.`;
  renderControls(); renderPair(); renderLicensing(); renderCounties(); renderNotes();
}

async function main() {
  try {
    D = await getJSON("compare-cities.json");
  } catch (e) {
    fail(document.querySelector("#pair-table tbody"), e);
    return;
  }
  asOfLine(D);
  const valid = (k) => (k && D.cities[k] ? k : null);
  state.a = valid(state.a) || D.defaults[0];
  state.b = valid(state.b) || D.defaults[1];
  if (!D.scopes[state.scope]) state.scope = "regular";
  if (!D.bands.some((b) => b.id === state.size)) state.size = "1_6";
  render();
}

if (typeof document !== "undefined") main();
