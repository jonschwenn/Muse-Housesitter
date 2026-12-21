# Dashboard

Status: **contract defined; front end and server built.** This document is
the handoff between the backend (the server and the data it serves) and the
front end (the pages in `web/`). Each side builds against it without waiting
for the other.

## 1. What it is

A read-only dashboard for people to see the house at a glance in a browser,
served by Housesitter on the Pi (default port 8080). Later, the same view can
drive an e-ink display. It shows what Muse last collected. Muse decides when
to collect (D14), so the page changes only when Muse runs a module, or when
the owner runs one by hand.

The dashboard presents data. It does not analyse it: no scores, verdicts, or
advice computed by Housesitter (AGENTS rule 2). Showing the change between
the latest and previous snapshot (for example "−58 → −54 dBm") is
presentation, and is fine. Muse's own analysis can appear in the
`muse_note` panel (§4.2).

## 2. Pieces

```
browser ── GET / , /eink.html, /*.js, /*.css ──▶ housesitter serve
        ── GET /api/dashboard ──────────────────▶   reads saved results only
                                                    never contacts UniFi
                                                    never writes anything
```

- **Server (backend):** `housesitter serve`, a stdlib HTTP server.
  It answers GET and HEAD only, serves `web/` and `/api/dashboard`, binds to
  the address and port in config, and sends the headers in §5.
- **Dev server (exists):** `scripts/dev_dashboard.py` serves `web/` and
  answers `/api/dashboard` from `tests/fixtures/dashboard/<name>.json`. A
  page can choose the fixture with `?fixture=<name>`. This is what the front
  end is built and tested against. Regenerate the fixtures with
  `scripts/make_dashboard_fixtures.py`, never by hand.
- **Front end (exists):** `web/index.html`, `web/eink.html`,
  `web/dashboard.js`, `web/dashboard.css`, and `web/eink.css`, with design
  notes in `web/DESIGN.md`. No build step or external assets. Use
  `housesitter serve` for real saved results and `scripts/dev_dashboard.py`
  for front-end work against fixtures.

## 3. Page contract (front end)

- **Files:** `web/index.html` (the dashboard), `web/eink.html` (the e-ink
  view), and the CSS, JS, and SVG next to them. Both pages live at the
  web root, because the data URL below is relative.
- **No build step:** no npm, bundlers, frameworks loaded from a CDN, web
  fonts from the internet, or third-party code. What is in `web/` is what
  the Pi serves.
- **Data:** each page fetches `api/dashboard` (a relative URL) with the
  page's own query string appended, i.e. `"api/dashboard" + location.search`.
  The real server ignores the query string, and the dev server uses it to
  pick a fixture.
- **Scripts in files only.** The Content-Security-Policy (§5) blocks inline
  `<script>` and `on…=` attributes. Inline `style` attributes are allowed.
  It also requires Trusted Types. In browsers that enforce it, these
  **throw**:
  - assigning a string to `innerHTML` or `outerHTML`, including the common
    `el.innerHTML = ""` to clear an element (use `el.replaceChildren()`)
  - `insertAdjacentHTML`, `document.write`, and `DOMParser.parseFromString`
  - `setTimeout` or `setInterval` with a string

  Build the DOM with `createElement`, `textContent`, `setAttribute` (but
  never `on…` attributes), and `replaceChildren()`. **Test in a
  Chromium-based browser**, which enforces Trusted Types. Other browsers may
  ignore it and hide a violation. `form-action 'none'` also blocks forms, so
  make a reload control a `<button>` with a script handler.
- **Untrusted text.** Every string from the view model is untrusted
  (AGENTS rule 8): device names, AP names, SSIDs, vendors, labels,
  warnings, `house_label`, `last_error.message`, and the Muse note. Insert
  it as text, never as HTML. Never use it as an object key without a
  `Map` (names like `__proto__` exist), and never use it in a URL or a
  `style` value. `tests/fixtures/dashboard/hostile.json` exists to prove
  this.
- **States every page handles**, one fixture each:

  | Fixture | State |
  |---------|-------|
  | `typical` | A normal house with 60 snapshots (so `recent` holds 50 of them), and the before/after speaker story in `previous` and `latest`. |
  | `empty` | The module has never run (`status: never`, `unifi_wifi: null`). |
  | `error` | **Planned:** the last attempt failed; last good data is still shown. |
  | `failed` | No readable data (`status: error`, `unifi_wifi: null`); failed-attempt reporting is **Planned**. |
  | `large` | 8 APs, one of them offline (no radio stats), and 600 clients. |
  | `hostile` | Markup, script, CSS, URL, and prototype-key injection in every text field, including in `previous`. |
  | `edge` | Every nullable field is `null` somewhere (in `previous` too), a client whose band is `unknown`, no-AP devices, a WiFi client whose AP is unknown, an AP without radio stats, and controller counts that disagree with the client list. |

