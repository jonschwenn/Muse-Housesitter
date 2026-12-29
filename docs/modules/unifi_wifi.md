# Module spec: `unifi_wifi` — UniFi WiFi radio metrics

Status: implemented on branch unifi-wifi-module (0.1.0); open questions in §7 await Jon. Verified on UniFi OS, Network 10.6.x (U1, issue #16); classic unverified.
AP room labels (§7, U6) are **Planned**. Jon approved the `versions` spec
(§8) on 2026-12-28.
Schemas: `housesitter.unifi_wifi.snapshot/2`, `housesitter.unifi_wifi.versions/1`,
and `housesitter.unifi_wifi.get/2`

Version `/2` removes seven radio field copies and two constants from
`data.aps[].bands[]` (§4.1.1, ARCHITECTURE §4).
See [D55](../DECISIONS.md#d55-drop-repeated-fields-from-unifi-band-records-2026-12-28-jon).

## 1. Purpose

Give Muse an accurate picture of the home's WiFi radio conditions from a
local UniFi Network controller:

- which access points (APs) there are
- what channels and widths their radios use, and how busy those channels are
- which wireless clients are on which AP and band
- how strong each client's signal is
- what rates the clients negotiated, and how often transmissions are retried
- one record per AP and band with airtime, client counts, and medians for
  signal, rates, and retries (§4.1.1)

The module gathers and labels these numbers. Muse interprets them.

### Questions this lets Muse answer

- "What's connected right now, and how well?"
- "Did moving the speakers to the IoT network help?" Muse compares two
  labelled snapshots.
- "Which devices are still weak or stuck on 2.4 GHz?"
- "Is a channel congested on one AP?"
- "Which AP radio has weak clients, and is its retry data complete enough
  to trust?"

### What a snapshot cannot see

- Wired clients.
- Actual throughput or a guaranteed minimum speed. Reported rates are
  negotiated link rates from one snapshot.
- The device's own capability. A phone on 2.4 GHz may or may not support
  5 GHz.
- Anything between snapshots.
- Non-UniFi APs.
- Signal as the *client* hears the AP. UniFi reports signal as the AP
  hears the client.
- Neighbouring networks by name or count. The module does not read
  UniFi's neighbour scan (`stat/rogueap`, U3). The remaining busy airtime
  after subtracting the radio's own airtime has no source attribution
  (`other_airtime_pct`).
- Per-radio uptime. UniFi reports uptime per AP only.

## 2. Upstream

### 2.1 Account

A **local** UniFi account, created for Housesitter only, with the **View
Only** role, no remote/cloud access, and no SSO. The password lives in
`~/.config/housesitter/secrets/unifi_password` (mode 600).

### 2.2 Controller flavours

`flavor` is `auto`, `unifi_os`, or `classic`.

| Flavour | Default port | Login | Logout | Data prefix |
|---------|-------------|-------|--------|-------------|
| `unifi_os` (UDM, UCG, UX, Cloud Key Gen2+) | 443 | `POST /api/auth/login` | `POST /api/auth/logout` | `/proxy/network/api/s/<site>/` |
| `classic` (self-hosted Network application) | 8443 | `POST /api/login` | `POST /api/logout` (U1) | `/api/s/<site>/` |

- **Detection (`auto`): Planned (needs a core change; pending Jon's decision).**
  The module implements a single `GET /` probe without following redirects:
  200 means `unifi_os`, 3xx means `classic`, and anything else is
  `upstream_unexpected`. This upstream behaviour remains unverified
  (U1, issue #16). The core HTTP client currently refuses the
  bare root path `/`, so `flavor: "auto"` fails with `config_invalid`
  ("set unifi_wifi.flavor to unifi_os or classic") before any request is
  sent. Set `flavor` explicitly. The module never falls back to trying both
  login paths, because that would send the password twice. See D-auto (§7).
- **CSRF:** the core HTTP client, not the module, keeps cookies and CSRF
  (cross-site request forgery) tokens in memory only. It accepts
  `X-CSRF-Token` and `X-Updated-CSRF-Token`, keeps the latest token, and
  sends it on **non-GET** requests (logout).
- **Classic login and logout (U1):** a login response of 400 is treated as
  bad credentials (`upstream_auth`). Classic logout uses `POST /api/logout`;
  `GET /logout` remains on the allow-list but is unused. These upstream
  behaviours remain unverified; no classic controller was available
  for Jon's live check (issue #16).
- **Logout** is always attempted after a successful login, including when a
  later step fails. If the process is killed (SDK timeout), logout cannot
  run, and the session expires on the controller.
- **No retries on auth failure.** Logins are audited by the controller, and
  repeated failures can lock the account.

### 2.3 HTTP allow-list (complete)

Paths are `fullmatch`ed after normalisation. Query strings and `%`-escapes
are refused, and redirects are never followed (ARCHITECTURE §3).

```
GET   /                                  flavour detection probe (currently blocked by core)
POST  /api/auth/login                    POST  /api/login
POST  /api/auth/logout                   POST  /api/logout      GET /logout
GET   {prefix}stat/sysinfo               controller version
GET   {prefix}stat/device                APs and their radios
GET   {prefix}stat/sta                   currently associated clients
GET   {prefix}self                       doctor only: this account's own role on the site
```

These endpoints are **deliberately not fetched**:

- `rest/wlanconf` returns WLAN passphrases (`x_passphrase`).
- `rest/*` in general is the configuration surface.
- Anything under `cmd/` is commands, i.e. writes.
- `stat/alluser` is the historical client list. It is not "now."

`{prefix}` is `/proxy/network/api/s/<site>/` or `/api/s/<site>/`, where
`<site>` must match `[A-Za-z0-9_-]{1,64}`. Config validation checks it, and
the allow-list regex enforces it again.

### 2.4 TLS

Choose one in config `tls`:

- `{"fingerprint_sha256": "..."}`: pin the leaf certificate. This is
  recommended for self-signed consoles reached by IP. The pin is checked
  before any request bytes (including the login body) are sent.
- `{"ca_file": "/path", "server_hostname": "unifi.local"}`: verify against
  that CA. `server_hostname` is needed when the `base_url` host is an IP
  that isn't in the certificate.
- `{"insecure": true}`: no verification. Every envelope then carries a
  warning.

There is no silent default to insecure. With no `tls` config, normal system
verification applies. That fails on self-signed consoles with a clear
`upstream_tls` error that names the three `tls` options above.
`housesitter doctor --check` shows the fingerprint the console presents, in
`data.modules[].tls[]`, even when verification fails (ARCHITECTURE §3.2).
Muse can save the pin with the owner's approval. The owner can supply a
fingerprint from the console for Muse to compare before saving (D57).
The fingerprint is not a secret. **Planned (core):** include it in the
`upstream_tls` error itself.

## 3. Commands

Commands are declared with the short names `snapshot`, `versions`, and
`get` under `housesitter.unifi_wifi.`. Each uses its own envelope schema
(see status) and the data fields in §4. Adding versions reads to `get`
extends schema `/2` without breaking existing snapshot reads.

| Command | Params | Timeout | Does |
|---------|--------|---------|------|
| `housesitter.unifi_wifi.snapshot` | `label?: string` (≤ 200 chars) | 60 s | Logs in, reads sysinfo, devices, and clients, logs out. Saves the full snapshot. Returns it, compacted or paged if over budget. At most 6 requests, and each request's timeout is the smaller of `request_timeout_s` and the time left before the deadline. |
| `housesitter.unifi_wifi.list` | `offset?: integer` (default 0), `limit?: integer` (default 20, max 100) | 10 s (proposed) | **Not built — pending Jon's decision (Q1/Q2, §7)**. Proposed: lists **all** saved snapshots, newest first and paged: `id`, `collected_at`, `label`, `ap_count`, `client_count`, plus `total`. No network. |
| `housesitter.unifi_wifi.versions` | none | 60 s | Reads installed Network, UniFi OS, and device firmware versions, plus signs of Apple devices. Saves as kind `versions` and records the run (§8). |
| `housesitter.unifi_wifi.get` | `id: string` (required), `section?: string` (`aps`, `clients`, or `versions`), `offset?: integer` (min 0, default 0). Proposed `limit?: integer` is pending Jon's decision (Q1/Q2, §7). | 10 s | Returns a saved snapshot or versions result, or one section of it, paged, with the identifier policy re-applied. No network. IDs start with `snapshot_` or `versions_`; the ID must match the store's naming pattern and exist in this module's store, or the result is `not_found`. |

`get` rejects a positive `offset` without `section` as `bad_params`. Paging
is by size budget only; there is no implemented `limit` parameter.
Collection warnings are repeated on whole and section-only `get`, including
the warning that TLS verification was disabled at collection (§4.4).

There is no `compare` command. Comparing snapshots is analysis, so Muse does
it (AGENTS rule 2). SKILL.md explains how.

## 4. Output schema

### 4.0 Conventions

- Rates are in Mbps. UniFi reports kbps, so the module divides by 1000.
- Signal and power values are in dBm (decibels relative to one milliwatt).
  Percentages are 0–100; out-of-range upstream percentages become `null`.
  Upstream percentage fields accept only integral values; the cumulative
  retry percentage is calculated separately and is currently unrounded.
- Snapshot fields apply to `snapshot` and snapshot reads through `get`.
  Versions fields apply to `versions` and versions reads through `get`.
- Unknown values are `null`, except `band` and `vendor`, which use `"unknown"`.
- **Band** is `"2.4GHz"`, `"5GHz"`, `"6GHz"`, or `"unknown"`, from UniFi's
  `radio`: `ng`→2.4, `na`→5, `6e`→6.
- Fields marked **Identifier** are returned as they are by default, and
  left out when `identifiers` is `none` (ARCHITECTURE §7). Fields marked **Untrusted** are sanitised and capped.
- Upstream numbers may arrive as strings (e.g. `ht: "80"`) or as words
  (e.g. `channel: "auto"`). The module parses numbers it can, and anything
  else becomes `null`. For radio settings, the raw word is kept in a
  `*_setting` field.
  Numbers larger than `2**53` in absolute value, and numeric strings longer
  than 32 characters after trimming surrounding whitespace, become `null`.
  A numeric string's limit is checked on its exact decimal value, before
  conversion. A fractional string so close to a whole number that it would
  round to one (e.g. `"100.000000000000001"`) also becomes `null`.
- During collection, AP and wireless client records that could not be read
  or had no valid colon-separated MAC address are left out, with a counted
  warning. MACs are normalised to lowercase.
- Each AP keeps the first 16 radio records produced, in their current
  order. Extra radios are left out with a warning counting the total
  omitted across all APs (§4.4). This bounds each AP record so an AP section
  page can always return at least one AP.
- The SSID summary keeps at most 50 non-null network groups (§4.3), with a
  counted warning for omitted groups and their clients (§4.4). The null
  group is always kept and does not count toward the limit. No clients are
  removed from `data.clients` by this summary limit.
- Controller strings that are not user-chosen are restricted: `model`,
  `firmware`, and `controller_version` match `[A-Za-z0-9._+-]{1,64}`;
  `wifi_standard_raw` matches `[A-Za-z0-9._-]{1,16}`. `channel_setting`
  keeps a parsed integer as text, or a word matching `[A-Za-z0-9]{1,16}`.
  `tx_power_mode` and `uplink_type` use the value lists below. Other values
  become `null`.

`data`

| Field | Type | Unit | Source | Meaning |
|-------|------|------|--------|---------|
| `aps` | list | — | `stat/device` | Access points (§4.1). |
| `clients` | list | — | `stat/sta` | WiFi clients (§4.2). |
| `no_ap_clients` | list | — | `stat/sta` | Up to 10 devices reported with no AP (§4.2). |
| `summary` | object | — | derived from `aps`, `clients`, and the full no-AP count | Counts and groupings (§4.3). |
| `versions` | list | — | see §8.3 | One row per distinct title, model and version. |
| `apple_signs` | list | — | `stat/sta` | Kinds of sign seen (§8.4). Empty when none. |
| `apple_signs[]` | string | — | derived from `stat/sta` | One sign, `manufacturer` or `device_name`. Never null (§8.4). |

### 4.1 APs

Only devices with `type == "uap"` are included. `online` is a non-null
boolean from parsed `state == 1`; missing `state` reads as offline (Q3, §7).
Duplicate AP MACs keep the first record, with a counted warning.

`data.aps[]`

| Field | Type | Unit | Source (`stat/device`) | Meaning |
|-------|------|------|------------------------|---------|
| `id` | string | — | `mac` | AP identity. **Identifier.** |
| `name` | string\|null | — | `name` | AP name as set in UniFi. **Untrusted.** |
| `model` | string\|null | — | `model` | Hardware model code. |
| `firmware` | string\|null | — | `version` | |
| `online` | bool | — | `state == 1` | Whether the controller sees it as connected. |
| `uptime_s` | int\|null | s | `uptime` | |
| `client_count` | int\|null | — | `num_sta` | |
| `satisfaction_pct` | int\|null | % | `satisfaction` | UniFi's own experience score, defined by Ubiquiti. |
| `uplink_type` | string\|null | — | `uplink.type` | `wire` or `wireless` (mesh). |
| `uplink_speed_mbps` | int\|null | Mbps | `uplink.speed` | Wired link speed to the switch. |
| `uptime_ratio_to_peers` | float\|null | — | derived from `aps[].online` and `aps[].uptime_s` | This AP's uptime divided by the median uptime of the other usable APs. Computed exactly and rounded to 2 decimals. A usable AP is online with a present, nonnegative uptime. The ratio is `null` if this AP is unusable, fewer than 2 usable peers exist, or the peer median is 0. An uptime of 0 with a positive peer median gives 0.0. |
| `radios` | list | — | `radio_table` joined to `radio_table_stats` by `name` | At most 16 entries, one per retained radio, below. |
| `bands` | list | — | derived from `radios` and `clients` | At most 4 entries, one per band (§4.1.1). |

`data.aps[].radios[]`

| Field | Type | Unit | Source | Meaning |
|-------|------|------|--------|---------|
| `band` | string | — | `radio` | Frequency band, mapped to `2.4GHz`, `5GHz`, `6GHz`, or `unknown`. |
| `channel` | int\|null | — | stats `channel`, else table `channel` if numeric | Reported channel when available. Otherwise the configured channel can fill this field. |
| `channel_setting` | string\|null | — | table `channel` | Configured value, e.g. `"auto"` or `"36"`. |
| `width_mhz` | int\|null | MHz | table `ht`, parsed | Channel width. |
| `tx_power_dbm` | int\|null | dBm | stats `tx_power` | AP transmit power; may be null. |
| `tx_power_mode` | string\|null | — | table `tx_power_mode` | `auto`, `high`, `medium`, `low`, or `custom`; may be null. |
| `channel_utilization_pct` | int\|null | % | stats `cu_total` | How busy the channel is, counting every network the AP can hear. |
| `self_rx_pct` | int\|null | % | stats `cu_self_rx` | Percent of all airtime this AP spends receiving; part of `channel_utilization_pct`. |
| `self_tx_pct` | int\|null | % | stats `cu_self_tx` | Percent of all airtime this AP spends transmitting; part of `channel_utilization_pct`. |
| `client_count` | int\|null | — | stats `num_sta` | Number of clients UniFi reports for this radio. |
| `satisfaction_pct` | int\|null | % | stats `satisfaction` | May be null. |
| `tx_retry_pct_cumulative` | float\|null | % | stats `tx_retries / (tx_packets + tx_retries)` × 100 | Since the counters reset. May be null, including when both counters are 0. |
| `state` | string\|null | — | stats `state` | Radio status word as UniFi reports it (for example `RUN`); must match `[A-Z_]{1,16}`, else `null`. Unverified upstream: not part of the U1 live check. |
| `channel_reported` | int\|null | — | stats `channel` | The channel the radio itself reported, with no fallback to the configured one. `null` when it reported none, and in snapshots saved before this field existed. When present, `channel` equals it. |

`self_rx_pct` and `self_tx_pct` share `channel_utilization_pct`'s all-airtime
base; their sum did not exceed it in Jon's live check. A radio's channel
in use can differ from its configured setting, for example after the AP
moved off a DFS channel (one it must leave when it detects radar).
The module reports both values and leaves the comparison and
interpretation to Muse. Muse can compare a non-null `channel_reported`
with `channel_setting` when the radio's setting is a plain integer.

An uptime ratio far from 1 is consistent with a restart at a different
time. The ratio alone cannot establish the cause or whether all cumulative
counters reset at that time.

#### 4.1.1 Per-band records

`data.aps[].bands[]` holds one aggregate record per AP per band. It is
derived from that AP's `radios` and from the `clients` whose `ap_id` is
this AP. Each `get` that returns APs recomputes the bands from the
re-validated records. A band appears when the AP has a radio on it or a
client reports it. Bands are in the fixed order
`2.4GHz`, `5GHz`, `6GHz`, `unknown`.

To see a band's channel, width, power, or channel use, Muse reads the
entries in the same AP's `radios[]` with the same `band`.

Client counts and medians summarize `clients[]`. Medians discard the
individual readings.
They hold no per-client identifiers, names, or addresses. A median of an
even number of values is the mean of the middle two. Medians are rounded
to 1 decimal.

`data.aps[].bands[]`

| Field | Type | Unit | Source | Meaning |
|-------|------|------|--------|---------|
| `band` | string | — | `radios[].band`, `clients[].band` | Frequency band for this record. |
| `radio_count` | int | — | derived | Radios on this band on this AP. |
| `other_airtime_pct` | int\|null | % | `radios[].channel_utilization_pct − radios[].self_rx_pct − radios[].self_tx_pct` | Busy airtime left after subtracting the radio's own receive and transmit airtime. The residual gives no source attribution. Calculated only when `radio_count == 1`. Otherwise `null`. Also `null` if any part is `null` or the result is negative. |
| `client_count` | int | — | `clients[]` | Clients on this AP and band. |
| `client_count_reported` | int\|null | — | sum of `radios[].client_count` | The controller's own count; `null` when there is no radio or any radio's count is `null`. Can differ from `client_count`. |
| `signal_clients_with_data` | int | — | `clients[].signal_dbm` | Number of clients on this AP and band with a valid signal reading. |
| `signal_median_dbm` | float\|null | dBm | `clients[].signal_dbm` | Median signal as the AP hears its clients; `null` with no readings. |
| `tx_rate_clients_with_data` | int | — | `clients[].tx_rate_mbps` | Number of clients on this AP and band with a valid AP-to-client rate. |
| `tx_rate_median_mbps` | float\|null | Mbps | `clients[].tx_rate_mbps` | Median negotiated rate, AP → client. |
| `rx_rate_clients_with_data` | int | — | `clients[].rx_rate_mbps` | Number of clients on this AP and band with a valid client-to-AP rate. |
| `rx_rate_median_mbps` | float\|null | Mbps | `clients[].rx_rate_mbps` | Median negotiated rate, client → AP. |
| `retry_clients_with_data` | int | — | `clients[].tx_retry_pct_recent` | Number of clients on this AP and band with a valid recent transmit retry percentage (§4.2). |
| `tx_retry_pct_recent_median` | float\|null | % | `clients[].tx_retry_pct_recent` | Median over clients with data; `null` with none. |

UniFi often omits `tx_retry_pct_recent` (§4.2). The count
`retry_clients_with_data` shows how many clients contributed to
`tx_retry_pct_recent_median`. Compare it with `client_count` to see how
much of the band the median covers. `tx_retry_pct_cumulative` is present
for most clients and stays per client and per radio.

### 4.2 Clients

Records with `is_wired` exactly true are excluded; a missing flag is treated
as wireless (unverified upstream assumption: U1, issue #16).

`data.clients[]` contains WiFi clients only. A readable dictionary with
`is_wired` not exactly true, a valid MAC, and `ap_mac` missing, null, or a
string that is empty or only whitespace goes into `data.no_ap_clients[]`
instead. Collection checks unreadable records first, then silently excludes
wired records, then rejects invalid MACs with the unreadable-client warning.
Within each list, the first record for a MAC is kept; the existing counted
duplicate-client warning counts the rest. If a MAC occurs in both lists,
the WiFi record wins: the no-AP record is dropped and counted in that same
warning, regardless of upstream order.

A present, non-blank `ap_mac` that matches no AP in `aps`, including a
non-blank value that is not a valid MAC, keeps the client in `clients[]`
with `ap_id` and `ap_name` null. The controller says it is associated with
an AP and reports radio data. The AP may be absent because its record was
unreadable, a duplicate, or not `type == "uap"` (possibly a console with
built-in WiFi). Dropping the client would hide a real WiFi client. No
warning is emitted for this case.

UniFi can report a device as wireless with no AP when it reaches the
network through another device rather than directly through a UniFi AP.
Examples include a speaker on its soundbar's own wireless link (such as a
bonded subwoofer or surround speaker), a device behind a wireless bridge,
extender, or repeater in client mode, or a computer connected by both cable
and WiFi. Housesitter does not tell which applies and has no radio readings
for these devices. Jon's UniFi OS live check saw such devices reported as
wireless (`is_wired` not true).

A client's `ap_id` is an AP in `aps` or `null`; when it is `null`,
`ap_name` is `null` too.

`data.clients[]`

| Field | Type | Unit | Source (`stat/sta`) | Meaning |
|-------|------|------|---------------------|---------|
| `id` | string | — | `mac` | **Identifier.** |
| `ip` | string\|null | — | `ip` | **Identifier.** |
| `name` | string\|null | — | `name`, else `hostname` | **Untrusted.** |
| `vendor` | string | — | `oui`, else `"unknown"` | Manufacturer looked up from the MAC prefix. Helps identify the device type. Never null or blank. **Untrusted.** |
| `private_mac` | bool | — | locally administered bit of `mac` | The device uses a randomised address, so it may appear with a different id later. |
| `ssid` | string\|null | — | `essid` | **Untrusted.** |
| `ap_id` | string\|null | — | `ap_mac` | **Identifier.** Joins to `aps[].id`. |
| `ap_name` | string\|null | — | resolved from `aps` | **Untrusted.** |
| `band` | string | — | `radio` | |
| `channel` | int\|null | — | `channel` | |
| `wifi_standard` | string\|null | — | `radio_proto`, mapped | One of `a`, `b`, `g`, `n`, `ac`, `ax`, `be`. UniFi's `na` and `ng` both mean 802.11n, so they map to `n`. Unrecognised values map to `null`. |
| `wifi_standard_raw` | string\|null | — | `radio_proto` | The unmapped value, kept for checking. |
| `signal_dbm` | int\|null | dBm | `signal` | How strongly the AP hears the client. Closer to 0 is stronger. |
| `noise_dbm` | int\|null | dBm | `noise` | If reported. |
| `tx_rate_mbps` | float\|null | Mbps | `tx_rate` / 1000 | Negotiated rate, AP → client. |
| `rx_rate_mbps` | float\|null | Mbps | `rx_rate` / 1000 | Negotiated rate, client → AP. |
| `satisfaction_pct` | int\|null | % | `satisfaction` | UniFi's score. |
| `tx_retry_pct_cumulative` | float\|null | % | `tx_retries / (tx_packets + tx_retries)` × 100 | Since this association. `null` if both are 0. |
| `tx_retry_pct_recent` | float\|null | % | `wifi_tx_retries_percentage` | UniFi's own retry figure; consistent with a recent window, whose length is undocumented. Absent for many clients (`null`); usually lower than the cumulative figure when both were present in Jon's live check. |
| `connected_s` | int\|null | s | `uptime` | Time since this association. |
| `idle_s` | int\|null | s | `idletime` | Time since last traffic. |
| `guest` | bool\|null | — | `is_guest` | |

In both client lists, `vendor` uses the upstream `oui` string,
or `"unknown"` when it is missing, null, not a string, or blank: empty,
only whitespace, or nothing left after the core removes control and
formatting characters. A literal upstream `"unknown"` reads the same.

`data.no_ap_clients[]`

| Field | Type | Unit | Source (`stat/sta`) | Meaning |
|-------|------|------|---------------------|---------|
| `id` | string | — | `mac` | **Identifier.** |
| `ip` | string\|null | — | `ip` | **Identifier.** |
| `name` | string\|null | — | `name`, else `hostname` | **Untrusted.** |
| `vendor` | string | — | `oui`, else `"unknown"` | Manufacturer; same rule as `clients[].vendor`. Never null or blank. **Untrusted.** |
| `private_mac` | bool | — | locally administered bit of `mac` | May appear with a different id later. |
| `ssid` | string\|null | — | `essid` | **Untrusted.** |
| `is_wired` | bool\|null | — | `is_wired` | Controller's flag as reported: false means wireless, null means missing. Never true, because wired records are excluded. |

No radio or rate fields are included: these records have none. Sort by
`name` (nulls last), then `id`, and list only the first 10. Records beyond
10 are dropped: they are not returned or saved, so `get` cannot recover them
later. The summary counts all no-AP records after de-duplication, including
the dropped ones.
Extra records produce the cap warning in §4.4; there is no separate warning
for having no AP.

The upstream field names, encodings, and units were checked on one UniFi
OS console running Network 10.6.x (U1, issue #16). Units and ranges were
plausible, and the `na`/`ng` → `n` mapping worked. Classic is not yet
checked. Missing fields stay `null`, except the `"unknown"` values in §4.0.

### 4.3 Summary

These are counts only, with no judgement. Groupings are lists, never maps
keyed by untrusted names (ARCHITECTURE §7). On the fixture house,
the sum of `aps[].client_count` equals `summary.client_count`.
On a real controller these counts come separately and can differ.

`data.summary`

| Field | Type | Unit | Source | Meaning |
|-------|------|------|--------|---------|
| `ap_count` | int | — | derived | APs in `aps`. |
| `ap_online_count` | int | — | derived | APs with `online` true. |
| `client_count` | int | — | derived | WiFi clients in `clients`. |
| `no_ap_client_count` | int | — | `stat/sta`, after de-duplication | Full no-AP count, including records beyond the 10 listed; never null. |
| `clients_by_band` | list | — | derived | `[{band, count}]` for every band value, including zeros. |
| `clients_by_ap` | list | — | derived | `[{ap_id, ap_name, count}]`. `ap_id` is an **identifier** and `ap_name` is **untrusted**. |
| `clients_by_ssid` | list | — | derived | `[{ssid, count}]`. At most 50 non-null groups, plus a null group if present. `ssid` is **untrusted**; distinct groups can display the same name (below). |

`data.summary.clients_by_band[]`

| Field | Type | Unit | Source | Meaning |
|-------|------|------|--------|---------|
| `band` | string | — | `clients[].band` | Every band in fixed order: `2.4GHz`, `5GHz`, `6GHz`, `unknown`. |
| `count` | int | — | derived | Clients on this band, including zero counts. |

`data.summary.clients_by_ap[]`

| Field | Type | Unit | Source | Meaning |
|-------|------|------|--------|---------|
| `ap_id` | string | — | `clients[].ap_id` | AP identity. **Identifier.** Groups sorted by `ap_id`; clients with null `ap_id` are excluded. |
| `ap_name` | string\|null | — | `clients[].ap_name` | AP name. **Untrusted.** |
| `count` | int | — | derived | Clients on this AP; only APs with clients have entries. |

`data.summary.clients_by_ssid[]`

| Field | Type | Unit | Source | Meaning |
|-------|------|------|--------|---------|
| `ssid` | string\|null | — | `clients[].ssid` | Network name from the raw `essid` grouping, then sanitised. **Untrusted.** Sorted by SSID, with a null group last if any clients have a null SSID. |
| `count` | int | — | derived | Clients in this raw SSID group; at least 1. |

An SSID is a WiFi network name. Collection groups by the raw SSID before
sanitising it. Distinct groups whose names become equal after
sanitising (stripped control or formatting characters, trimmed whitespace,
or truncation to the length limit) can therefore display the same name;
they stay separate. The client and summary SSID fields share the same 64-character
limit so their displayed names compare equally.

If there are more than 50 non-null groups, keep the 50 with the most
clients, breaking ties by ascending SSID string. Emit those groups in the
usual SSID order, with the null group last. The null group is always kept
and does not count toward 50. A warning counts the omitted groups and their
clients; the clients list still includes every client.

### 4.4 Order, compact form, paging

A whole versions read returns `versions` and `apple_signs`. Only the
`versions` list is paged. A section-only read returns that list from
`offset`. Use `aps` or `clients` with a snapshot ID and `versions` with
a versions ID. A mismatch gives `bad_params`. For either saved kind, call
`more.command` with `more.params` exactly when `truncated` is true.

#### Saved snapshots

`get` re-validates saved snapshot records with the same value rules used at collection,
with the record-retention exception below.
An AP or client record that cannot be read or has no valid MAC `id`, two
APs with the same MAC `id`, an AP with more than 16 saved radios, or a source with an invalid `kind`, `flavor`,
or `site` (§4.5 and §5), fails the whole command with
`upstream_unexpected`, "That saved snapshot is damaged."
Records are never moved or dropped, so paging offsets do not shift. A
snapshot saved before this change may still contain a no-AP client inside
`clients` with `ap_id` null; `get` returns it as saved. `get` applies the same
vendor rule as collection (§4.2), so older null or blank vendors return
`"unknown"`. Other invalid values in nullable fields become `null`; an invalid band becomes `"unknown"`.
Whole and section-only `aps` `get` recompute `uptime_ratio_to_peers` and
`bands` from the re-validated APs and the whole saved client list before
paging. `get` ignores the saved schema, so snapshots saved under `/1`
still open and return the `/2` shape.
With `channel_reported` present but `null`, `channel` uses a
numeric `channel_setting` when available and is `null` otherwise, as at
collection. For older snapshots that lack `channel_reported`, `get`
returns `null` for that field and keeps the validated saved `channel`.
`get` checks saved `state` against the collection pattern. Editing the
saved source fields can change the recomputed result.
Whole-snapshot `get` preserves and validates the saved `clients_by_ssid`
groups; it recomputes the other counts from the re-validated records, except
for the saved `no_ap_client_count`, which is preserved as described below.
The saved SSID summary must be a list of objects with exactly `ssid`
(string or null) and `count` (integer, not boolean, at least 1). It may have
at most 50 non-null entries and at most one null entry, which must be last.
The null entry's count must equal the number of re-validated clients with
a null SSID exactly. For each other displayed name, the sum of its entries'
counts must not exceed the number of re-validated clients with that name:
it can be lower, because a raw group that displays the same name may be the
one the 50-group limit left out. The shortfall, summed over all names
(including names not listed at all), must be zero without a recognised
saved SSID-summary warning. With one, the summary must list exactly 50
named groups, the warning's group count must not exceed its client count,
and the shortfall must equal its client count. Any failure gives the same
damaged-snapshot error. This preserves groups that display identically instead of merging
them on read.

Whole-snapshot `get` returns `no_ap_clients`, re-validated with the same
value rules. A missing key reads as an empty list, and a missing saved
`summary.no_ap_client_count` reads as 0, for snapshots saved before this
change. An unreadable record, a record without a valid MAC `id`, a record
with `is_wired` true (collection never lists one), a MAC listed twice or
also listed in `clients`, more than
10 records, or a count that is not an integer (booleans are not integers
here) gives the damaged-snapshot error. The saved count must equal the
list length unless a recognised saved no-AP cap warning is present. With
that warning, the list must contain exactly 10 records and the count must
equal 10 plus the warning's count; otherwise the snapshot is damaged.
The count is preserved, never recomputed from the capped list.
Section-only `get` (`aps` or `clients`) does not include `no_ap_clients`;
there is no `no_ap_clients` section.

#### Saved warnings

Whole and section-only `get` validate saved top-level `warnings`.
A missing field means an empty list. A value other than a list of strings
gives the damaged-save error for that kind. For `get` to repeat a warning,
it must exactly match a known template, including singular or plural
wording. The shared templates cover unreadable AP or client records,
duplicate AP or client MACs, the radio, SSID, and no-AP limits below,
"UniFi device records skipped: N" from versions collection,
"TLS verification disabled by config (unifi_wifi.tls.insecure)",
and "N more warnings omitted". Counts are decimal integers from 1 to
`10**9`, without leading zeros; the no-AP cap warning uses the singular for 1
and the plural for counts of 2 or more, just like duplicate-MAC warnings.
Recognised warnings are regenerated from
shared templates and parsed counts, never copied from saved text.
Unrecognised strings are silently dropped. Saved warnings come first,
followed by warnings from re-validation, with duplicates removed.

Limit warnings use these exact texts (`N` and `M` are counts):

- "1 more client record with no AP was not listed"
- "N more client records with no AP were not listed"
- "1 radio record beyond the 16-per-AP limit was left out"
- "N radio records beyond the 16-per-AP limit were left out"
- "1 more SSID group with 1 client was not listed in the summary"
- "1 more SSID group with M clients was not listed in the summary"
- "N more SSID groups with M clients were not listed in the summary"

The radio warning counts omitted radios across all APs and is emitted only
when at least one was omitted. The SSID warning counts omitted groups and
their clients; singular `client` is used when the client count is 1.

#### Snapshot order and paging

- `aps` are ordered by `name`, then `id`. `clients` are ordered by
  `ap_name`, then `name`, then `id`. The order is deterministic and doesn't
  rank anything. Null names sort last at each name comparison.
- Compact form leaves `no_ap_clients` unchanged. With `identifiers: none`,
  its `id` and `ip` are omitted, as for clients.
- Compact form drops these client fields: `noise_dbm`, `idle_s`, `vendor`,
  `wifi_standard_raw`, `guest`, `ip`, `tx_retry_pct_recent`.
- If the result is still over budget, `clients` is truncated and `more`
  points at `get` with `section: "clients"` and the next `offset`.
- Whole-snapshot output keeps `summary`, `aps`, and `no_ap_clients` in full.
  Section-only `get` returns just that list, from `offset`; the runner pages it if needed.
- Because `summary`, `aps`, and `no_ap_clients` are not paged, a snapshot
  whose unpaged part cannot fit the output limit fails before saving, with the core's
  `upstream_unexpected` error "the result is too large even with paging:
  the part that cannot be paged is <N> bytes; the output limit is 90112
  bytes" (ARCHITECTURE §5). Nothing is saved. With `/2` and an empty no-AP
  list, the largest snapshots saved in three invented houses had about
  37 APs with short names, 3 radios on 3 bands, and 5 clients each,
  13 APs with 64-character emoji names, 16 radios on one band, and no
  clients, and 10 APs with emoji names, 16 radios on 4 bands, and 4 clients
  each. The same houses held 28, 13, and 9 APs respectively under `/1`.
  These counts depend on the shape of the records.
  A full list of 10 no-AP devices adds about 3.3 KB with
  64-character plain names, and up to about 24 KB when every name, vendor,
  and SSID is 64 emoji, so the AP limits are lower in those houses.
  Every AP record is bounded (§4.0), so an `aps` section
  page always holds at least one AP, and the core's "one item in <section>
  is larger than the output limit" error is not expected for a snapshot
  this module saved.

### 4.5 Source

`source`

| Field | Type | Unit | Source | Meaning |
|-------|------|------|--------|---------|
| `kind` | string | — | constant | `"unifi"` |
| `flavor` | string | — | detection or config | `unifi_os` or `classic` |
| `controller_version` | string\|null | — | `stat/sysinfo` `version` | |
| `site` | string | — | config | |

`host` is **not** included.

### 4.6 Version rows

`data.versions[]`

| Field | Type | Unit | Source | Meaning |
|-------|------|------|--------|---------|
| `title` | string | — | constant | `UniFi Network`, `UniFi OS` or `UniFi device`. |
| `model` | string\|null | — | see below | Hardware model code. Null for `UniFi Network`. |
| `version` | string\|null | — | see below | Installed version. Null when missing or in an unexpected format. |
| `count` | int | — | derived | Items with this title, model and version, at least 1. |

## 5. Config

```json
"unifi_wifi": {
  "enabled": true,
  "base_url": "https://192.0.2.1",
  "site": "default",
  "flavor": "unifi_os",
  "auth": { "username": "housesitter-readonly", "password_secret": "unifi_password" },
  "tls": { "fingerprint_sha256": "AB:CD:..." },
  "request_timeout_s": 15
}
```

`base_url` is required: `https://host` or `https://host:port`, HTTPS only,
with no path (an optional trailing `/` is accepted). There is no inferred
flavour-specific port; include the controller's port in the URL if needed.
An explicit port must be 1–65535, with no leading zeros.
This replaces the earlier `host` + `port` keys; pending Jon's decision
(C1): the conformance harness binds clients from `base_url`, and one URL
also settles which port `auto` would probe.

`site` defaults to `default` and matches `[A-Za-z0-9_-]{1,64}`. `flavor`
defaults to `auto` (`unifi_os` or `classic` must currently be set explicitly;
§2.2). `auth` requires a username and a `password_secret` naming the secret
file, never the password itself. `tls` uses the core options in §2.4.
`request_timeout_s` is a number from 1 to 60 seconds, default 15.

`doctor` calls `check()`: connect and log in, read this site's `stat/sysinfo`,
read this site's `self` record, then attempt logout in `finally`. It returns
`login ok`, `site ok`, one account-role line, and `logout ok` after a
successful sysinfo read; the last message means logout was attempted, not
confirmed. Logout failures are logged with fixed text and never replace the
result. It never reads devices or clients or saves a snapshot. Core config,
secret, and TLS checks apply to the connection.

The account-role line reads only `site_role` and `is_super` from the one
`self` record. Name, email, ids, `role`, and every other field are ignored,
and no upstream text is repeated. `role` is ignored because consoles may
call any local account "admin" (INSTALL §2).

| Upstream | Line |
|----------|------|
| `is_super: true`, or `site_role` one of `admin`, `owner`, `super_admin`, `superadmin`, whatever the other field holds | `problem: the account is not View Only. In the UniFi console, open Admins & Users, select the Housesitter account, and set its Network role to View Only.` |
| `site_role` exactly `"readonly"`, and `is_super` `false`, JSON `null`, or absent | `account role: View Only (verified from the API)` |
| Anything else: a non-200 status, 401/403, a redirect, non-JSON, a non-`ok` envelope, not exactly one record, a body that is not strict JSON anywhere (`NaN`, `Infinity`, a number that overflows, a member name given twice in one object), a body nested too deep to parse, framing the core client refuses (ARCHITECTURE §3, the `core/http.py` row: for example a comma-joined or over-long `Content-Length`, or a `Transfer-Encoding` other than exactly `chunked`), a missing or unrecognised `site_role`, or `readonly` with a non-boolean, non-null `is_super` | `account role: not verified from the API. In the UniFi console, open Admins & Users, select the Housesitter account, and confirm its Network role reads View Only.` |

Rows are checked top to bottom: a sign of write access wins. The
`problem:` line makes doctor count a problem (MODULES §2). A failed role
read never fails the check. A sysinfo failure still fails it before the role
is read.

### 5.1 Account access during setup and collection

Housesitter permits collection with an admin account. During setup,
Muse explains the risk and lets the owner choose whether to continue
with that account. Neither `snapshot` nor `versions` reads `self`.

## 6. Tests

| Fixture (`tests/fixtures/unifi_wifi/`) | Purpose |
|----------------------------------------|---------|
| `unifi_os_*.json`, `classic_*.json` | Login responses, sysinfo, device, and sta for each flavour. The same invented house: 3 APs, 14 WiFi clients across all three bands, including a private-MAC phone and a 2.4 GHz-only device. Plus 2 wired records (excluded from snapshots), including an Apple TV for `versions`, and 1 no-AP client: a bridged speaker with no `ap_mac` and `is_wired: false`, listed in `no_ap_clients`; two WiFi clients, one with empty-string `oui` and one with no `oui` (both `"unknown"`); one radio with no satisfaction, retry counters, tx power, or tx power mode (nulls); one radio whose channel in use differs from its setting. Per-AP `num_sta` values match each AP's clients, so AP counts add up to the client count. |
| `edge_*.json` | Missing `radio_table_stats`, a null `signal`, an unknown `radio`, a `tx_packets` of 0 (no divide-by-zero), an AP that is offline. `edge_sta.json` adds no-AP records with empty-string and whitespace-only `ap_mac`, one with `is_wired` missing, and one sharing a MAC with a WiFi client (dropped as duplicate); null, non-string, and zero-width-only `oui` values (all `"unknown"`). Existing unmatched-AP clients are kept with `ap_id` null. |
| `hostile_*.json` | Names that are 5 KB long, names with control, bidi, or zero-width characters, an injection-style name, two clients with the same name, `x_authkey` and `x_passphrase` in device records, an `X-CSRF-Token` value, and a controller error message that tries to inject text. The planted secrets must be absent from output, saved files, and logs, and the error text must be absent from stderr. |
| `many_no_ap_sta.json` | 25 no-AP records, exercising the 10-record cap and its warning. |
| `self_view_only.json`, `self_admin.json` | The site `self` record for a View Only account and for an admin, with invented name, email, and id that must never appear in doctor output. |
| `house7_*.json` | A second invented UniFi OS house (Network 10.6.109) shaped like a real 7-AP home: 7 APs with 2 radios each (14 radios, every radio state `RUN`), 45 WiFi clients plus 1 no-AP device, recent retry data for 18 of the 45, one radio whose channel in use differs from its numeric setting, and one AP whose uptime is about double the others'. Snapshot has 0 warnings. Checks every `bands[]` record. |
| `large_sta.json` | 600 clients, to exercise compact form and paging. |

The tests check:

- Field-by-field normalisation for both flavours.
- Odd upstream values, one field at a time: each upstream field the module
  reads (AP, radio table, radio stats, WiFi client, no-AP device, sysinfo)
  is made missing, null, `""`, a list, an object, `true`, `2**60`, or a
  20-digit numeric string on one record of the `unifi_os` house. The
  snapshot still succeeds with the declared types, and every other record
  is unchanged. The affected output, and everything derived from it (other
  records' AP join, the summary, list order, and warnings), is pinned value
  by value. Where §4 does not say what an odd value gives, the test pins
  the current behaviour. Each case's saved snapshot reads back unchanged
  through a whole-snapshot `get`.
- No-AP ordering, de-duplication, cap warning, full summary count, identifier
  policy, and unchanged compact form.
- `get` accepts a snapshot saved without `no_ap_clients`, preserves older
  no-AP records in `clients`, applies vendor fallback, and validates the
  saved no-AP list, count, and cap warning together (§4.4).
- `auto` fails before any request because the core refuses `/`; explicit
  flavours skip the probe. **Planned:** end-to-end `auto` detection tests
  (200, 3xx, other) after a core change and Jon's decision (D-auto).
- Core HTTP tests check that no redirect is followed and that the TLS pin
  is checked before the login body is sent.
- The size budget is measured with the SDK formula on non-ASCII-heavy names.
- Core HTTP tests check CSRF handling; module tests check logout after
  sysinfo HTTP errors, non-JSON device responses, sta API errors, and a
  sysinfo request timeout after login.
- Module tests cover bad credentials, non-JSON responses, and request
  timeouts; core HTTP tests cover connection refusal and TLS mismatch.
- The allow-list: calls to `rest/wlanconf`, `stat/device-basic`, `stat/sta?x=1`, and `%2e%2e` paths all raise `NotAllowed`, and site validation rejects `../`.
- `get` rejects ids outside the store's naming pattern, and ids that do not exist.
- The doctor role line for each verdict in §5, including odd and hostile
  `site_role` and `is_super` values, every failure shape, and both
  flavours' `self` paths. Upstream text never appears in the line, and
  logout still runs.
- `doctor --check` over real loopback TLS with a right pin, a wrong pin,
  system verification, and `tls.insecure`. Each case shows the presented
  fingerprint and sends no request bytes when verification fails; the
  insecure case also carries the insecure-TLS warning.
- A hostile `self` record through the whole doctor path: none of its text
  reaches the envelope or the logs. The check writes a core run-history
  entry and saves no snapshot.
- Evidence: `doctor --check` against the fake controller for a View Only
  account and for an admin (`admin_role`).
- Per-band records on `house7`: two records pinned field by field and
  every record checked against a test-side reference from §4.1.1.
  Hand-worked literals pin medians, reported and configured channels,
  and uptime ratios. Tests check that band records omit per-client
  identifiers.
- Whole and section `get` recompute derived values, read older
  snapshots, and drop an extra saved key. An unreadable saved reported
  channel becomes `null` and `channel` falls back to a numeric setting
  when available.
- Other shapes include two radios on a band, a client band without a
  radio, airtime parts above the total, odd radio states, and huge or
  non-finite client values. Uptime tests cover too few usable peers,
  offline APs, negative uptimes, a zero median, and an exact half-integer
  median. They also check how the number of comparisons grows as APs
  are added.
- All of the conformance suite.

## 7. Open items for this module

- **U1. Settled 2026-11-10 by Jon for UniFi OS, Network 10.6.x** (issue #16).
  - Login and logout worked (§2.2); paged output worked (§4.4).
  - Field names, encodings, units, and ranges were checked; `na`/`ng` → `n` worked (§4.2).
  - Self RX/TX percentages use all airtime, as `cu_total` does (§4.1).
  - Recent retry figures were often absent and usually below cumulative figures when present; window length is undocumented (§4.2).
  - Radio satisfaction, cumulative retries, tx power, and power mode may be null (§4.1).
  - Channel in use may differ from its setting; both are reported without interpretation (§4.1).
- **U1-classic (still open).** Classic login/logout, including login-400
  handling, and the `auto` probe behaviour remain unverified (§2.2); no
  classic controller was available. Automatic detection stays **Planned**.
  The missing-`is_wired` assumption also remains unverified (§4.2); on the
  UniFi OS console, bridged devices were reported as wireless.
- **U5 (open).** The `self` record's `site_role` and `is_super` fields
  (§5) come from the classic and Network APIs' known shape. They are not yet
  verified on a real console. Until they are, a real console may answer
  "not verified", and the owner confirms the role in the console instead.
  Verify with a View Only account and an admin account on UniFi OS.
- **U2.** Should `snapshot` also read `stat/health`, for WAN and other
  subsystem status? It's useful context, but it isn't radio metrics.
  Proposed: no, it belongs in a later `unifi_health` module.
- **U3.** Neighbouring (rogue) AP scan via `stat/rogueap`. It's useful for
  channel planning, but it means reading other people's network names.
  Proposed: not in v1.
- **U4.** API-key auth (`X-API-KEY`) instead of a password, on Network
  versions that support it. It avoids password logins and lockout risk.
  Unknown: whether keys are accepted on the `stat/*` endpoints, or only on
  the newer Integration API, which has different paths and schema. The
  `auth` config object is shaped so that `{"api_key_secret": "..."}` can be
  added without breaking existing config.
- **Q1.** `get.limit` conflicts with the runner's budget-only paging:
  each follow-up page must return every remaining item after `offset`; a
  100-item cap would end the chain early with items left. Proposal: drop
  `limit`; paging is by size budget only. Pending Jon's decision.
- **Q2.** `list`'s output list key is unnamed. Proposal:
  `data.snapshots[]` (`id`, `collected_at`, `label`, `ap_count`, `client_count`)
  plus `data.total`. Pending Jon's decision; `list` is not built.
- **Q3.** `aps[].online` is a non-null bool from `state == 1`, so a missing
  `state` reads as offline. Proposal: allow null when `state` is missing.
  Pending Jon's decision.
- **Q4.** `tx_retry_pct_cumulative` precision is unspecified and currently
  unrounded. Proposal: round to 1 decimal. Pending Jon's decision.
- **C1.** Config uses `base_url` instead of `host` + `port` (§5).
  Pending Jon's decision.
- **D-auto.** Automatic flavour detection needs a core change (§2.2).
  **Planned**, pending Jon's decision.
- **D45 (resolved).** Jon kept the uptime ratio and dropped the uptime
  threshold, channel comparison, and retry coverage flags.
  See [D45](../DECISIONS.md#d45-ap-band-output-keeps-measurements-and-drops-derived-flags-2026-11-28-2026-12-04-jon).
- **U6 (Planned).** AP room and owner label. UniFi reports no room, so the
  owner would set one per AP in config (for example
  `ap_locations: [{ap_id, label, room}]`). The SDK's `Setting` has no
  list type, so this needs a core change and Jon's decision first. Until
  then, the AP's UniFi `name` is its only label.
- **S1 (resolved).** The same smaller `bands[]` records are used for every
  house. See [D55](../DECISIONS.md#d55-drop-repeated-fields-from-unifi-band-records-2026-12-28-jon).
- **D1. Decided 2026-11-08 by Jon:** keep at most 16 radios per AP,
  warn with the total omitted, and reject saved APs over that limit (§4.0,
  §4.4).
- **D2. Decided 2026-11-08 by Jon:** keep raw SSID groups separate even
  when their displayed names match; whole `get` validates and preserves
  the saved groups (§4.3, §4.4).
- **D3. Decided 2026-11-08 by Jon:** whole and section-only `get` repeat
  recognised collection warnings from shared templates, including disabled
  TLS verification, with saved warnings first and duplicates removed (§4.4).
- **D4. Decided 2026-11-08 by Jon:** keep at most 50 non-null SSID groups,
  choosing by client count with SSID ties, always keep the null group, and
  warn with omitted group and client counts; keep every client (§4.3, §4.4).
- **D5. Decided 2026-11-10 by Jon:** WiFi clients only in `clients`;
  no-AP devices listed separately (at most 10, with the full count in the
  summary); vendor is never null (`"unknown"`). See DECISIONS D29 (§4.2, §4.4).
- **D6. Decided 2026-11-10 by Jon:** clients whose AP is not in `aps`
  stay in `clients` with `ap_id` and `ap_name` null, without a warning.
  See DECISIONS D29 (§4.2).

## 8. `versions` command

The [security watch design](../proposals/security-watch.md) explains why
Housesitter collects installed versions.

### 8.1 Purpose

`housesitter.unifi_wifi.versions` answers "Which versions of the UniFi
Network application, UniFi OS and device firmware are installed?" It also
reports signs of Apple devices. The command only reports installed
versions. The plan to replace the separate morning version script also
needs the `home_assistant.versions` command.

### 8.2 Behaviour

The command uses the same account, allow-list, and login rules as
`snapshot`. It reads `stat/sysinfo`, `stat/device`, and `stat/sta`, then
attempts logout even if a read fails. A failed read fails the command
before it saves.

### 8.3 Output

The versions fields are defined in §4. Collection uses only the first
`stat/sysinfo` record. If it is absent or unreadable, the corresponding
model and version fields are null.

| Row | `version` | `model` | When |
|-----|-----------|---------|------|
| `UniFi Network` | `stat/sysinfo` `version` | null | Always one row |
| `UniFi OS` | `stat/sysinfo` `console_display_version` | `stat/sysinfo` `ubnt_device_type` | One row for flavour `unifi_os`, none for `classic` |
| `UniFi device` | `stat/device` `version` | `stat/device` `model` | One row per model and version |

- `UniFi device` covers every type in `stat/device`, including access
  points, switches and gateways. `snapshot` covers access points only.
- A console can appear twice, as `UniFi OS` and as a `UniFi device`.
- `model` and `version` follow the pattern in §4.0 for controller strings.
  Anything that doesn't fit becomes null, and the row stays.
- Skip device records that are unreadable, have no valid MAC or repeat an
  earlier MAC. If any were skipped, add the warning
  `UniFi device records skipped: N`.
- Put `UniFi Network` first, then `UniFi OS`, then devices by model,
  then version, by code point. A null sorts last in each.
- `source` is the same as for `snapshot` (§4.5).
- No field is an identifier. The command never copies MAC, IP, name, SSID
  or serial number fields. `model` and `version` are copied if they fit the
  pattern, as in `snapshot`. The pattern can't tell what a value means.

### 8.4 Apple signs

`data.apple_signs[]` lists each sign at most once, in the order below.

| Word | When |
|------|------|
| `manufacturer` | `oui` contains `apple`, by the same cleaning, case and boundary rules as the device words. `Apple, Inc.` matches. `Pineapple` doesn't. |
| `device_name` | `name` or `hostname` contains an Apple device word. |

Check every `stat/sta` record that is an object, including wired devices and
those with no AP. An Apple TV or Mac can be wired. Skip records whose
`is_guest` is exactly `true`. Any other value doesn't skip it. Check both
name fields because a renamed phone can still report its original hostname.

The Apple device words are `iphone`, `ipad`, `ipod`, `imac`, `macbook`,
`macbookpro`, `macbookair`, `homepod`, `appletv`, `apple tv` and `apple
watch`. In the last two, the space can also be `-` or `_`. Ignore ASCII case.
Match only when the character on each side is not an ASCII letter, or is
the end of the text. `Demo-iPhone15` matches. `ipaddress` doesn't.
Check only strings in `name`, `hostname`, and `oui`. Remove Unicode
control (`Cc`) and formatting (`Cf`) characters before matching and
before any cap.
The `home_assistant` spec uses the same words. Modules can't share code,
so each keeps its own copy and uses the same test examples.

An empty list means this reading found no sign. A phone may be away or
asleep. A phone with a private address and a changed name shows neither
sign. This command reports one moment. The planned `security_watch`
module remembers signs for 30 days.

### 8.5 Saved reads

`get` checks the full save for both whole and section reads (§4.4).
It validates the source as in §4.5 and requires one `UniFi Network` row
that matches `source.controller_version`, one `UniFi OS` row for
`unifi_os` and none for `classic`, count 1 for both, distinct device rows
with counts of at least 1, and known Apple sign words without repeats.
Any damage, including an invalid saved model or version, fails with
`upstream_unexpected` and "That saved result is damaged." `get` makes no
repairs. It ignores extra saved keys, keeps the saved row order, and
repeats recognised saved warnings (§4.4).

Retention and the status page treat all of a module's collections alike. A
`versions` save can push out an old snapshot, and frequent snapshots can
push out the last `versions` save. A successful `versions` run counts as the
module's last success, so it clears an earlier failed snapshot from the
current problems. The failed run stays in the run list.

This describes retention today. Before `security_watch` ships, core must keep
the last `versions` save
([core changes](../proposals/security-watch.md#core-changes-this-needs)).

### 8.6 Tests

- **Fixtures:** invented sysinfo with `console_display_version` and
  `ubnt_device_type`, device records with a switch and a gateway, and a
  wired Apple TV in the client list. Existing snapshot expectations
  still apply.
- **Odd values:** every new field missing, null, blank, wrong-type and
  over-long, for both flavours. Only the first sysinfo record contributes.
- **Grouping:** same model with two versions, null model, null version,
  duplicate MACs, and a house large enough to page.
- **Apple signs:** each word, each separator, near misses such as
  `ipaddress` and a maker called `Pineapple`, a guest, a wired device, and a
  renamed phone whose hostname still matches. Include control and
  formatting characters inside matching words.
- **Privacy:** plant names, MACs, IPs, a serial number and secret fields in
  the fields the command doesn't copy, in all three replies. Check that none
  reach output, saves, errors or logs.
- **Paths:** a logout attempt after each failed read, saved reads with no
  network, and every follow-up page. Cover refusal to repair damage
  (including an invalid model or version), ignoring extra saved keys, and
  preserving saved row order. Check the allow-list, run history, the
  saved-result page, mixed runs on the status page, shared retention, and
  conformance.
- **Evidence:** one UniFi OS scenario, with a `get` of its save. The fake
  controller has no classic mode, so module tests cover classic.

### 8.7 Firmware scope and live checks

- **V-1 (decided 2026-12-28).** Jon chose to report firmware for all
  UniFi devices. The same request returns switches and gateways, which
  also receive security fixes.
- **V-2 (closed 2026-12-29).** Jon ran the command on a live UniFi OS
  console. `console_display_version` agreed with the console's own firmware
  row, and `ubnt_device_type` gave the same model as that row. Classic
  controllers have not been checked live.
