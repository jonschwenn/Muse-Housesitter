"use strict";
const ink = document.body.classList.contains("eink");
const root = document.getElementById("dashboard");
const failure = document.getElementById("load-error");
let saved = null;
const clean = (v, limit = 256) =>
  // Only strings and numbers are shown as text; objects, arrays, booleans and
  // null are "Unknown" rather than "[object Object]".
  typeof v !== "string" && !(typeof v === "number" && Number.isFinite(v))
    ? "Unknown"
    : String(v)
        .replace(/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f]/g, "")
        .slice(0, limit);
function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (text != null) n.textContent = clean(text, 4000);
  if (cls) n.className = cls;
  return n;
}
function add(parent, ...nodes) {
  parent.append(...nodes);
  return parent;
}
// A reading is usable only if it is a finite number. Anything else (null, a
// string, an object) shows as "Unknown", never as a reference label.
const usable = (v) => typeof v === "number" && Number.isFinite(v);
const F = HousesitterFormat;
const num = (v, unit = "", fmt = F.whole) =>
  usable(v) ? `${fmt(v)}${unit ? " " + unit : ""}` : "Unknown";
// Channels, widths and durations retain their original display precision.
const raw = (v) => (usable(v) ? String(v) : "Unknown");
// Display name for a client or AP. Name and id can both be missing.
const named = (x, fallback = "Unnamed device") => x.name || x.id || fallback;
function time(v) {
  if (!v) return "Unknown time";
  const d = new Date(v);
  return Number.isNaN(d.getTime())
    ? "Unknown time"
    : d.toISOString().slice(0, 16).replace("T", " · ") + " UTC";
}
function age(d, s) {
  const secs = Math.floor((Date.parse(d.generated_at) - Date.parse(s.collected_at)) / 1000);
  // A negative age means the clocks disagree; don't present that as fresh.
  return Number.isNaN(secs) || secs < 0
    ? "Age unknown"
    : secs < 60
      ? `${secs} seconds old`
      : secs < 3600
        ? `${Math.floor(secs / 60)} minutes old`
        : `${Math.floor(secs / 3600)} hours old`;
}
function panel(title, cls = "") {
  const n = el("section", null, "panel " + cls);
  n.append(el("h2", title));
  return n;
}
const bands = ["2.4GHz", "5GHz", "6GHz", "unknown"];
const bandName = (band) => band === "unknown" ? "Unknown band" : band.replace("GHz", " GHz");