- **Data age:** show how old the data is, so old data is obvious. Compute it
  as `generated_at − collected_at`, not from the browser's clock. That stays
  right when the Pi's and the browser's clocks differ, and keeps fixture
  screenshots stable.
- **Comparing `previous` and `latest`:** match clients by `id`, and APs by
  `id`. Clients only in `latest` are new, and clients only in `previous` are
  gone. Don't match by name: names can repeat. A client with
  `private_mac: true` can come back with a different `id`, so a page may
  note that "new" and "gone" private-address devices could be the same
  device.
- **`index.html`:** works from a phone (360 px wide) to a desktop. Readable
  in light and dark mode. Usable with a keyboard. Doesn't depend on colour
  alone; for example, a weak signal needs a label or icon, not only red.
- **No-AP devices and clients whose AP is unknown:** each group takes one
  collapsed line with a count that can be expanded. The e-ink page shows
  at most a short count for these groups.
- **`eink.html`:** a fixed **800 × 480** layout. Black and white only (no
  greys, no anti-aliasing tricks), large type, no animation, and nothing
  that relies on hover. It must make sense as a still image, because it will
  be rendered to PNG for e-ink panels later. It can't list 600 clients, so it
  shows counts, the APs, and at most a handful of clients. Choosing which
  clients is up to the design, for example the weakest signals, sorted by
  `signal_dbm` and labelled with the reference ranges below. Add a plain
  "+ N more" when it trims.
- **Refreshing:** pages may re-fetch `api/dashboard` (once a minute is
  plenty), or offer a reload button. Fetching from the Pi is fine. The page
  must never trigger collection, and the server offers no way to.
- **When loading fails:** if the request fails, the reply isn't JSON, or
  `schema` isn't `housesitter.dashboard/1`, say so plainly ("Can't load
  the dashboard data" or "This page doesn't understand this data version")
  and keep showing the last data that did load, with its age.
- **Disabled modules:** a disabled module has no entry in `modules`, and
  its key (e.g. `unifi_wifi`) is `null`. Show nothing for it, not an
  error.
- **Units and meanings:** every AP, radio, and client field is documented
  with its unit in
  [`docs/modules/unifi_wifi.md`](modules/unifi_wifi.md) §4. Show units on
  screen (dBm, Mbps, MHz, %).
- **Display precision:** pages round for display only: one decimal for retry
  percentages; whole numbers for other percentages unless fractional; whole
  dBm; negotiated rates in whole Mbps once they round to 10 or more (so
  9.96 shows "10"), and one decimal below; whole uplink Mbps and counts, with
  no thousands separators. Channel, width, durations and times are unchanged.
  Reference labels use the unrounded value. Near a range boundary the page
  shows up to two more decimals so the number and label agree (for example,
  9.96 % stays "9.96 %", normal). `/api/dashboard` is never rounded.
- **Reference ranges (labels, not verdicts):** a page may label values only
  with these rules of thumb. The `unifi_wifi` SKILL.md (Planned) must give
  Muse the same ranges, so people and Muse read the numbers the same way.
  The page doesn't invent its own cut-offs, and it never says what to do
  about a value. That is Muse's job (AGENTS rule 2).

  | Value | Ranges |
  |-------|--------|
  | `signal_dbm` | −60 or higher: strong · −60 to −70: good · −70 to −75: weak · below −75: very weak |
  | `channel_utilization_pct` | under 40: light · 40–70: busy · over 70: congested |
  | `tx_retry_pct_cumulative` | under 10: normal · 10–20: elevated · over 20: high |
  | `satisfaction_pct` | UniFi's own score. Show it as it is, without a label. |
- **Radio terms in plain language:** a short explanation is available for
  dBm, band, channel, channel width, channel utilization, negotiated rate,
  retries, and satisfaction (a tooltip, a footnote, or a help panel).

## 4. Data contract: `GET /api/dashboard`

Schema id `housesitter.dashboard/1`. A breaking change bumps the version and
updates this document, `tests/test_dashboard_contract.py`, and
`scripts/make_dashboard_fixtures.py` in the same PR.

