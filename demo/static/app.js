// The operator's page. FOR DEMONSTRATION ONLY.
// What a device sent is untrusted: everything goes to the page as text, by
// el() below. Nothing here uses innerHTML, and the page's policy allows no
// script but this file.
"use strict";

const main = document.getElementById("main");
const MOST_POINTS = 300;
let session = null;
let timer = null;
let fleet = { held: false, last: null, untold: 0 };     // the whole fleet's hold, asked for with every page
let view = 0;       // counts the pages shown, so an answer for the one before is dropped

function el(tag, attributes, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attributes || {})) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (typeof v === "boolean") e[k] = v;
    else e.setAttribute(k, v);
  }
  e.append(...children.filter((c) => c !== null && c !== undefined).map((c) => (c instanceof Node ? c : String(c))));
  return e;
}
function svg(tag, attributes, text) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attributes)) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  return e;
}

async function api(method, path, body) {
  const r = await fetch("/api/v1" + path, {
    method,
    headers: { "Content-Type": "application/json", ...(session ? { "X-CSRF-Token": session.csrf } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const answer = r.status === 204 ? null : await r.json();
  if (r.status === 401 && session) { session = null; route(); }
  if (!r.ok) throw new Error(answer.error || `Error ${r.status}`);
  return answer;
}

let toastTimer;
function toast(text) {
  const t = document.getElementById("toast");
  t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, 6000);
}
// Runs what a button does, and says why if it can't.
const doing = (what) => async (event) => {
  event.preventDefault();
  const button = event.submitter || event.currentTarget;
  button.disabled = true;
  try { await what(); } catch (e) { toast(e.message); } finally { button.disabled = false; }
};
// A request to the worker: ask, then follow it until it is done.
async function ask(method, path, body, done) {
  const { id } = await api(method, path, body);
  for (let i = 0; i < 40; i++) {
    const r = await api("GET", `/requests/${id}`);
    if (r.state === "done") { toast(done); return refresh(); }
    if (r.state === "failed") throw new Error(r.result);
    await new Promise((ok) => setTimeout(ok, 250));
  }
  throw new Error("The worker hasn't done it yet. It stays asked for");
}

const time = (t) => (t ? new Date(t).toLocaleString() : "never");
const state = (kind, text) => el("span", { class: `state ${kind}` }, text);
// While the whole fleet is held, `access` is what each device has again afterwards.
const access = (d) => (fleet.held && d.access === "released" ? state("warn", "Held with the fleet")
  : state({ released: "good", limited: "warn", blocked: "bad" }[d.access], { released: "Released", limited: "Held", blocked: "Shut out" }[d.access]));
// Of a site's device, its gateway's connection. Which devices aren't there themselves, the site says after five minutes: sitesPage().
const connection = (d) => (d.via === null ? state(d.online ? "good" : "", d.online ? "Connected" : "Not connected")
  : el("span", {}, state(d.online ? "good" : "", d.online ? "By " : "Not connected. It came by "), link(d.via)));
const link = (serial) => el("a", { href: `#/device/${encodeURIComponent(serial)}` }, serial);
const table = (heads, rows, none) => (rows.length
  ? el("table", {}, el("thead", {}, el("tr", {}, ...heads.map((h) => el("th", { scope: "col" }, h)))),
    el("tbody", {}, ...rows.map((r) => el("tr", {}, ...r.map((c) => (c instanceof HTMLTableCellElement ? c : el("td", {}, c)))))))
  : el("p", { class: "quiet" }, none));
const when = (t) => el("td", { class: "time" }, time(t));

// Each part of a page is a section that is drawn again only when its data
// changed, so nobody loses a selection or what they were typing.
function part(title, draw) {
  const body = el("div");
  let last;
  return {
    node: el("section", {}, el("h2", {}, title), body),
    show(data) {
      const now = JSON.stringify([data, fleet.held]);
      if (now !== last) { last = now; body.replaceChildren(...[draw(data)].flat()); }
    },
  };
}
async function lookAtFleet() {
  if (session) fleet = await api("GET", "/fleet");
  const banner = document.getElementById("fleet-banner"), f = fleet.last, now = session && fleet.held ? JSON.stringify(fleet) : "";
  if (banner.dataset.shows === now) return;
  banner.dataset.shows = now; banner.hidden = !now;
  if (now) banner.replaceChildren(el("strong", {}, "The whole fleet is held."), ` ${f.reason} · by ${f.held_by}, ${time(f.held_at)}. `,
    fleet.untold ? `${fleet.untold} connected devices haven't been told yet, and are refused. ` : "", el("a", { href: "#/" }, "Lift it"));
}
let refresh = async () => {};
let pace = 2000;    // how often a page is loaded again: twice as often while it shows a live site
const LIVE_MIN = 15;
// Whether a site is live, and the buttons for it. `known`: its store has said so.
function liveness(site, until, known) {
  const button = (minutes, label, done) => el("button", { disabled: !session.can_operate, onclick: doing(() =>
    ask("PUT", `/sites/${encodeURIComponent(site)}/live`, { minutes }, done)) }, label);
  const on = (label) => button(LIVE_MIN, label, `${site} will be live for ${LIVE_MIN} minutes`);
  return until ? [state(known ? "good" : "warn", known ? "Live: readings come within a second" : "Live as soon as the site knows"),
    ` until ${new Date(until).toLocaleTimeString()} `, on(`${LIVE_MIN} minutes from now`), " ", button(0, "End live", `${site} is no longer live`)]
    : ["A reading can take a minute to come, as the site sends many at once. ", on(`Live for ${LIVE_MIN} minutes`)];
}
function page(title, parts, load) {
  const mine = ++view;
  pace = 2000;
  main.replaceChildren(el("h1", {}, title), ...parts.map((p) => p.node));
  refresh = async () => { if (mine === view) { await lookAtFleet(); await load(); } };
  clearTimeout(timer);
  const again = async () => {
    if (mine !== view) return;
    try { await refresh(); } catch (e) { if (session) toast(e.message); }
    if (mine === view && session) timer = setTimeout(again, pace);
  };
  again();
}

// Whom an alarm is about, if not a device: their serial numbers never begin so.
const about = (a) => (a.kind === "operator_limit" ? `Operator ${a.serial.slice(1)}` : a.kind === "certificate" ? "The cloud itself" : "Many devices");
function alarms(serial) {
  return part("Open alarms", (list) => table(["Device", "Alarm", "Detail", "Times", "Last", ""], list.map((a) => [
    a.serial.startsWith("*") ? about(a) : serial ? a.serial : el("a", { href: `#/device/${encodeURIComponent(a.serial)}` }, a.serial),
    state("bad", a.kind.replaceAll("_", " ")), a.detail, a.count, when(a.last_at),
    el("button", { disabled: !session.can_operate, onclick: doing(async () => { await api("POST", `/alarms/${a.id}/close`); await refresh(); }) }, "Close"),
  ]), "None"));
}

const HEALTH = { well: ["good", "Well"], problem: ["bad", "Problems"], not_working: ["bad", "Not working"], silent: ["bad", "Silent"] };
// Of a device that is away, it is only what it said last.
const healthState = (d) => (d.health ? state(d.online ? HEALTH[d.health][0] : "", HEALTH[d.health][1]) : el("span", { class: "quiet" }, "Tells nothing"));
const UNTOLD = () => el("span", { class: "quiet" }, "not told");
const told = (v, text) => (v === undefined || v === null ? UNTOLD() : text(v));
const times = (n) => (n === 0 ? "never" : n === 1 ? "once" : `${n} times`);
function lasting(s) {
  const [d, h, m] = [Math.floor(s / 86400), Math.floor(s / 3600) % 24, Math.floor(s / 60) % 60];
  return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : m ? `${m} min` : `${s} s`;
}
const counts = (o, name) => Object.entries(o || {}).map(([k, n]) => `${name(k)} ${n}×`).join(", ");
// Rules of thumb for 4G, not limits: docs/health.md, section 6.
const strength = (dbm) => state(...(dbm >= -90 ? ["good", "strong"] : dbm >= -105 ? ["warn", "fair"] : ["bad", "weak"]));
const noise = (db) => state(...(db >= 10 ? ["good", "clean"] : db >= 0 ? ["warn", "some noise"] : ["bad", "the noise is stronger"]));
const LAYER = { radio: "the radio", network: "the registration with the network", pdp: "the data connection", modem: "the modem, which started anew" };

const workDone = (r, d) => (r.work ? `${r.work.done} of ${r.work.expected}`
  : d && d.access === "limited" ? el("span", { class: "quiet" }, "none: a held device's telemetry is off") : UNTOLD());

// What an operator should do about a problem. The others say it by their names.
const TOO_MANY_CHANGES = "It takes no more changes for now, as too many came. They are probably not ours, as our own limit is lower. Find out who sends them. What we want then arrives by itself, within 10 minutes";
const MEANS = { config_waits: TOO_MANY_CHANGES };
const goesOn = (report, code) => report !== undefined && report.body.problems.some((p) => p.code === code && p.ended_s === undefined);

function health() {
  return part("Health", ([d, reports]) => {
    if (!reports.length) return el("p", { class: "quiet" }, d.health === "silent" ? "It could report, and hasn't" : "It has sent no health report");
    const [r] = reports, b = r.body, c = b.client, first = r.restarted || reports.length === 1;
    const rows = [
      ["Work done", el("td", {}, workDone(r, d), r.work ? el("span", { class: "quiet" }, first ? " since its start" : " since the report before") : null)],
      ["Problems", el("td", {}, ...(b.problems.length ? b.problems.map((p) => el("div", {}, state(p.ended_s === undefined ? "bad" : "", p.code.replaceAll("_", " ")),
        ` began ${lasting(p.since_s)} before the report${p.count > 1 ? `, came ${times(p.count)}` : ""}, and ${p.ended_s === undefined ? "goes on" : `ended ${lasting(p.ended_s)} before it`}`,
        p.ended_s === undefined && Object.hasOwn(MEANS, p.code) ? el("p", {}, MEANS[p.code]) : null))
        : ["None"]))],
      ["Running for", lasting(b.uptime_s)],
      ["Connections", `${c.connects} tried, ${c.connect_failures} failed. Ended: ${counts(c.ended, (k) => k.replaceAll("_", " ")) || "none"}`],
      ["Round trip to the broker", c.rtt_max_ms === undefined ? UNTOLD() : `${c.rtt_min_ms === undefined ? "" : `${c.rtt_min_ms} to `}${c.rtt_max_ms} ms`],
      ["Longest wait for a message's answer", told(c.ack_max_ms, (v) => `${v} ms`)],
      ["Least free memory", told((b.platform || {}).free_memory_min, (v) => `${Math.round(v / 1024)} KB`)],
      ["Network", b.link ? el("td", {}, told(b.link.type, (v) => v), b.link.downs === undefined ? "" : `, lost ${times(b.link.downs)}`,
        b.link.segments ? `, ${(((b.link.resent || 0) / b.link.segments) * 100).toFixed(1)} % sent again` : "") : UNTOLD()],
    ];
    const m = b.cellular, loss = m && m.last_loss;
    const modem = m ? [el("h3", {}, "Modem ", el("span", { class: "quiet" }, "(simulated: no device of this demo has a real one)")),
      table(["", "As the device says"], [
        ["Signal's strength", el("td", {}, told(m.rsrp_dbm, (v) => `${v} dBm `), m.rsrp_dbm === undefined ? null : strength(m.rsrp_dbm))],
        ["Signal against noise", el("td", {}, told(m.sinr_db, (v) => `${v} dB `), m.sinr_db === undefined ? null : noise(m.sinr_db),
          m.sinr_min_db === undefined ? null : ` · lowest ${m.sinr_min_db} dB`)],
        ["Data connection ended by the network", el("td", {}, told(m.pdp_drops, times), counts(m.pdp_causes, (k) => `, cause ${k}`))],
        ["Registration lost", told(m.registrations_lost, times)],
        ["Modem started anew", told(m.modem_resets, times)],
        ["Last loss", loss ? `It was ${LAYER[loss.layer] || "in a layer not told"}${loss.cause === undefined ? "" : `, cause ${loss.cause}`}${
          loss.lasted_s === undefined ? "" : `, after ${lasting(loss.lasted_s)}`}${loss.down_s === undefined ? "" : `. Back after ${lasting(loss.down_s)}`}` : "none told"],
      ], "")] : [];
    return [
      el("p", {}, healthState(d), ` · last report ${time(r.received_at)} · `, el("span", { class: "quiet" },
        `the next by ${time(new Date(r.received_at).getTime() + b.interval_s * 1000)}, or sooner if a problem begins or ends`)),
      table(["", "As the device says"], rows, ""), ...modem,
      el("details", {}, el("summary", {}, `The newest reports (${reports.length})`), table(["When", "Work done", "Problems", "Running for"], reports.map((x) => [
        when(x.received_at), workDone(x), x.body.problems.map((p) => p.code + (p.ended_s === undefined ? "" : " (over)")).join(", ") || "none",
        lasting(x.body.uptime_s) + (x.restarted ? ", restarted" : "")]), "")),
      el("details", {}, el("summary", {}, "The newest, as the device sent it"), el("code", {}, JSON.stringify(b, null, 2))),
    ];
  });
}

// One switch for all devices. It asks once more, as nothing on the page does more at once.
function fleetPart() {
  return part("The whole fleet", ({ held, last, untold }) => {
    const reason = el("input", { placeholder: "Reason, for the audit", "aria-label": "Reason for the whole fleet", maxlength: "200", size: "30" });
    const why = () => { if (!reason.value.trim()) { reason.focus(); throw new Error("Write a reason first"); } return reason.value.trim(); };
    if (held) {
      const pace = el("input", { type: "number", min: "1", max: "100", value: "5", "aria-label": "Devices told a second" });
      return [el("p", {}, state("bad", "Held"), ` ${last.reason} `, el("span", { class: "quiet" }, `by ${last.held_by}, ${time(last.held_at)} · `
        + (untold ? `${untold} connected devices haven't been told yet, and are refused` : "every connected device is told"))),
      el("p", { class: "quiet" }, "Lifted, each device has again what it had before: one that was held or shut out stays so. Rollouts stay stopped until somebody continues them."),
      el("div", { class: "row" }, reason, el("label", {}, "Devices told a second ", pace), el("button", { disabled: !session.can_release, onclick: doing(async () => {
        await api("POST", "/fleet/lift", { hold: last.id, reason: why(), per_second: Number(pace.value) }); toast("The fleet goes on"); await refresh();
      }) }, "Lift the hold"))];
    }
    const sure = el("div", { class: "row", hidden: true }, el("strong", {}, "Every device stops sending its readings and gets no commands."),
      el("button", { onclick: doing(async () => { await api("POST", "/fleet/hold", { reason: why() }); toast("The whole fleet is held"); await refresh(); }) }, "Yes, hold them all"),
      el("button", { onclick: () => { sure.hidden = true; } }, "Cancel"));
    return [el("p", { class: "quiet" }, "Holds every device within seconds, and stops all rollouts. Settings, restarts and updates already sent still get through, but not to the devices of a site: its gateway is held too. ",
      el("strong", {}, "It isn't an emergency stop:"), " what a device's machine does without the cloud is up to its application."),
    el("div", { class: "row" }, reason, el("button", { disabled: !session.can_operate, onclick: doing(async () => { why(); sure.hidden = false; }) }, "Hold the whole fleet")), sure];
  });
}

// Why a device started, in its own words. The faulty ones are those that nobody asked for.
const STARTED = { power_on: "Power on", reset: "Restarted, as ordered or by hand", brownout: "Its supply was too low", update: "An update", unknown: "It doesn't know",
  watchdog: "Its watchdog: the software hung", fault: "A fault in its software", silence: "By itself: nobody had answered it for days" };
function devicesPage() {
  const whole = fleetPart();
  const list = part("Devices", (devices) => table(["Serial number", "Access", "Connection", "Health", "Software", "Last heard", "Alarms"], devices.map((d) => [
    el("td", {}, el("a", { href: `#/device/${encodeURIComponent(d.serial)}` }, d.serial), d.expected ? null : el("span", { class: "quiet" }, " unknown to the factory")),
    access(d), connection(d), healthState(d), d.version || "", when(d.seen_at), d.alarms || "",
  ]), "No devices"));
  const open = alarms(null);
  const starts = part("Restarts in the last day", (rows) => table(["Why", "Version", "Times", "Devices"], rows.map((r) => [
    state(r.faulty ? "bad" : "", STARTED[r.reason]), r.version || el("span", { class: "quiet" }, "not told"), r.restarts, r.devices]), "None that we know of"));
  page("Devices", [whole, open, list, starts], async () => {
    whole.show(fleet);
    const [d, a, s] = await Promise.all([api("GET", "/devices?limit=200"), api("GET", "/alarms"), api("GET", "/restarts")]);
    list.show(d); open.show(a); starts.show(s);
  });
}

function sitesPage() {
  const reason = el("input", { placeholder: "Reason, for the audit", "aria-label": "Reason", maxlength: "200", size: "30" });
  const move = (serial, site, label, done) => el("button", { disabled: !session.can_release, onclick: doing(async () => {
    if (!reason.value.trim()) { reason.focus(); throw new Error("Write a reason first"); }
    await ask("PUT", `/devices/${encodeURIComponent(serial)}/site`, { site, reason: reason.value.trim() }, done);
    reason.value = "";
  }) }, label);
  const way = (s) => el("button", { disabled: !session.can_operate, onclick: doing(async () => {
    if (!reason.value.trim()) { reason.focus(); throw new Error("Write a reason first"); }
    await ask("PUT", `/sites/${encodeURIComponent(s.name)}/readings`, { by_store: !s.wants_store, reason: reason.value.trim() },
      s.wants_store ? `The readings of ${s.name} will come one by one` : `The readings of ${s.name} will come from its store`);
    reason.value = "";
  }) }, s.wants_store ? "One by one" : "From the store");
  const about = part("How a site works here", () => [
    el("p", { class: "quiet" }, "The devices of a site reach the cloud only through its gateway. Hold the gateway, and the whole site is held. "
      + "Its store keeps the readings on a disk while the link to the cloud is cut, and sends them afterwards with the time that they had."),
    el("div", { class: "row" }, reason, el("span", { class: "quiet" }, "For adding a device to a site, or taking it away, which needs the right to release. And for how the readings come, which needs the right to operate"))]);
  about.show(null);
  const list = part("Sites", (sites) => (sites.length ? sites.map((s) => {
    const gateway = s.devices.find((d) => d.gateway), others = s.devices.filter((d) => !d.gateway);
    const away = new Map(s.away.map((a) => [a.serial, state("warn", a.last_at ? `Not at the site since ${time(a.last_at)}` : "Never came to the site")]));
    return el("div", { class: "domain", "data-site": s.name },
      el("h3", {}, s.name),
      gateway ? el("p", {}, "Gateway ", link(gateway.serial), " ", access(gateway), " · ", connection(gateway), " · ",
        s.heard_at ? `the site last said how it is at ${time(s.heard_at)}` : "the site hasn't said how it is") : el("p", {}, state("bad", "It has no gateway")),
      s.heard_at ? el("p", {}, s.uses_our_list ? state("good", "It lets in whom we want") : state("warn", "It uses another list than ours"),
        ` · ${s.connected} of its devices connected there`) : null,
      s.denied && s.denied.count ? el("p", {}, state("warn", `Its broker refused ${s.denied.count} messages of its devices`),
        ` since its program started. The latest: ${s.denied.last.join(", ")}`) : null,
      s.heard_at ? el("p", {}, s.by_store ? state("good", "Its readings come from its store")
        : state("warn", s.wants_store ? "Its readings come one by one, until its store has taken over" : "Its readings come one by one. A cut link loses some"), " ",
      way(s)) : null,
      s.by_store ? el("p", {}, ...liveness(s.name, s.live_until, s.live)) : null,
      s.store ? el("p", {}, s.store.waiting ? `${s.store.waiting} readings wait in its store, the oldest for ${lasting(s.store.oldest_s)}` : "No reading waits in its store",
        ` · ${s.store.used_pct} % full`) : null,
      s.apart ? el("p", {}, state("warn", `${s.apart} readings don't count, and are kept apart`), ". They were of a device that was held or not of this site, or unreadable. The gateway's alarm says whose") : null,
      table(["Device", "Access", "Way to the cloud", "Health", "Software", "Last heard", ""], others.map((d) => [
        link(d.serial), access(d), away.get(d.serial) || (d.via ? connection(d) : el("span", { class: "quiet" }, "Hasn't registered yet. It asks again at least every 5 minutes, if it is there")), healthState(d), d.version || "", when(d.seen_at),
        move(d.serial, null, "Take away", `${d.serial} is no device of ${s.name} any more`)]), "No devices"),
      s.away_more ? el("p", { class: "quiet" }, `And ${s.away_more} more aren't at the site`) : null,
      s.refused.length ? el("h4", {}, "At its door ", el("span", { class: "quiet" }, "genuine devices that aren't of the site, and can't say anything there")) : null,
      s.refused.length ? table(["Device", "Came first", "Came last", ""], s.refused.map((r) => [
        r.known ? link(r.serial) : r.serial, when(r.first_at), when(r.last_at),
        !r.known ? el("span", { class: "quiet" }, "Unknown to the cloud") : r.site === s.name ? el("span", { class: "quiet" }, "Added")
          : move(r.serial, s.name, `Add to ${s.name}`, `${r.serial} is a device of ${s.name}`)]), "") : null,
      s.refused_more ? el("p", { class: "quiet" }, `And ${s.refused_more} more`) : null);
  }) : el("p", { class: "quiet" }, "No sites")));
  page("Sites", [about, list], async () => {
    const sites = await api("GET", "/sites?limit=200");
    pace = sites.some((s) => s.live_until) ? 1000 : 2000;
    const devices = await Promise.all(sites.map((s) => api("GET", `/devices?limit=200&site=${encodeURIComponent(s.name)}`)));
    list.show(sites.map((s, i) => ({ ...s, devices: devices[i] })));
  });
}

const BATCH = { waiting: ["warn", "Waiting"], told: ["warn", "Telling them to be quiet"], going: ["warn", "Under way"], done: ["good", "Done"], ended: ["", "Ended"] };
// What each action is called, which devices it is for, and who may.
const MANY = { release: ["Release", ["limited"], "can_release"], hold: ["Hold", ["released"], "can_operate"],
  block: ["Shut out", ["limited", "released"], "can_release"], unblock: ["Let in again", ["blocked"], "can_release"] };

function batchesPage() {
  const chosen = new Set();       // kept while the list is drawn again
  let devices = [];
  const may = (a) => session[MANY[a][2]];
  const action = el("select", { "aria-label": "What to do", onchange: () => { chosen.clear(); offer(); } },
    ...Object.entries(MANY).map(([k, [label]]) => el("option", { value: k, disabled: !may(k) }, label)));
  action.value = Object.keys(MANY).find(may) || "release";
  const reason = el("input", { placeholder: "Reason, for the audit", "aria-label": "Reason", maxlength: "200", size: "30" });
  const pace = el("input", { type: "number", min: "1", max: "100", value: "5", "aria-label": "Devices a second" });
  const boxes = el("div", { class: "row" });
  const fit = () => devices.filter(([, now]) => MANY[action.value][1].includes(now)).map(([serial]) => serial);
  const gateways = () => new Set(devices.filter(([, , gateway]) => gateway).map(([serial]) => serial));
  const go = el("button", { onclick: doing(async () => {
    const list = fit().filter((s) => chosen.has(s));
    if (!list.length) throw new Error("Choose at least one device");
    if (!reason.value.trim()) { reason.focus(); throw new Error("Write a reason first"); }
    const b = await api("POST", "/batches", { action: action.value, reason: reason.value.trim(), devices: list, per_second: Number(pace.value) });
    toast(`Batch ${b.id}: started`); reason.value = ""; chosen.clear(); offer(); await refresh();
  }) }, "Start");
  const all = (label, some) => el("button", { onclick: () => { chosen.clear(); some().forEach((s) => chosen.add(s)); offer(); } }, label);
  function offer() {
    const list = fit();
    boxes.replaceChildren(...(list.length ? list.map((serial) => el("label", {}, el("input", { type: "checkbox", checked: chosen.has(serial),
      onchange: (e) => (e.target.checked ? chosen.add(serial) : chosen.delete(serial)) }), ` ${serial}${gateways().has(serial) ? " (with its whole site)" : ""}`)) : [el("span", { class: "quiet" }, "No device to do this to")]));
    go.disabled = !may(action.value) || !list.length;
  }
  const form = part("Change many devices", () => [
    el("p", { class: "quiet" }, "To hold and to shut out count for all of them within seconds. The pace is for their connections, so that they don't all come back at once."),
    el("div", { class: "row" }, action, reason, el("label", {}, "Devices a second ", pace)), boxes, el("div", { class: "row" }, all("All", fit), all("None", () => []), go)]);
  form.show(null);
  const list = part("Batches", (rows) => (rows.length ? rows.map((b) => {
    const count = (s) => b.devices.filter((d) => d.state === s).length;
    const told = b.devices.filter((d) => d.result);
    return el("div", { class: "domain", "data-batch": b.id },
      el("p", {}, el("strong", {}, `${b.id}: ${MANY[b.action][0]}`), " ", state(...BATCH[b.state]), ` ${count("done")} of ${b.devices.length} done`,
        count("failed") ? `, ${count("failed")} failed` : "", count("skipped") ? `, ${count("skipped")} skipped` : "",
        el("span", { class: "quiet" }, ` ${b.reason} · by ${b.created_by}, ${time(b.created_at)} · ${b.per_second} a second${b.ended_by ? ` · ended by ${b.ended_by}` : ""}`)),
      told.length ? table(["Device", "State", "Why"], told.map((d) => [el("a", { href: `#/device/${encodeURIComponent(d.serial)}` }, d.serial),
        state(d.state === "failed" ? "bad" : "", d.state === "failed" ? "Failed" : "Skipped"), d.result]), "") : null,
      ["release", "unblock"].includes(b.action) && !b.finished_at ? el("div", { class: "row" }, el("button", { disabled: !session.can_release,
        onclick: doing(async () => { await api("POST", `/batches/${b.id}/end`); toast(`Batch ${b.id}: ended`); await refresh(); }) }, "End")) : null);
  }) : el("p", { class: "quiet" }, "None yet")));
  page("Batches", [form, list], async () => {
    const [d, b] = await Promise.all([api("GET", "/devices?limit=200"), api("GET", "/batches?limit=20")]);
    const now = d.map((x) => [x.serial, x.access, x.gateway]);
    if (JSON.stringify(now) !== JSON.stringify(devices) || !boxes.children.length) { devices = now; offer(); }
    list.show(b);
  });
}

function auditPage() {
  const list = part("The newest 200", (rows) => table(["When", "Who", "What", "Device", "Detail"], rows.map((a) => [
    when(a.at), a.actor, a.action.replaceAll("_", " "), a.serial || "", el("code", {}, JSON.stringify(a.detail)),
  ]), "Nothing yet"));
  page("Audit", [list], async () => list.show(await api("GET", "/audit?limit=200")));
}

function firmwarePage() {
  const list = part("Signed releases", (rows) => table(["Version", "For", "Added", "Size", "Older versions"], rows.map((r) => [
    r.version, models(r).join(", "), when(r.added_at), `${Math.round(Math.max(...r.files.map((f) => f.size)) / 1024)} KB`,
    r.shuts_out_older ? state("warn", "Shut out for good, once a device has confirmed it") : "Stay as a rescue",
  ]), "None yet. On the computer that runs the demo: ./demo.sh release 1.1.0"));
  const rollouts = part("Rollouts", (rows) => (rows.length ? rows.map((r) => {
    const decide = (what, label) => el("button", { disabled: !session.can_maintain, onclick: doing(async () => { await api("POST", `/rollouts/${r.id}/${what}`); toast(`Rollout ${r.id}: ${label.toLowerCase()}`); await refresh(); }) }, label);
    const over = r.devices.filter((d) => d.order === "installed").length;
    return el("div", { class: "domain", "data-rollout": r.id },
      el("p", {}, el("strong", {}, `${r.id}: to ${r.version}`), " ", state(ROLLOUT[r.state][0], ROLLOUT[r.state][1]), r.watch_until ? ` until ${time(r.watch_until)}` : "", r.why ? ` ${r.why}.` : "",
        el("span", { class: "quiet" }, ` ${over} of ${r.devices.length} installed · by ${r.run_by}, ${time(r.created_at)}`)),
      table(["Device", "State"], r.devices.map((d, n) => [
        el("td", {}, el("a", { href: `#/device/${encodeURIComponent(d.serial)}` }, d.serial), n < r.first ? el("span", { class: "quiet" }, " goes first") : null),
        el("td", {}, d.order ? orderState(d.order) : state("", r.state === "done" ? "Had it already" : "Not ordered"), d.passed ? el("span", { class: "quiet" }, " left as it is") : null)])),
      el("div", { class: "row" }, r.state === "stopped" ? decide("continue", "Continue without the failed") : null,
        ["first", "watching", "rest", "stopped"].includes(r.state) ? decide("end", "End") : null));
  }) : el("p", { class: "quiet" }, "None yet")));
  const names = (rows, all) => [...rows.map((d, n) => el("span", {}, n ? ", " : "", link(d.serial), el("span", { class: "quiet" },
    ` ${d.version || "no version told"}, ${d.online ? "connected" : d.seen_at ? `last heard ${time(d.seen_at)}` : "never heard"}`))), all > rows.length ? ` and ${all - rows.length} more` : ""];
  const trust = part("Whom the devices trust", ([cas, stolen]) => [
    table(["CA", "For", "", "Trusted by", "Not by", "Can't tell"], cas.map((c) => [
      c.name, c.serves === "platform" ? "The cloud" : "A site's gateway", c.stolen_at ? state("bad", "Stolen") : "", c.devices.yes, c.devices.no, c.devices.unknown]), "None told yet"),
    ...stolen.map(({ ca, yes, unknown }) => el("div", { class: "domain", "data-stolen": ca.sha256 },
      el("p", {}, state(yes.length ? "bad" : "good", yes.length ? "Still trust the stolen CA: " : "No board is known to trust the stolen CA any more"), ...names(yes, ca.devices.yes)),
      yes.length ? el("p", {}, "Whoever has its key can pose as the cloud to them. Give them a release from after the theft. One that stays away may be held by a false cloud.") : null,
      unknown.length ? el("p", {}, "Can't tell: ", ...names(unknown, ca.devices.unknown), ". Their CAs aren't in signed firmware, they never registered, or they are trying a new version.") : null))]);
  page("Firmware", [list, start(), rollouts, trust], async () => {
    const [releases, devices, all, cas] = await Promise.all([api("GET", "/releases?limit=200"), api("GET", "/devices?limit=200"), api("GET", "/rollouts?limit=20"), api("GET", "/cas")]);
    const who = (c, trusts) => api("GET", `/cas/${c.sha256}/devices?limit=200&trusts=${trusts}`);
    trust.show([cas, await Promise.all(cas.filter((c) => c.stolen_at).map(async (ca) => ({ ca, yes: await who(ca, "yes"), unknown: await who(ca, "unknown") })))]);
    list.show(releases); form.show([releases.map((r) => [r.version, models(r), r.counter]), devices.map((d) => [d.serial, d.version, d.model])]); rollouts.show(all);
  });

  // A new rollout: the devices that could take the chosen version.
  function start() {
    form = part("New rollout", ([releases, devices]) => {
      if (!releases.length) return el("p", { class: "quiet" }, "There is no release yet");
      const pick = el("select", { "aria-label": "Version", onchange: () => offer() }, ...releases.map(([v]) => el("option", { value: v }, v)));
      const first = el("input", { type: "number", min: "1", max: "200", value: "1", "aria-label": "How many go first" });
      const wait = el("input", { type: "number", min: "0", max: "10080", value: "10", "aria-label": "Minutes to wait after them" });
      const sure = el("input", { type: "checkbox", "aria-label": "No way back" });
      const sureLabel = el("label", { hidden: true }, sure, " There is no way back to an older version. I know");
      const boxes = el("div", { class: "row" });
      const go = el("button", { onclick: doing(async () => {
        const chosen = [...boxes.querySelectorAll("input:checked")].map((b) => b.value);
        if (!chosen.length) throw new Error("Choose at least one device");
        const r = await api("POST", "/rollouts", { version: pick.value, devices: chosen, first: Number(first.value), wait_s: Math.round(Number(wait.value) * 60), no_way_back: sure.checked });
        toast(`Rollout ${r.id} to ${r.version}: started`); await refresh();
      }) }, "Start");
      const counters = Object.fromEntries(releases.map(([v, , c]) => [v, c]));
      const offer = () => {
        const [version, kinds, counter] = releases.find(([v]) => v === pick.value);
        const fit = devices.filter(([, v, m]) => kinds.includes(m) && /^\d+\.\d+\.\d+$/.test(v || "") && newer(version, v));
        boxes.replaceChildren(...(fit.length ? fit.map(([serial, v]) => el("label", {}, el("input", { type: "checkbox", value: serial }), ` ${serial} (${v})`))
          : [el("span", { class: "quiet" }, "No device can take it")]));
        sureLabel.hidden = !fit.some(([, v]) => counter > (counters[v] || 0)); sure.checked = false;
        go.disabled = !session.can_maintain || !fit.length;
      };
      offer();
      return [el("div", { class: "row" }, el("label", {}, "Version ", pick), el("label", {}, "First ", first), el("label", {}, "Minutes to wait after them ", wait)),
        el("p", { class: "quiet" }, "A new alarm on a device that it has updated stops it, as does one about the whole fleet. For a real fleet, wait hours."), boxes, el("div", { class: "row" }, sureLabel, go)];
    });
    return form;
  }
}
const models = (release) => [...new Set(release.files.map((f) => f.model))];
const ROLLOUT = { first: ["warn", "The first ones"], watching: ["warn", "Watching the first ones for alarms"], rest: ["warn", "The rest"], stopped: ["bad", "Stopped:"], ended: ["", "Ended:"], done: ["good", "Done"] };
let form;

const UNITS = { temp_mc: ["Temperature", "°C", 1000], supply_mv: ["Supply", "V", 1000] };
const unit = (name) => UNITS[name] || [name, "", 1];

function devicePage(serial) {
  const path = `/devices/${encodeURIComponent(serial)}`;
  const can = session;

  const reason = el("input", { placeholder: "Reason, for the audit", "aria-label": "Reason", maxlength: "200", size: "30" });
  const change = (action, label, allowed) => el("button", { disabled: !allowed, "data-action": action, onclick: doing(async () => {
    if (!reason.value.trim()) { reason.focus(); throw new Error("Write a reason first"); }
    await ask("POST", `${path}/access`, { action, reason: reason.value.trim() }, `${label}: done`);
    reason.value = "";
  }) }, label);
  const now = part("Access", (d) => el("p", {}, access(d), " ", el("span", { class: "quiet" }, `since ${time(d.access_at)}: ${d.access_reason}`), " · ",
    connection(d), ` · last heard ${time(d.seen_at)}`));
  now.node.append(el("div", { class: "row" }, reason,
    change("release", "Release", can.can_release), change("hold", "Hold", can.can_operate),
    change("block", "Shut out", can.can_release), change("unblock", "Let in again", can.can_release)));
  const place = part("Site", (d) => (d.gateway
    ? el("p", {}, "It is the gateway of ", el("a", { href: "#/sites" }, d.site), ". ", state("warn", "To hold it, or to shut it out, cuts off every device of its site."))
    : el("p", {}, d.site ? "It belongs to " : "It belongs to no site, and comes to the cloud directly.", d.site && el("a", { href: "#/sites" }, d.site),
      d.site && ". Its connection here is its gateway's. If it isn't at the site itself, the page Sites says so after five minutes.")));

  const reg = part("Registration", (r) => (r ? [
    el("p", {}, `Answered ${r.answer} at ${time(r.answered_at)}`),
    el("details", {}, el("summary", {}, "As the device sent it"), el("code", {}, JSON.stringify(r.body, null, 2))),
  ] : el("p", { class: "quiet" }, "It hasn't registered")));

  const commands = part("Commands", (list) => table(["Sent", "By", "Command", "State", "Tries", "Answer"], list.map((c) => [
    when(c.created_at), c.created_by, el("code", {}, JSON.stringify(c.body)),
    state({ answered: "good", expired: "bad" }[c.state] || "warn", c.state), c.attempts, el("code", {}, c.answer ? JSON.stringify(c.answer) : ""),
  ]), "None yet"));
  const send = (label, body) => el("button", { disabled: !can.can_operate, onclick: doing(async () => { await api("POST", `${path}/commands`, body); await refresh(); }) }, label);
  commands.node.append(el("div", { class: "row" }, send("Ping", { do: "ping" }), send("LED on", { do: "led", on: true }), send("LED off", { do: "led", on: false })));

  const software = maintenance(serial, path, can);
  const metric = el("select", { "aria-label": "Which reading", onchange: () => refresh() }, el("option", { value: "temp_mc" }, "Temperature"));
  const minutes = el("select", { "aria-label": "Period", onchange: () => refresh() },
    ...[[10, "10 minutes"], [60, "Hour"], [1440, "Day"], [10080, "Week"]].map(([v, t]) => el("option", { value: v }, t)));
  const telemetry = part("Telemetry", ([s, site, until, known]) => [site ? el("p", {}, ...liveness(site, until, known)) : "", ...[chart(s)].flat()]);
  telemetry.node.insertBefore(el("div", { class: "row" }, minutes, metric), telemetry.node.lastChild);

  const config = configuration(path, can);
  const open = alarms(serial), how = health();
  page(serial, [open, now, place, how, telemetry, commands, config, software, reg], async () => {
    const [d, c, k, o, f, t, a, h] = await Promise.all([api("GET", path), api("GET", `${path}/commands?limit=10`), api("GET", `${path}/config`), api("GET", `${path}/orders?limit=10`), api("GET", "/releases?limit=200"),
      api("GET", `${path}/telemetry?name=${encodeURIComponent(metric.value)}&minutes=${minutes.value}&points=${MOST_POINTS}`), api("GET", "/alarms?limit=200"), api("GET", `${path}/health-reports?limit=20`)]);
    now.show(d); place.show({ site: d.site, gateway: d.gateway }); how.show([{ health: d.health, online: d.online, access: d.access }, h]); software.show(d, o, f); reg.show(d.registration); commands.show(c); config.show([k, goesOn(h[0], "config_waits")]); telemetry.show([t, d.site, d.live_until, d.live]); pace = d.live_until ? 1000 : 2000;
    open.show(a.filter((x) => x.serial === serial));
    for (const n of t.names) if (![...metric.options].some((o) => o.value === n)) metric.append(el("option", { value: n }, unit(n)[0]));
  });
}

const ORDER = { waiting: "Waiting for the device", sent: "Sent", taken: "The device reads it", trial: "On trial", installed: "Installed",
  done: "Restarted", went_back: "Went back to the old version", refused: "Refused by the device", failed: "Failed", expired: "Expired, never sent",
  no_word: "Nothing heard in time", cancelled: "Taken back, never sent" };
const ORDER_KIND = { installed: "good", done: "good", waiting: "warn", sent: "warn", taken: "warn", trial: "warn", cancelled: "" };
const orderState = (s) => state(ORDER_KIND[s] === undefined ? "bad" : ORDER_KIND[s], ORDER[s]);
const newer = (a, b) => { const [x, y] = [a, b].map((v) => v.split(".").map(Number)); return (x[0] - y[0] || x[1] - y[1] || x[2] - y[2]) > 0; };

function maintenance(serial, path, can) {
  const pick = el("select", { "aria-label": "New version", onchange: () => warn() });
  const sure = el("input", { type: "checkbox" });
  const sureLabel = el("label", { hidden: true }, sure, " There is no way back to an older version. I know");
  let counters = {}, runs = 0;
  const warn = () => { sureLabel.hidden = !((counters[pick.value] || 0) > runs); sure.checked = false; };
  const order = (label, where, body) => el("button", { disabled: true, onclick: doing(async () => { await api("POST", where, body()); toast(`${label}: ordered`); await refresh(); }) }, label);
  const update = order("Update", "/rollouts", () => ({ version: pick.value, devices: [serial], no_way_back: sure.checked }));
  const restart = order("Restart", `${path}/orders`, () => ({ op: "restart" }));
  const row = el("div", { class: "row" }, pick, sureLabel, update, restart);
  const list = part("Software", ([version, orders]) => [el("p", {}, "It runs ", el("strong", {}, version || "a version it hasn't told")),
    table(["Ordered", "By", "What", "State", "Tries"], orders.map((o) => [when(o.created_at), o.created_by,
      (o.kind === "update" ? `Update to ${o.version}` : "Restart") + (o.again_for ? ", again" : ""), orderState(o.state), o.attempts]), "No orders yet")]);
  list.node.append(row);
  let last;
  return {
    node: list.node,
    show(device, orders, releases) {
      list.show([device.version, orders]);
      const known = /^\d+\.\d+\.\d+$/.test(device.version || "");
      const fit = releases.filter((r) => models(r).includes(device.model) && (!known || newer(r.version, device.version)));
      const now = JSON.stringify([device.version, fit]);
      if (now !== last) {
        last = now;
        counters = Object.fromEntries(releases.map((r) => [r.version, r.counter]));
        runs = counters[device.version] || 0;
        pick.replaceChildren(...(fit.length ? fit.map((r) => el("option", { value: r.version }, r.version)) : [el("option", { value: "" }, "No newer version")]));
        warn();
      }
      const busy = orders.some((o) => ["waiting", "sent", "taken", "trial"].includes(o.state));
      update.disabled = !can.can_maintain || busy || !fit.length;
      restart.disabled = !can.can_maintain || busy;
    },
  };
}

const DECIDE = { drifted: "Changed on the device itself", conflict: "Changed on the device while our change was on its way",
  rejected: "The device refused our change, or took it back", unknown_base: "We don't know what this was changed from",
  over_limit: "Larger than the device takes" };
const RESOLVE = ["drifted", "conflict", "rejected", "unknown_base"];

function configuration(path, can) {
  return part("Configuration", ([domains, tooMany]) => (domains.length ? domains.map((c) => {
    const at = `${path}/config/${encodeURIComponent(c.domain)}`;
    const edit = el("textarea", { rows: "4", spellcheck: "false", "aria-label": `New ${c.domain} configuration` });
    edit.value = JSON.stringify(c.desired || c.content || {}, null, 1);
    const content = () => { try { return JSON.parse(edit.value); } catch { throw new Error("That isn't JSON"); } };
    const decide = RESOLVE.includes(c.status);
    const resolve = (how, label, more) => el("button", { onclick: doing(() => ask("POST", `${at}/resolve`, { how, reported: c.reported, ...(more ? more() : {}) }, `${c.domain}: ${label.toLowerCase()}`)) }, label);
    return el("div", { class: "domain", "data-domain": c.domain },
      el("p", {}, el("strong", {}, c.domain), " ", state(c.status === "ok" ? "good" : c.status in DECIDE ? "bad" : "warn", (c.status || "not reported").replaceAll("_", " ")),
        el("span", { class: "quiet" }, ` ${DECIDE[c.status] || ""}`)),
      c.waits_since ? el("p", {}, `Not on the device yet, since ${time(c.waits_since)}. ${tooMany ? TOO_MANY_CHANGES : "It goes again until the device takes it"}`) : null,
      table(["On the device", "What we want"], [[el("code", {}, c.content ? JSON.stringify(c.content) : "not known"), el("code", {}, c.desired ? JSON.stringify(c.desired) : "nothing set")]]),
      can.can_operate ? el("details", { open: decide }, el("summary", {}, decide ? "Decide" : "Change"),
        el("p", { class: "quiet" }, "The whole domain: a setting left out is off, not a default."), edit,
        el("div", { class: "row" }, ...(decide
          ? [resolve("adopt", "Keep the device's"), resolve("revert", "Put ours back"), resolve("replace", "Replace with the text above", () => ({ content: content() }))]
          : [el("button", { onclick: doing(async () => ask("PUT", at, { schema: c.schema || 1, content: content() }, `${c.domain}: sent`)) }, "Send")]))) : null);
  }) : el("p", { class: "quiet" }, "It hasn't reported any")));
}

function chart({ name, points }) {
  const [label, suffix, scale] = unit(name);
  const data = points.map(([t, v]) => [new Date(t).getTime(), v === null ? null : v / scale]);
  const values = data.map((p) => p[1]).filter((v) => v !== null);
  if (!values.length) return el("p", { class: "quiet" }, "None in this period. A held device sends none.");
  const W = 1000, H = 200, L = 60, R = 990, T = 24, B = 172;
  let lo = Math.min(...values), hi = Math.max(...values);
  const pad = (hi - lo) * 0.1 || Math.abs(hi) * 0.05 || 1; lo -= pad; hi += pad;
  const t0 = data[0][0], t1 = Math.max(data[data.length - 1][0], t0 + 1000);
  const x = (t) => L + ((t - t0) / (t1 - t0)) * (R - L), y = (v) => B - ((v - lo) / (hi - lo)) * (B - T);
  const digits = hi - lo < 1 ? 2 : hi - lo < 20 ? 1 : 0;
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${label} over time`, preserveAspectRatio: "none" });
  const frame = el("div", { class: "chart" });
  for (let i = 0; i <= 2; i++) {
    const v = lo + ((hi - lo) * i) / 2;
    s.append(svg("line", { class: "grid", x1: L, x2: R, y1: y(v), y2: y(v) }), svg("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, v.toFixed(digits)));
  }
  s.append(svg("text", { x: L, y: 14 }, suffix ? `${label}, ${suffix}` : label), svg("text", { x: L, y: H - 8 }, new Date(t0).toLocaleTimeString()),
    svg("text", { x: R, y: H - 8, "text-anchor": "end" }, new Date(t1).toLocaleTimeString()));
  // A failed reading is a gap, not a line across it.
  let d = "", pen = "M";
  for (const [t, v] of data) { if (v === null) pen = "M"; else { d += `${pen}${x(t).toFixed(1)} ${y(v).toFixed(1)}`; pen = "L"; } }
  s.append(svg("path", { class: "line", d }));
  const cross = svg("line", { class: "cross", y1: T, y2: B, visibility: "hidden" }), dot = svg("circle", { class: "dot", r: 5, visibility: "hidden" });
  s.append(cross, dot);
  const tip = el("div", { class: "tip", hidden: true });
  frame.addEventListener("pointermove", (e) => {
    const box = s.getBoundingClientRect(), t = t0 + (((e.clientX - box.left) / box.width * W - L) / (R - L)) * (t1 - t0);
    const p = data.reduce((a, b) => (Math.abs(b[0] - t) < Math.abs(a[0] - t) ? b : a));
    cross.setAttribute("x1", x(p[0])); cross.setAttribute("x2", x(p[0])); cross.setAttribute("visibility", "visible");
    dot.setAttribute("visibility", p[1] === null ? "hidden" : "visible");
    if (p[1] !== null) { dot.setAttribute("cx", x(p[0])); dot.setAttribute("cy", y(p[1])); }
    tip.replaceChildren(el("strong", {}, p[1] === null ? "The reading failed" : `${p[1].toFixed(2)} ${suffix}`), ` ${new Date(p[0]).toLocaleTimeString()}`);
    tip.hidden = false;
    tip.style.left = `${Math.min((x(p[0]) / W) * box.width + 10, box.width - tip.offsetWidth)}px`;
  });
  frame.addEventListener("pointerleave", () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); });
  frame.append(s, tip);
  return [frame, el("details", {}, el("summary", {}, "As a table"),
    table(["When", suffix ? `${label}, ${suffix}` : label], data.slice(-50).reverse().map(([t, v]) => [when(t), v === null ? "failed" : v.toFixed(2)]), ""))];
}

function signInPage() {
  view++; clearTimeout(timer);
  const name = el("input", { autocomplete: "username", required: true, maxlength: "32" });
  const password = el("input", { type: "password", autocomplete: "current-password", required: true, maxlength: "200" });
  main.replaceChildren(el("section", {}, el("h1", {}, "Sign in"), el("form", { class: "sign-in", onsubmit: doing(async () => {
    session = await api("POST", "/session", { name: name.value, password: password.value }); route();
  }) }, el("label", {}, "Name", name), el("label", {}, "Password", password), el("button", {}, "Sign in"),
  el("p", { class: "quiet" }, "./demo.sh passwords shows the three operators' passwords. One can operate, one release, one maintain."))));
  name.focus();
}

function route() {
  document.getElementById("nav").hidden = !session;
  const who = document.getElementById("who");
  who.replaceChildren();
  lookAtFleet().catch(() => {});        // no banner for who isn't signed in
  if (!session) return signInPage();
  who.append(`${session.name} (${[session.can_operate && "operates", session.can_release && "releases", session.can_maintain && "maintains"].filter(Boolean).join(", ")}) `,
    el("button", { onclick: doing(async () => { await api("DELETE", "/session"); session = null; route(); }) }, "Sign out"));
  const device = location.hash.match(/^#\/device\/(.+)$/);
  if (device) return devicePage(decodeURIComponent(device[1]));
  return ({ "#/audit": auditPage, "#/firmware": firmwarePage, "#/batches": batchesPage, "#/sites": sitesPage }[location.hash] || devicesPage)();
}
window.addEventListener("hashchange", route);
api("GET", "/session").then((s) => { session = s; }, () => {}).then(route);