const bandFields = {
  radio_count: ["Radios"],
  state: ["Radio state"],
  channel: ["Channel"],
  channel_setting: ["Channel setting"],
  width_mhz: ["Channel width", "MHz"],
  tx_power_dbm: ["Transmit power", "dBm"],
  tx_power_mode: ["Transmit power setting"],
  channel_utilization_pct: ["Channel utilization", "%", F.utilizationText],
  other_airtime_pct: ["Other airtime", "%", F.pct],
  neighbour_scan: ["Neighbour scan"],
  client_count: ["WiFi clients"],
  client_count_reported: ["Controller client count"],
  signal_clients_with_data: ["Clients with signal data"],
  signal_median_dbm: ["Median signal", "dBm", F.signalText, F.signalLabel],
  rate_basis: ["Rate basis"],
  tx_rate_clients_with_data: ["Clients with AP-to-device rate data"],
  tx_rate_median_mbps: ["Median AP-to-device rate", "Mbps", F.mbps],
  rx_rate_clients_with_data: ["Clients with device-to-AP rate data"],
  rx_rate_median_mbps: ["Median device-to-AP rate", "Mbps", F.mbps],
  retry_clients_with_data: ["Clients with recent retry data"],
  tx_retry_pct_recent_median: ["Median recent retry", "%", F.pct1],
};
const clientFields = {
  band: ["Band"],
  ap_name: ["AP"],
  ap_id: ["AP ID"],
  ssid: ["SSID"],
  channel: ["Channel"],
  wifi_standard: ["WiFi standard"],
  wifi_standard_raw: ["Reported WiFi standard"],
  signal_dbm: ["Signal", "dBm", F.signalText, F.signalLabel],
  noise_dbm: ["Noise", "dBm"],
  tx_rate_mbps: ["AP-to-device rate", "Mbps", F.mbps],
  rx_rate_mbps: ["Device-to-AP rate", "Mbps", F.mbps],
  satisfaction_pct: ["UniFi satisfaction", "%", F.pct],
  tx_retry_pct_cumulative: ["Cumulative retry", "%", F.retryText],
  tx_retry_pct_recent: ["Recent retry", "%", F.pct1],
  connected_s: ["Connected", "s"],
  idle_s: ["Idle", "s"],
};
function comparison([label, unit, format, reference], before, after) {
  const display = (value, formatter = format || raw) => usable(value)
    ? num(value, unit, formatter).replace(/^-/, "−")
    : clean(value);
  let p = display(before);
  let c = display(after);
  if (p === c && usable(before) && usable(after) && before !== after) {
    p = display(before, raw);
    c = display(after, raw);
  }
  const suffix = reference && usable(after) ? `, now ${reference(after)}` : "";
  return add(el("div", null, "metric"),
    el("small", label),
    add(el("strong"), el("span", p, "before"), el("span", " → " + c + suffix)));
}
function compareFields(parent, fields, before, after, includeUnchanged = false) {
  for (const [key, field] of Object.entries(fields)) {
    if (includeUnchanged || (before?.[key] ?? null) !== (after?.[key] ?? null))
      parent.append(comparison(field, before?.[key], after?.[key]));
  }
}
function overallChanges(before, after) {
  const overall = add(el("section"), el("h3", "Overall"));
  const metrics = el("div", null, "metrics");
  compareFields(metrics, {
    client_count: ["WiFi clients"],
    no_ap_client_count: ["No-AP devices"],
  }, before.summary, after.summary, true);
  const online = (s) => `${F.whole(s.summary.ap_online_count)} of ${F.whole(s.summary.ap_count)}`;
  metrics.append(comparison(["APs online"], online(before), online(after)));
  metrics.append(comparison(["Warnings"], before.warnings.length, after.warnings.length));
  for (const band of bands) {
    const count = (s) => list(s.summary.clients_by_band).find((b) => b.band === band)?.count;
    metrics.append(comparison([`Clients · ${bandName(band)}`], count(before), count(after)));
  }
  const recent = (s) => s.clients.filter((c) => usable(c.tx_retry_pct_recent)).length;
  metrics.append(comparison(["Clients with recent retry data"], recent(before), recent(after)));
  metrics.append(comparison(["Controller version"],
    before.source?.controller_version, after.source?.controller_version));
  return add(overall, metrics);
}
const byId = (records) => new Map(records.map((record) => [record.id, record]));
function clientsByAPBand(clients) {
  const groups = new Map();
  for (const client of clients) {
    if (!groups.has(client.ap_id)) groups.set(client.ap_id, new Map());
    const byBand = groups.get(client.ap_id);
    if (!byBand.has(client.band)) byBand.set(client.band, []);
    byBand.get(client.band).push(client.id);
  }
  return groups;
}
function clientChanges(title, ids, before, after) {
  const details = add(el("details"), el("summary", title));
  details.addEventListener("toggle", () => {
    if (!details.open || details.children.length > 1) return;
    for (const id of ids) {
      const p = before.get(id);
      const c = after.get(id);
      const row = add(el("article", null, "change"), el("h4", named(c || p)));
      if (!p || !c) row.append(el("p", p ? "Gone" : "New", "tag"));
      const metrics = el("div", null, "metrics");
      compareFields(metrics, clientFields, p, c, true);
      details.append(add(row, metrics));
    }
  });
  return details;
}
function apBandChanges(before, after, oldClients, newClients) {
  const section = add(el("section"), el("h3", "APs by band"));
  const oldAPs = byId(before.aps);
  const newAPs = byId(after.aps);
  const oldGroups = clientsByAPBand(before.clients);
  const newGroups = clientsByAPBand(after.clients);
  for (const id of new Set([...newAPs.keys(), ...oldAPs.keys()])) {
    const p = oldAPs.get(id);
    const c = newAPs.get(id);
    for (const band of bands) {
      const previous = p?.bands.find((entry) => entry.band === band);
      const latest = c?.bands.find((entry) => entry.band === band);
      if (!previous && !latest) continue;
      const title = `${clean(named(c || p))} · ${bandName(band)}`;
      const row = add(el("article", null, "change"), el("h4", title));
      if (!previous || !latest) row.append(el("span", latest ? "New band" : "Gone band", "tag"));
      const metrics = el("div", null, "metrics");
      compareFields(metrics, bandFields, previous, latest);
      // Uptime grows between any two snapshots, so it is shown as a
      // measurement on every row and never counts as a band change. The
      // page draws no conclusion from it (DASHBOARD §4.5).
      const uptime = el(
        "p",
        `AP uptime ${num(p?.uptime_s, "s", raw)} → ${num(c?.uptime_s, "s", raw)}`,
        "muted",
      );
      const ids = new Set([
        ...(newGroups.get(id)?.get(band) || []),
        ...(oldGroups.get(id)?.get(band) || []),
      ]);
      if (metrics.childElementCount) row.append(metrics);
      const count = `${ids.size} ${ids.size === 1 ? "client" : "clients"}`;
      if (!metrics.childElementCount && previous && latest) {
        const unchanged = title + " · No band changes";
        row.replaceChildren(ids.size
          ? clientChanges(`${unchanged} · ${count}`, ids, oldClients, newClients)
          : el("h4", unchanged));
        row.append(uptime);
      } else {
        row.append(uptime);
        if (ids.size) row.append(clientChanges(count, ids, oldClients, newClients));
      }
      section.append(row);
    }
  }
  if (section.children.length === 1) section.append(el("p", "No AP bands in either snapshot."));
  return section;
}
function whatStayed(before, after, aps) {
  const latestAPs = byId(aps);
  const section = add(el("section"), el("h3", "What stayed"));
  for (const [label, matches] of [
    ["Very weak signal (below −75 dBm)", (c) => F.signalLabel(c.signal_dbm) === "very weak"],
    ["On 2.4 GHz", (c) => c.band === "2.4GHz"],
    ["Cumulative retry above 20%", (c) => F.retryLabel(c.tx_retry_pct_cumulative) === "high"],
  ]) {
    const groups = new Map();
    for (const [id, c] of after) {
      const p = before.get(id);
      if (!p || !matches(p) || !matches(c)) continue;
      const band = p.band === c.band
        ? bandName(c.band)
        : `${bandName(p.band)} → ${bandName(c.band)}`;
      const vendor = clean(c.vendor);
      const group = JSON.stringify([c.ap_id, vendor, band]);
      groups.set(group, (groups.get(group) || 0) + 1);
    }
    section.append(el("h4", label));
    if (!groups.size) {
      section.append(el("p", "0 clients"));
      continue;
    }
    const counts = el("ul");
    for (const [group, count] of groups) {
      const [apId, vendor, band] = JSON.parse(group);
      const ap = clean(latestAPs.get(apId)?.name ?? apId ?? "Unknown AP");
      counts.append(el("li", `${count} · ${ap} · ${vendor} · ${band}`));
    }
    section.append(counts);
  }
  return section;
}
function changePanel(w) {
  const section = panel("What changed", "change-view");
  const { previous, latest } = w;
  if (!previous)
    return add(section, el("p", "A second saved snapshot enables comparison.", "muted"));
  section.append(overallChanges(previous, latest));
  if (idsHidden(previous) || idsHidden(latest))
    return add(section, el("p", "Matching is off because identifiers are hidden."));
  const oldClients = byId(previous.clients);
  const newClients = byId(latest.clients);
  return add(section, apBandChanges(previous, latest, oldClients, newClients),
    whatStayed(oldClients, newClients, latest.aps));
}
// Upstream data is untrusted (AGENTS rule 8). Coerce every list the page
// iterates to an array and drop non-object records, so one null or wrong type
// can't stop the rest of the page from rendering.
const list = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x === "object") : []);
const obj = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v : null);
function snapshot(v) {
  const s = obj(v);
  if (!s) return null;
  return {
    ...s,
    warnings: Array.isArray(s.warnings) ? s.warnings : [],
    clients: list(s.clients),
    aps: list(s.aps).map((a) => ({ ...a, radios: list(a.radios), bands: list(a.bands) })),
  };
}
function normalise(d) {
  const out = { ...d, modules: list(d.modules) };
  const w = obj(d.unifi_wifi);
  const latest = w && snapshot(w.latest);
  out.unifi_wifi = latest
    ? {
        ...w,
        latest,
        previous: snapshot(w.previous),
        snapshots: { ...obj(w.snapshots), recent: list(obj(w.snapshots)?.recent) },
      }
    : null;
  return out;
}
// With identifiers hidden (D24) every AP and client id is null, so a null
// ap_id no longer means the client's AP is unknown. Module ids are never
// null otherwise.
function idsHidden(snap) {
  return snap.aps.some((a) => a.id === null) || snap.clients.some((c) => c.id === null);
}