With `housesitter.identifiers: "none"`, every identifier field keeps its
key with a `null` value: client `id`, `ip`, and `ap_id`, AP `id`, and
`summary.clients_by_ap[].ap_id`. The key sets stay exactly as below, but
three rules in §4.4 don't hold: client ids aren't unique, a client's
`ap_id` is `null` even when `ap_name` names its AP, and `clients_by_ap`
can't be matched to clients by `ap_id`. Pages can't match clients or APs
between `previous` and `latest` in this mode (D24).

Conventions:
- Times are ISO 8601 UTC (`2026-11-06T15:00:00Z`).
- Unknown values are `null`.
- Units are in field names, as in the module spec.

### 4.1 Top level

`view`

| Field | Type | Meaning |
|-------|------|---------|
| `schema` | string | `"housesitter.dashboard/1"` |
| `generated_at` | string | When the server built this response. |
| `housesitter_version` | string | |
| `house_label` | string\|null | Owner-chosen name from config. **Untrusted.** |
| `modules` | list | One entry per supported enabled module (v1: `unifi_wifi`, §4.3). |
| `muse_note` | object\|null | Muse's newest readable note (§4.2), or `null`. |
| `unifi_wifi` | object\|null | `null` if the module is disabled or has no readable saved snapshot (§4.4). |

### 4.2 Muse note (D44)

`muse_note`

| Field | Type | Meaning |
|-------|------|---------|
| `text` | string | Plain text, at most 2,000 characters. **Untrusted.** No Markdown rendering in v1. |
| `written_at` | string | When the note was saved, UTC, `YYYY-MM-DDTHH:MM:SSZ`. |
| `about` | object | `{latest_id, previous_id}`, the `unifi_wifi` snapshot ids Muse says the note discusses. Each is a snapshot id or `null`. The snapshot may no longer be saved. The page says “about older data” when a non-null `latest_id` differs from `unifi_wifi.latest.id`. |

`muse_note` is the newest readable note among the 25 newest saved, or
`null`. A note is unreadable when its file is over 64 KiB, does not
parse, has the wrong shape, has text that is empty or over 2,000
characters after sanitising, or has a `written_at` that is not a real
ASCII UTC time. An `about` id that is not a snapshot id is served as
`null`.

#### 4.2.1 Writing the note: `housesitter.note` (D44)

The page labels the note as Muse's analysis and shows when Muse saved it.
Keep judgement and advice in the note. The change view shows measurements
(§4.5).

| Command | Params | Timeout | Does |
|---------|--------|---------|------|
| `housesitter.note` | `text: string` (1–2,000 characters after sanitising), `latest_id?: string`, `previous_id?: string` | 10 s | Saves the note in Housesitter's own data directory (store `housesitter`, kind `note`) and returns `{id, written_at}`. No network. Never contacts UniFi, never triggers collection. |

- **Writes only Housesitter's own data.** Hard rule 1 is about the systems
  Housesitter observes. This command changes nothing upstream, the same as
  a snapshot save. The dashboard server still never writes (D14): it only
  reads the newest readable note.
- **Text is untrusted.** Muse writes it from data that includes
  device-chosen names (hard rule 8). The core turns CRLF, CR, and
  Unicode line and paragraph separators into newlines and tabs into
  spaces, drops every other control or formatting character (Unicode
  `Cc`, `Cf`, `Cs`), strips each line, and strips blank lines at both
  ends. An empty result, or one over 2,000 characters, is `bad_params`:
  the note is refused, never cut. Raw input over 8,000 characters is
  refused before sanitising. The dashboard sanitises a saved note again
  when reading it (§4.2). The page displays plain text and preserves
  line breaks. The e-ink page fits an excerpt to the available space.
- **`latest_id` and `previous_id`** are optional, so a note can be
  general. Each must be an ASCII snapshot id (kind `snapshot`, at most 64
  characters), or the command fails with `bad_params` and a fixed reason
  that never echoes the value. Only the shape is checked: a note may name
  a snapshot that retention has since removed. Notes live in
  `~/.local/share/housesitter/housesitter/`, apart from every module's
  snapshots. The first save may create the data directories and sets them
  to mode 700, like any snapshot save.
- **Retention:** the newest 20 notes are kept; older ones are pruned
  after a save, never the one just written. After a save whose time
  sorts before the others (a clock that went back), 21 can remain until
  the next save (D40).
- **No secrets, no identifiers required.** The note never needs a
  password, key, token, MAC, IP, or hostname, and the `text` parameter's
  description tells Muse never to include them. The core does not scan
  for them: it cannot tell a secret or a device name from prose. Text
  Muse does put in is saved and served as written, after sanitising.

What SKILL.md tells Muse about the note
- Write it after comparing the latest snapshot with the previous one (or
  more), and pass both ids.
- Order: overall health first, then APs by band, then exceptions that did
  not move. No per-client rows. Name exceptions by category, for example
  "two speakers from one vendor are very weak in both snapshots".
- What-ifs stay honest. Negotiated rates are link rates, neither measured
  throughput nor a minimum-speed guarantee. A
  client's gain is capped by its AP's backhaul (`uplink_speed_mbps`, or
  the mesh link for a wireless uplink). Summed upside is a sum of each
  device's theoretical maximum, never a network-wide gain. Housesitter
  covers WiFi radios only: don't estimate internet speed.
- Say how many snapshots the note rests on.
- Leave out passwords, keys, tokens, hostnames, MAC addresses, and IP addresses.

### 4.3 Modules

`modules[]`

| Field | Type | Meaning |
|-------|------|---------|
| `id` | string | e.g. `unifi_wifi` |
| `title` | string | e.g. "UniFi WiFi radio metrics" |
| `version` | string | |
| `status` | string | `ok` (a readable snapshot exists), `never` (no saved snapshots), `error` (saved snapshots exist but none are readable). |
| `last_success_at` | string\|null | Latest readable snapshot's `collected_at`, or `null`. |
| `last_attempt_at` | string\|null | Equals `last_success_at` in v1. |
| `last_error` | object\|null | `{code, message}`. `code` is one of the stable error codes in ARCHITECTURE §4. `message` is plain text. |

`/api/dashboard` reports from saved snapshots only, so it never shows a
failed attempt. The collector records failed runs in run history, which the
transparency page shows (D49, [TRANSPARENCY.md](TRANSPARENCY.md)); this API
is retired in step 2b. If saved snapshots exist but none are readable,
`last_error` is `{code: "upstream_unexpected", message: "Saved snapshots could
not be read."}`, both timestamps are `null`, and `unifi_wifi` is `null`.
Otherwise `last_error` is `null`.

### 4.4 UniFi WiFi

`unifi_wifi`

| Field | Type | Meaning |
|-------|------|---------|
| `snapshots` | object | `{total, recent}`. `recent` lists up to 50 history entries, newest first. |
| `latest` | object | The newest snapshot, in full. |
| `previous` | object\|null | The one before it, in full, so the page can show changes. |

These always hold (tested in `tests/test_dashboard_contract.py`):
- `unifi_wifi` is `null` exactly when there is no readable saved snapshot (status
  `never`, or `error` with no readable data), or when the module is
  disabled. Otherwise `latest` is set.
- `recent` is strictly newest first, and `recent[0]` is `latest`.
- `previous` is set exactly when `total ≥ 2`, and it is `recent[1]`.
- Within a snapshot, client ids are unique.
- Summary counts and groupings derive from `aps` and `clients`, except
  `no_ap_client_count`: it is the full module count before the no-AP cap.
- Every `no_ap_clients[].id` is unique within the list and never appears
  in `clients`.
- `summary.no_ap_client_count >= len(no_ap_clients)`.
- A client's `ap_id` is either an AP in `aps` or `null` (its AP is not in
  `aps`). In the `null` case, `ap_name` is `null` too.

These do **not** always hold. A page must not rely on them:
- AP and radio `client_count` are the controller's own counts, read
  separately from the client list, so they can differ from `clients`. Use
  `summary` or count `clients` when the numbers must agree. Show the
  controller's count as the controller's.
- A radio's stats, including `channel` and `client_count`, can be `null`
  when UniFi doesn't report them, for example for an offline AP. A client's
  `channel` can then be `null` too.

The `edge` fixture breaks both of these on purpose.

`unifi_wifi.snapshots.recent[]`

| Field | Type | Meaning |
|-------|------|---------|
| `id` | string | Store id of the snapshot. |
| `collected_at` | string | |
| `label` | string\|null | Free text given when the snapshot was taken. **Untrusted.** |
| `ap_count` | int | |
| `client_count` | int | |
| `clients_by_band` | list | `[{band, count}]` |