// WiFi clients whose AP is not in aps; none can be told apart when ids are hidden.
function unknownAPClients(snap) {
  return idsHidden(snap) ? [] : snap.clients.filter((c) => c.ap_id === null);
}

function render(d) {
  const frag = document.createDocumentFragment();
  const w = d.unifi_wifi;
  const module = d.modules.find((m) => m.id === "unifi_wifi");
  const intro = el("div", null, "intro");
  const heading = el("div");
  add(
    heading,
    el("div", d.house_label || "Your house", "eyebrow"),
    el("h1", "A closer look at change."),
    el("p", "Two saved moments. The differences, side by side.", "muted"),
  );
  intro.append(heading);
  if (w)
    intro.append(
      add(
        el("div", null, "age"),
        el("strong", age(d, w.latest)),
        el("span", "Collected " + time(w.latest.collected_at)),
      ),
    );
  frag.append(intro);
  if (module?.status === "error") {
    const notice = el("div", null, "notice");
    add(
      notice,
      el(
        "strong",
        w ? "Last collection failed · showing last good data" : "Collection failed · no saved data",
      ),
      el("div", module.last_error?.message || "The last attempt failed."),
      el(
        "div",
        `${clean(module.last_error?.code)} · attempted ${time(module.last_attempt_at)}`,
        "source",
      ),
    );
    frag.append(notice);
  }
  if (ink) {
    renderInkPage(frag, d, w, module);
    root.replaceChildren(frag);
    fitInk();
    return;
  }
  if (w) {
    for (const warning of w.latest.warnings)
      frag.append(el("div", "Collection warning: " + clean(warning), "notice"));
    const snapshots = el("div", null, "snapshots");
    for (const [label, s] of [
      ["BEFORE", w.previous],
      ["AFTER", w.latest],
    ]) {
      const n = el("section", null, "snapshot");
      add(
        n,
        el("div", label, "eyebrow"),
        el("strong", s?.label || (s ? "Unlabelled snapshot" : "No previous snapshot")),
        el(
          "span",
          s ? time(s.collected_at) : "A second saved snapshot enables comparison.",
          "time",
        ),
      );
      snapshots.append(n);
    }
    frag.append(snapshots);
    const grid = el("div", null, "primary-grid");
    grid.append(changePanel(w), add(el("aside"), notePanel(d)));
    frag.append(grid);
    const history = panel("02 / Saved moments");
    history.append(
      el(
        "p",
        `${num(w.snapshots.total)} snapshots saved · showing ${F.whole(w.snapshots.recent.length)} most recent · newest first`,
        "muted",
      ),
    );
    const list = el("ol", null, "history");
    list.tabIndex = 0;
    list.setAttribute("aria-label", "Snapshot timeline, scroll horizontally");
    for (const s of w.snapshots.recent) {
      const li = el("li");
      add(
        li,
        el("div", time(s.collected_at), "time"),
        el("strong", s.label || "Unlabelled snapshot"),
        el("p", `${F.whole(s.client_count)} devices · ${F.whole(s.ap_count)} APs`),
      );
      list.append(li);
    }
    history.append(list);
    frag.append(history);
    const aps = panel("03 / Current access points");
    aps.append(
      el(
        "p",
        "An access point (AP) connects WiFi devices. Counts below are reported by the controller and can differ from the device list.",
        "aside-note",
      ),
    );
    const apGrid = el("div", null, "ap-grid");
    const prevAPs = new Map((w.previous?.aps || []).map((a) => [a.id, a]));
    for (const ap of w.latest.aps) {
      const card = el("article", null, "ap");
      add(
        card,
        el("h3", named(ap, "Unnamed access point")),
        el("p", `${ap.online ? "Online" : "Offline"} · ${num(ap.client_count)} controller devices`),
        el("p", `ID ${clean(ap.id)} · ${clean(ap.model)}`, "source"),
      );
      const pa = prevAPs.get(ap.id);
      if (w.previous)
        card.append(
          el(
            "p",
            pa
              ? `Before: ${pa.online ? "online" : "offline"} · ${num(pa.client_count)} controller devices`
              : "New AP in this snapshot",
            "source",
          ),
        );
      for (const r of ap.radios) {
        const radio = el("div", null, "radio");
        add(
          radio,
          el("strong", `${clean(r.band)} · channel ${num(r.channel, "", raw)} · ${num(r.width_mhz, "MHz", raw)}`),
          el(
            "div",
            `Channel utilization ${num(r.channel_utilization_pct, "%", F.utilizationText)} · ${F.utilizationLabel(r.channel_utilization_pct)}`,
          ),
          el(
            "div",
            `Cumulative retries ${num(r.tx_retry_pct_cumulative, "%", F.retryText)} · ${F.retryLabel(r.tx_retry_pct_cumulative)}`,
          ),
          el(
            "div",
            `${num(r.client_count)} controller devices · Satisfaction ${num(r.satisfaction_pct, "%", F.pct)}`,
          ),
        );
        const more = el("div");
        add(
          more,
          el("strong", "Radio details"),
          el(
            "p",
            `Channel setting ${clean(r.channel_setting)} · Power ${num(r.tx_power_dbm, "dBm", F.dbm)} (${clean(r.tx_power_mode)}) · Self receive ${num(r.self_rx_pct, "%", F.pct)} · Self transmit ${num(r.self_tx_pct, "%", F.pct)}`,
          ),
        );
        radio.append(more);
        card.append(radio);
      }
      const more = el("div");
      add(
        more,
        el("strong", "AP details"),
        el(
          "p",
          `Firmware ${clean(ap.firmware)} · Uptime ${num(ap.uptime_s, "s", raw)} · Uplink ${clean(ap.uplink_type)} ${num(ap.uplink_speed_mbps, "Mbps")} · Satisfaction ${num(ap.satisfaction_pct, "%", F.pct)}`,
        ),
      );
      card.append(more);
      card.append(apClients(w.latest.clients.filter((c) => c.ap_id === ap.id)));
      apGrid.append(card);
    }
    const goneAPs = (w.previous?.aps || []).filter((a) => !w.latest.aps.some((b) => b.id === a.id));
    for (const a of goneAPs)
      apGrid.append(el("p", `Gone AP: ${clean(named(a, "Unnamed access point"))}`));
    aps.append(apGrid);
    const unplaced = unknownAPClients(w.latest);
    if (unplaced.length) {
      const details = el("details");
      details.append(el(
        "summary",
        `${F.whole(unplaced.length)} WiFi ${unplaced.length === 1 ? "device" : "devices"} on an unknown AP`,
      ));
      details.append(apClients(unplaced));
      aps.append(details);
    }
    const noAP = w.latest.no_ap_clients || [];
    const noAPCount = w.latest.summary.no_ap_client_count || 0;
    if (noAPCount > 0) {
      const details = el("details");
      details.append(el(
        "summary",
        `${F.whole(noAPCount)} ${noAPCount === 1 ? "device" : "devices"} with no WiFi AP${noAPCount > noAP.length ? ` · showing ${F.whole(noAP.length)} of ${F.whole(noAPCount)}` : ""}`,
      ));
      details.append(el(
        "p",
        "The controller listed these with no access point, for example a speaker linked through a soundbar or a device behind a bridge. They have no radio readings.",
        "aside-note",
      ));
      for (const c of noAP)
        details.append(el(
          "div",
          `${clean(c.name || "Unnamed device")} · ${clean(c.vendor)} · ${clean(c.ip)}`,
          "no-ap-client",
        ));
      aps.append(details);
    }
    frag.append(aps);
    frag.append(clientPanel(w.latest));
    frag.append(glossary());
    frag.append(
      el(
        "p",
        `Source: ${clean(w.latest.source.kind)} / ${clean(w.latest.source.flavor)} · Site ${clean(w.latest.source.site)} · Controller ${clean(w.latest.source.controller_version)} · Housesitter ${clean(d.housesitter_version)}`,
        "source",
      ),
    );
  } else if (module) {
    const empty = panel(
      module.status === "never" ? "No saved moments yet." : "No snapshot to display.",
      "empty",
    );
    empty.append(
      el(
        "p",
        module.status === "never"
          ? "UniFi WiFi has never been collected. A saved snapshot will appear here after Muse or the owner runs a command."
          : module.status === "error"
            ? "Every collection attempt has failed. There is no earlier successful snapshot to show."
            : "No saved snapshot is available.",
      ),
    );
    frag.append(empty);
    frag.append(notePanel(d));
  } else {
    frag.append(notePanel(d));
  }
  root.replaceChildren(frag);
}
function apClients(clients) {
  const list = el("div", null, "ap-clients");
  list.append(el("h4", `${F.whole(clients.length)} devices in saved list`));
  for (const c of clients) {
    const row = el("article", null, "ap-client");
    add(
      row,
      el("strong", named(c)),
      el("div", `${clean(c.band)} · ${clean(c.ssid)} · Channel ${num(c.channel, "", raw)}`),
      el("div", `${num(c.signal_dbm, "dBm", F.signalText)} · ${F.signalLabel(c.signal_dbm)}`),
      el(
        "div",
        `AP → device ${num(c.tx_rate_mbps, "Mbps", F.mbps)} · Device → AP ${num(c.rx_rate_mbps, "Mbps", F.mbps)}`,
      ),
      el(
        "div",
        `Cumulative retries ${num(c.tx_retry_pct_cumulative, "%", F.retryText)} · ${F.retryLabel(c.tx_retry_pct_cumulative)}`,
      ),
      el("small", c.id, "source"),
    );
    list.append(row);
  }
  return list;
}
function noteText(value) {
  if (typeof value !== "string") return "Unknown";
  return Array.from(value.replace(/[\p{Cc}\p{Cf}\p{Cs}]/gu, (c) => c === "\n" ? c : ""))
    .slice(0, 2000).join("");
}
function noteTime(d) {
  const note = d.muse_note;
  const latestId = note.about?.latest_id;
  const older = latestId != null && latestId !== d.unifi_wifi?.latest.id;
  return time(note.written_at) + (older ? " · about older data" : "");
}
function notePanel(d) {
  const n = panel("Muse’s analysis", "note");
  if (!d.muse_note) return add(n, el("p", "No note has been saved."));
  const body = el("p");
  body.textContent = noteText(d.muse_note.text);
  return add(n, body, el("div", noteTime(d), "aside-note"));
}
function clientPanel(s) {
  const n = panel("04 / All current devices");
  const controls = el("div", null, "search");
  const label = el("label", "Find a device");
  const search = el("input");
  search.type = "search";
  search.id = "device-search";
  label.htmlFor = search.id;
  add(controls, label, search);
  n.append(controls);
  const content = el("div");
  n.append(content);
  let page = 0;
  function draw() {
    const q = search.value.toLowerCase();
    const rows = s.clients.filter((c) =>
      [c.name, c.id, c.ap_name, c.ssid, c.band].some((v) => clean(v).toLowerCase().includes(q)),
    );
    const wrap = el("div", null, "table-wrap");
    wrap.tabIndex = 0;
    wrap.setAttribute("aria-label", "Current device table, scroll horizontally");
    const table = el("table");
    const thead = el("thead");
    const tr = el("tr");
    for (const t of [
      "Device / ID",
      "AP / SSID",
      "Band / Channel",
      "Signal",
      "Negotiated rates",
      "Retries / Satisfaction",
      "More readings",
    ]) {
      const th = el("th", t);
      th.scope = "col";
      tr.append(th);
    }
    thead.append(tr);
    table.append(thead);
    const body = el("tbody");
    for (const c of rows.slice(page * 30, page * 30 + 30)) {
      const row = el("tr");
      row.append(
        add(
          el("td"),
          el("strong", c.name || "Unnamed device"),
          el("small", c.id),
          el("small", c.private_mac ? "Private address" : ""),
        ),
      );
      row.append(
        add(el("td"), el("div", c.ap_name || c.ap_id || "AP unknown"), el("small", c.ssid)),
      );
      row.append(add(el("td"), el("div", c.band), el("small", "Channel " + num(c.channel, "", raw))));
      row.append(
        add(el("td"), el("strong", num(c.signal_dbm, "dBm", F.signalText)), el("small", F.signalLabel(c.signal_dbm))),
      );
      row.append(
        add(
          el("td"),
          el("div", "AP → device " + num(c.tx_rate_mbps, "Mbps", F.mbps)),
          el("small", "Device → AP " + num(c.rx_rate_mbps, "Mbps", F.mbps)),
        ),
      );
      row.append(
        add(
          el("td"),
          el("div", `${num(c.tx_retry_pct_cumulative, "%", F.retryText)} · ${F.retryLabel(c.tx_retry_pct_cumulative)}`),
          el("small", "Satisfaction " + num(c.satisfaction_pct, "%", F.pct)),
        ),
      );
      const details = el("div");
      add(
        details,
        el("strong", "Details"),
        el(
          "p",
          `IP ${clean(c.ip)} · Vendor ${clean(c.vendor)} · WiFi ${clean(c.wifi_standard)} (raw ${clean(c.wifi_standard_raw)}) · Noise ${num(c.noise_dbm, "dBm", F.dbm)} · Recent retries ${num(c.tx_retry_pct_recent, "%", F.pct1)} · Connected ${num(c.connected_s, "s", raw)} · Idle ${num(c.idle_s, "s", raw)} · Guest ${c.guest == null ? "Unknown" : c.guest ? "Yes" : "No"}`,
        ),
      );
      row.append(add(el("td"), details));
      body.append(row);
    }
    table.append(body);
    wrap.append(table);
    const nav = el("div", null, "pagination");
    const back = el("button", "← Previous");
    back.type = "button";
    back.disabled = page === 0;
    back.addEventListener("click", () => {
      page--;
      draw();
    });
    const next = el("button", "Next →");
    next.type = "button";
    next.disabled = (page + 1) * 30 >= rows.length;
    next.addEventListener("click", () => {
      page++;
      draw();
    });
    add(
      nav,
      back,
      el(
        "span",
        `${F.whole(rows.length ? page * 30 + 1 : 0)}–${F.whole(Math.min((page + 1) * 30, rows.length))} of ${F.whole(rows.length)}`,
      ),
      next,
    );
    content.replaceChildren(wrap, nav);
  }
  search.addEventListener("input", () => {
    page = 0;
    draw();
  });
  draw();
  return n;
}
const terms = [
  ["dBm", "Signal strength as heard by the AP. Closer to zero is stronger."],
  ["Band", "The frequency family: 2.4, 5 or 6 GHz. Unknown means it was not reported."],
  ["Channel", "The numbered part of a band used by the radio."],
  ["Channel width", "How much spectrum a radio uses, measured in MHz."],
  ["Channel utilization", "How busy the channel is, including other networks the AP hears."],
  [
    "Negotiated rate",
    "The WiFi link rate in Mbps, in each direction. It is not measured download speed.",
  ],
  [
    "Retries",
    "Transmissions sent again. Cumulative figures cover the association or time since counters reset. Recent figures use UniFi’s own window.",
  ],
  ["Satisfaction", "UniFi’s own experience score, shown as a percentage without a label."],
];
function glossary() {
  const n = panel("Reading the numbers");
  const grid = el("div", null, "glossary");
  for (const [t, desc] of terms)
    grid.append(add(el("p"), el("strong", t + ". "), el("span", desc)));
  n.append(grid);
  n.append(
    el(
      "p",
      "A snapshot is one moment. Readings jitter. Unknown means the controller did not report a value. Device names, labels and notes are untrusted text.",
      "aside-note",
    ),
  );
  return n;
}
// E-ink text is shortened against actual font metrics, with a visible ellipsis.
// No CSS clipping or line clamps: every rendered line fits its allotted space.
function fitInk() {
  for (const node of root.querySelectorAll("[data-fit]")) {
    const full = node.textContent;
    node.setAttribute("aria-label", full);
    node.title = full;
    const maxLines = Number(node.dataset.fit);
    const style = getComputedStyle(node);
    const height =
      parseFloat(style.lineHeight) * maxLines +
      parseFloat(style.paddingTop) +
      parseFloat(style.paddingBottom) +
      parseFloat(style.borderTopWidth) +
      parseFloat(style.borderBottomWidth);
    if (node.scrollWidth <= node.clientWidth && node.getBoundingClientRect().height <= height + 1)
      continue;
    const characters = Array.from(full);
    let lo = 0,
      hi = characters.length;
    while (lo < hi) {
      const mid = Math.ceil((lo + hi) / 2);
      node.textContent = characters.slice(0, mid).join("").trimEnd() + "…";
      if (node.scrollWidth <= node.clientWidth && node.getBoundingClientRect().height <= height + 1)
        lo = mid;
      else hi = mid - 1;
    }
    node.textContent = characters.slice(0, lo).join("").trimEnd() + "…";
  }
}
function inkText(tag, text, cls, lines = 1) {
  const n = el(tag, text, cls);
  n.dataset.fit = lines;
  return n;
}
function renderInkPage(frag, d, w, module) {
  // Replace the screen introduction and notices with a deliberately bounded sheet.
  frag.replaceChildren();
  const top = el("div", null, "ink-top");
  add(
    top,
    inkText("h1", d.house_label || "Your house"),
    el("span", w ? age(d, w.latest) : "No saved data"),
  );
  frag.append(top);
  if (module?.status === "error")
    frag.append(
      inkText(
        "p",
        "Last collection failed: " +
          clean(module.last_error?.message || "The last attempt failed."),
        "ink-error",
      ),
    );
  if (w) {
    const s = w.latest;
    frag.append(
      inkText(
        "p",
        `${F.whole(s.summary.client_count)} devices · ${F.whole(s.summary.ap_online_count)} / ${F.whole(s.summary.ap_count)} APs online · Collected ${time(s.collected_at)}`,
        "ink-counts",
      ),
    );
    frag.append(
      inkText(
        "p",
        `Latest: ${clean(s.label || "Unlabelled")} | Previous: ${clean(w.previous ? w.previous.label || "Unlabelled" : "No previous snapshot")}`,
        "ink-labels",
      ),
    );
    const grid = el("div", null, "ink-grid");
    const aps = el("section", null, "ink-aps");
    aps.append(el("h2", "Access points / listed devices"));
    for (const a of s.aps) {
      const row = el("article", null, "ink-ap");
      add(
        row,
        inkText("strong", named(a, "Unnamed access point")),
        el(
          "span",
          `${a.online ? "Online" : "OFFLINE"} · ${F.whole(s.clients.filter((c) => c.ap_id === a.id).length)} devices`,
        ),
      );
      aps.append(row);
    }
    const clients = el("section", null, "ink-clients");
    clients.append(el("h2", "Devices / lowest reported signal"));
    const unplacedSet = new Set(unknownAPClients(s));
    const selected = s.clients.filter((c) => !unplacedSet.has(c))
      .sort((a, b) => (a.signal_dbm ?? Infinity) - (b.signal_dbm ?? Infinity))
      .slice(0, 3);
    for (const c of selected) {
      const row = el("article", null, "ink-client");
      add(
        row,
        inkText("strong", named(c)),
        inkText("span", `${num(c.signal_dbm, "dBm", F.signalText)} · ${F.signalLabel(c.signal_dbm)} · ${clean(c.band)}`),
        inkText(
          "span",
          `AP → device ${num(c.tx_rate_mbps, "Mbps", F.mbps)} · Retries ${num(c.tx_retry_pct_cumulative, "%", F.retryText)}`,
        ),
      );
      clients.append(row);
    }
    const unplaced = unplacedSet.size;
    clients.append(
      el(
        "p",
        `+ ${F.whole(s.clients.length - selected.length)} more devices${unplaced ? " · " + F.whole(unplaced) + " unknown AP" : ""}${s.summary.no_ap_client_count > 0 ? " · " + F.whole(s.summary.no_ap_client_count) + " no AP" : ""}`,
      ),
    );
    add(grid, aps, clients);
    frag.append(grid);
    frag.append(
      inkText(
        "p",
        `${num(w.snapshots.total)} saved moments · Latest ${time(s.collected_at)} | Previous ${time(w.previous?.collected_at)}`,
        "ink-history",
      ),
    );
    if (s.warnings.length)
      frag.append(
        inkText(
          "p",
          "Collection warning: " + s.warnings.map((x) => clean(x)).join(" · "),
          "ink-warning",
        ),
      );
  } else if (module) {
    frag.append(
      el(
        "section",
        module.status === "never"
          ? "No saved moments yet. UniFi WiFi has never been collected."
          : module.status === "error"
            ? "No snapshot to display. Every collection attempt has failed."
            : "No snapshot to display.",
        "ink-empty",
      ),
    );
  }
  const note = inkText("p", null, "ink-note",
    module?.status === "error" && w?.latest.warnings.length ? 1 : 2);
  note.textContent = d.muse_note
    ? `Muse’s analysis · ${noteTime(d)} · ${noteText(d.muse_note.text)}`
    : "Muse’s analysis · No note has been saved.";
  frag.append(note);
  frag.append(
    el(
      "p",
      "dBm: signal strength, nearer zero is stronger. Band: frequency family. Channel: numbered frequency; width: spectrum in MHz. Utilization: channel busy time. Negotiated rate: link Mbps, not download speed. Retries: transmissions repeated. Satisfaction: UniFi’s score. Unknown: not reported. Readings jitter.",
      "ink-foot",
    ),
  );
}
async function load() {
  const button = document.getElementById("reload");
  if (button) button.disabled = true;
  try {
    const response = await fetch("api/dashboard" + location.search);
    if (!response.ok) throw new Error("fetch");
    let d;
    try {
      d = await response.json();
    } catch {
      throw new Error("json");
    }
    if (obj(d)?.schema !== "housesitter.dashboard/1") throw new Error("schema");
    try {
      render(normalise(d));
    } catch (err) {
      // render() only replaces the page at the end, so earlier data stays up.
      console.error("housesitter dashboard: render failed", err);
      throw new Error("render");
    }
    saved = d;
    failure.replaceChildren();
  } catch (err) {
    failure.replaceChildren(
      el(
        "div",
        err.message === "schema"
          ? "This page doesn't understand this data version."
          : err.message === "render"
            ? "This data couldn't be displayed: part of it is missing or malformed."
            : err.message === "json"
              ? "Can't load the dashboard data: the reply is not JSON."
              : "Can't load the dashboard data. Reload to try again.",
        "notice",
      ),
    );
    if (!saved) root.replaceChildren(el("p", "No dashboard data has loaded."));
  } finally {
    if (button) button.disabled = false;
  }
}
document.getElementById("reload")?.addEventListener("click", load);
load();