`unifi_wifi.latest` and `unifi_wifi.previous` each have `id`,
`collected_at`, `label`, `source`, `warnings` (list of strings, **untrusted**),
`summary`, `aps`, `clients`, and `no_ap_clients`. `source`, `summary`, `aps[]`,
`aps[].radios[]`, `clients[]`, and `no_ap_clients[]` are **exactly** the
objects defined in
[`docs/modules/unifi_wifi.md`](modules/unifi_wifi.md) §4, with the same
fields, units, and meanings. `summary` includes `no_ap_client_count`.
The dashboard schema stays `housesitter.dashboard/1`: `no_ap_clients` is
an added key. The default identifier policy is `full` (D2).

The view reads only saved `unifi_wifi` snapshots, through the module's own
`get` validation and the same output policy as `invoke`: sanitising text,
applying the identifier setting, and checking declared fields. Its Context
cannot reach the network. Unreadable, damaged, and old-schema files are
skipped, with a stderr line naming the snapshot id. Results are cached in
memory per saved file; nothing is written. `recent` holds the newest 50
readable snapshots; `total` counts readable snapshots after deduplication.
When files share a `collected_at`, only the newest file is shown and counted.
If config or the store becomes unusable, the API returns 503 with
`{"error": "dashboard data unavailable"}`.

### 4.5 Change view (D44)

The dashboard compares `unifi_wifi.previous` and `unifi_wifi.latest` in
the browser. Both snapshots are already in the response. The view shows
differences, counts, and the reference labels in SKILL.md. Muse's analysis
appears in the note (§4.2.1).

When a previous snapshot is available, the page shows:

1. **Overall.** Before → after for WiFi clients, no-AP devices, APs online
   out of all APs, warnings, clients per band, clients with recent retry
   data, and controller version.
2. **APs by band.** Match rows by AP id and band. Follow latest snapshot
   order, then append APs found only in the previous snapshot in its order.
   Within each AP, use the module's fixed band order. Show before → after
   for every changed band field (module spec §4.1.1). Every row also
   shows the AP's uptime in seconds, before → after, as a measurement.
   Uptime grows between any two snapshots, so it never counts as a
   change, and the page draws no conclusion from it, such as a restart.
   If no band field changed, use one line. Mark bands found in only one
   snapshot as new or gone.
3. **What stayed.** Count matched clients by category, AP, vendor, and band:
   signal below −75 dBm (very weak) in both snapshots, on 2.4 GHz in both,
   or cumulative retry above 20% in both. When a client changes bands but
   stays in a category, show the band pair. Use the latest AP name, or its id
   if the name is missing. Group labels omit client names.

Expand an AP-and-band row to see its clients from either snapshot and their
before → after readings. Client rows are collapsed on load. With identifiers
set to `none` (D24), the page says matching is off and shows only Overall.
The module's `get` recomputes band records from radios and clients, including
for snapshots saved before D45.

Readings can jitter. The page shows every change (D44). When rounding
would make two different values look the same, the comparison shows the
original readings.
A signal line can read “−71 → −76 dBm, now very weak.”

## 5. Server behaviour

`housesitter serve` has no flags. It runs in the foreground; Ctrl-C stops
it with exit 0. It is a CLI subcommand only: no Muse command or drop-in is
generated. The installer can install an optional hardened systemd unit with
`--with-dashboard`. It runs as the SDK run-as account, read-only, without
access to the secrets directory. It is not started during installation. See
[install guide](INSTALL.md#9-open-the-dashboard) for installation and enabling it at boot.

All settings in `housesitter.dashboard` are optional and validated by
`housesitter config-check`:

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `bind` | string | `"127.0.0.1"` | IPv4 or IPv6 literal to listen on; `0.0.0.0` and `::` are allowed. |
| `port` | integer | `8080` | Listening port, 1–65535. |
| `allowed_hosts` | list of strings | `[]` | Up to 32 hostnames or IP literals accepted by the Host check. Use bare IPv6 literals in config. |
| `house_label` | string or null | `null` | Owner-chosen label shown on the page, at most 64 characters; treated as untrusted text. |
| `stale_after_hours` | number or null | `24` | Hours without a success before the status page flags it; finite and positive, or `null` to turn the check off ([TRANSPARENCY.md](TRANSPARENCY.md)). |

`bind`, `port`, and `allowed_hosts` are read at startup; restart to change
them. `house_label` and the rest of config, including identifiers and enabled
modules, are re-read on every `/api/dashboard` and `/status` request.

The same server also serves the transparency page at `/status` and
`/status/<module>/<saved id>`, with `/status.css`. Those pages are
server-rendered without JavaScript and send their own stricter policy,
`default-src 'none'; style-src 'self'; base-uri 'none'; form-action 'none';
frame-ancestors 'none'`, on every response including errors. See
[TRANSPARENCY.md](TRANSPARENCY.md).

Startup prints `serving the dashboard on http://<bind>:<port>/ (read-only)`
(with brackets around IPv6). A non-loopback bind also prints a reminder
that anyone who can reach the port sees device names, MACs, and IPs.
Startup errors print one stderr line and exit 2: invalid config, missing
web files, address unavailable, port in use, or permission denied (ports
below 1024 need privileges). For example:

```text
housesitter: serve: cannot bind 127.0.0.1:8080: address already in use; stop the other server or change housesitter.dashboard.port
```

- GET and HEAD only. Any other method returns 405.
- Never contacts an upstream system, never triggers collection, never
  writes. It opens files read-only.
- Binds to `housesitter.dashboard.bind` and `housesitter.dashboard.port` from
  config. The default is `127.0.0.1:8080`, and the owner sets a LAN address
  to reach it from other devices. If Muse's earlier demo page still uses
  port 8080 on the Pi, stop it or choose another port. When binding to a LAN
  address or `0.0.0.0`, list every name or IP you'll type into the browser
  in `allowed_hosts` (next point).
- **Host check:** a request whose `Host` header isn't the bind address,
  `localhost`, `127.0.0.1`, `[::1]`, or a name in
  `housesitter.dashboard.allowed_hosts` gets 421. Without this check, a
  malicious website could use DNS rebinding to read the dashboard, even one
  bound to `127.0.0.1`, through a browser on the Pi or the owner's laptop.
  Ports are ignored in the comparison, and IPv6 matches with or without
  brackets. Missing or duplicate Host headers also get 421.
- Static files are read into memory at startup; restart to pick up changes.
  Only regular, non-dot `.html`, `.css`, `.js`, `.svg`, `.png`, and `.ico`
  files directly in `web/` are served. `/` maps to `index.html`. Everything
  else gets 404, including `DESIGN.md`, symlinks, dotfiles, directories, and
  paths containing `%`, `..`, a backslash, or NUL. No directory listings.
  `web/` stays at the repo root and ships as package data in `housesitter.web`,
  so `serve` works from a pip install.
- No login in v1, because it is read-only. **Anyone who can reach the port
  sees everything on the dashboard, including MACs and IPs.** The install guide
  (`docs/INSTALL.md`) must say so.
- Response headers on every response: `Cache-Control: no-store`,
  `X-Content-Type-Options: nosniff`, and
  `Content-Security-Policy: default-src 'self'; img-src 'self' data:;
  style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self';
  object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors
  'none'; require-trusted-types-for 'script'`.
  Also sends `Referrer-Policy: no-referrer`, including on errors. Error
  bodies are short fixed text.
  `scripts/dev_dashboard.py` sends the same CSP, `Cache-Control`, and
  `X-Content-Type-Options`, and does the same Host, listing, and dotfile checks.
- The owner runs it as the SDK's run-as account, with read-only access to
  the data directory. The server never writes regardless of permissions.
- Request logs go to stderr, with control characters escaped, URL userinfo
  removed, and lines capped at 500 characters.

## 6. Evidence

Front-end PRs carry rendered before/after screenshots (REVIEW.md,
"Evidence"). Each page is captured for each fixture, with `index.html` at
phone and desktop widths and `eink.html` at 800 × 480. The screenshot tooling
exists (`scripts/ui_evidence.py`, tested in `tests/test_ui_evidence.py`)
and runs in CI. The evidence-publish workflow publishes the screenshots
(D16).

## 7. Design bakeoff (complete)

Three options were built against this contract and the fixtures:
- A, "control room": a detailed view.
- B, "house at a glance": an e-ink-first view.
- C, "change-first": leads with what changed since the last snapshot.

Jon chose C's overall design, A's per-radio and per-client detail, and B's
e-ink composition, with the Slate / Blue palette in light and dark modes
(D17). The A/B/C branches were not merged. The front end in `web/` brings
these choices together.

Jon expects to tweak specific aspects over time for actionability and
quality, each through a normal PR with screenshot evidence. See
[DECISIONS D17](DECISIONS.md#d17-dashboard-design-bakeoff-outcome-2026-11-07-jon).
