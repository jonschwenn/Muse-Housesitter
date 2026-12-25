# Module spec: `home_assistant` — Home Assistant states and history

Status: implemented in version 0.1.0. The module collects current states
and recorded history, and reads both kinds of saved results. Live checks
against a Home Assistant instance are still open (§7).

## 1. Purpose

Read and save Home Assistant (HA) states on demand. Muse interprets the
readings and bounded history.

### Questions this lets Muse answer

- What is `sensor.demo_room_temperature` reporting, and in what unit?
- Which of the configured entities report `unavailable` or `unknown`?
- When did a named entity's recorded state change during the last day?

### What it cannot see

The module covers states and recorded history for entities in configured
domains that the account can read. Area and device records, Spook repairs,
images, calendars and logs are out of scope. Muse handles comparisons.

## 2. Upstream

### 2.1 Account

Use a dedicated non-admin HA account in the Read only group where available.
UI assignment is unverified (HA-2). Create and revoke the long-lived token
in the user's profile. It acts as that user without separate scopes.
[HA authentication](https://developers.home-assistant.io/docs/auth_api/)
· [HA permissions](https://developers.home-assistant.io/docs/auth_permissions/)

`token_secret` names a mode-600 file in `secrets/` beside the active
config. The module reads it through `ctx.secret` for Context log redaction.
After the secret reader removes one optional trailing line ending, the
token must be nonempty and contain only printable ASCII characters
U+0021 through U+007E. The module sends it as a bearer token in the
Authorization header only to the configured origin. HTTPS is the default.
With plain HTTP, anyone who can capture traffic between the Pi and Home
Assistant can read the token and use the account's permissions, which can
include controlling devices. Housesitter itself only sends reads.
Keep it out of arguments, config values, output, logs, saves and errors.
The core refuses redirects.

### 2.2 API

Run REST reads through `ctx.http` on demand.
[HA REST API](https://developers.home-assistant.io/docs/api/rest/)

### 2.3 HTTP allow-list (complete)

| Method | Full path match | Query | Used by |
|--------|-----------------|-------|---------|
| GET | `/api/config` | refused | Doctor and snapshot source |
| GET | `/api/states` | refused | Snapshot |
| GET | `/api/history/period/[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z` | allowed | History |

Construct queries from validated params: a nonempty comma-separated
`filter_entity_id`, `end_time`, and flags `minimal_response` and
`no_attributes`. Leave `significant_changes_only` and `skip_initial_state`
unset. The core matches the method and full path. Only history sets
`allow_query=True`. The handler enforces the query contents.

```text
/api/history/period/2026-12-01T00:00:00Z?filter_entity_id=sensor.demo_room_temperature&end_time=2026-12-01T01:00:00Z&minimal_response&no_attributes
```

The core refuses any `%` in the path or query. HA's example uses an offset
in the path and an encoded `end_time`. Unencoded `Z` is unverified (HA-1).

The core rejects the empty trailing segment in `GET /api/`. V1 needs
neither single-entity reads nor component, event, service or core-state
listings. Admin POSTs, write routes, WebSocket and MCP are outside the
allow-list. Error logs can contain secrets, and camera images, calendars
and logbook can expose personal data. See the [design](../proposals/home-assistant.md).

### 2.4 HTTPS and plain HTTP

Use verified HTTPS by default (HA-6). Use system trust, a
trusted `tls.ca_file` with `tls.server_hostname` when needed, or a leaf
certificate pin in `tls.fingerprint_sha256`. Over HTTPS the client sends
the token only after TLS verification. To use a plain HTTP address, set
`allow_http` to `true` and leave `tls` empty. The module refuses
`tls.insecure: true` for both schemes.

## 3. Commands

Every command name starts with `housesitter.home_assistant.`. Envelope schemas use
`housesitter.home_assistant.<command>/1`. Params with `?` are optional.

| Command | Timeout | Parameters and behaviour |
|---------|---------|--------------------------|
| `snapshot` | 60 s | `label?: string`, at most 200 characters. Reads `GET /api/config`, then `GET /api/states`. Saves as kind `snapshot`. |
| `history` | 60 s | `entity_ids: array`, `hours: integer`, `end_time?: string`, `label?: string` (at most 200 characters). One history request. Saves as kind `history`. |
| `get` | 10 s | `id: string` (saved result ID), `section?: string` (`entities` or `samples`), `offset?: integer` (default 0, min 0). Reads a complete saved result or one list from its offset. |

Run history records attempts to run the two collecting commands,
`snapshot` and `history`. See [D49](../DECISIONS.md#d49-transparency-page-and-run-history-2026-12-21-jon).

The runner validates declared parameter types, bounds, the label length
and the section choices before calling the handler. The history handler
checks the array elements.

History takes 1–20 distinct entity IDs, all in configured domains, and
`hours` from 1 through 168. Each ID is at most 128 characters and matches
`[a-z][a-z0-9_]*\.[a-z0-9_]+`. Invalid IDs, duplicates, empty lists and
out-of-range windows give `bad_params` without a request. `end_time` is a
valid UTC calendar timestamp in exact form `YYYY-MM-DDTHH:MM:SSZ`. It
defaults to `ctx.now()` rounded down to the second. Subtract `hours` to
form the start. A window whose start cannot be represented gives
`bad_params`.

Before opening a connection for `snapshot`, `history` or `doctor --check`,
the module checks the following in order.

1. Refuse `tls.insecure: true` with `config_invalid`.
2. Refuse an HTTP URL when `allow_http` is `false` with `config_invalid`
   and “Plain HTTP is off. Use an HTTPS address, or set allow_http to true to accept the risk.”
3. Refuse an HTTP URL with `tls.ca_file`, `tls.server_hostname` or
   `tls.fingerprint_sha256` set with `config_invalid` and “TLS settings need an HTTPS address.”
4. Refuse an invalid `domains` setting with `config_invalid`.
5. Refuse an unreadable, empty or incorrectly formatted token with
   `secret_unreadable`.
6. For collection, refuse a label containing the token with `bad_params`.
7. For history, refuse invalid entity IDs or an ID containing the token
   with `bad_params`, then refuse an invalid time window with `bad_params`.

From invocation start the runner gives collection 57 s and saved reads
7 s. The HTTP client caps each socket wait at the smaller of
`request_timeout_s` and the time left. A watchdog enforces the remaining
handler deadline across the request.
Successful reads require HTTP 200 and a JSON object for config or a JSON
array for states or history. HTTP 401 and 403 give `upstream_auth`.
The client refuses redirects. A different status, including another 2xx,
gives `upstream_unexpected`. So does unreadable JSON, a wrong root type
or a body over 8 MiB.
A failed read saves nothing. Output paging starts after the full response
has been read.

`get` uses the local store without contacting HA or reading the token.
It first refuses a positive offset without a section with `bad_params`.
It uses the ID prefix to select the kind (`snapshot_` or `history_`).
Other prefixes, invalid IDs and missing, unreadable or damaged saves give
`not_found` with “That saved result was not found.” Once the save passes
validation (§4.4), a section that does not fit its kind gives `bad_params`.
Use `entities` for a snapshot or `samples` for a history. An offset past
the list's end returns an empty list. Domain settings apply at collection.

## 4. Output schema

### 4.0 Conventions

**I** marks identifiers, **U** untrusted text and **—** neither. A type
with `?` allows null. Counts are nonnegative. Empty arrays are valid.

The `Field` declarations mark identifiers and untrusted text for
collection and saved reads. With `housesitter.identifiers: "none"`, the
runner omits `data.entities[].entity_id` and `data.samples[].entity_id`
from output, including `get` pages. The module cleans upstream text by collapsing
whitespace, removing control, format and surrogate characters, and
trimming the ends. The runner applies the length caps from the declared
`max_len` values in the tables below. Entity IDs must pass format and
length validation before shaping. Text stays in field values, away from
keys, instructions, descriptions, warnings and paging params.

The module builds fresh objects from the declared fields at collection and
on saved reads. The runner saves the full normalised data and source,
including entity IDs, regardless of the output identifier setting. The
module discards other attributes and all `context`, including `context.user_id`.

For upstream text fields, the module checks for the token as an exact,
case-sensitive substring in the original value and again after cleaning.
Both checks precede the length cap so the cap cannot leave part of a
detected token in the result. A match in a nullable text field makes it
null. A match in an entity ID drops the corresponding row or history
series. IDs that pass validation already have a clean form. Timestamps
are parsed and rebuilt as described below. The module checks label and
entity ID arguments for the same exact match before collection. Errors
and collection warnings use fixed text.

Every successful snapshot or history collected over HTTP puts this ahead of
the module's other warnings:
`plain HTTP: the Home Assistant token and data cross the network unencrypted`.
A core warning, such as a failed run-history write, can come before it.
HTTPS collection omits this warning.

Each command includes the listed fields in `data`.

`data`

| Field | Type | `snapshot` | `history` | `get` | Meaning / format |
|-------|------|------------|-----------|-------|------------------|
| `entities` | array | always | absent | for a snapshot | Entity records (§4.1). |
| `samples` | array | absent | always | for a history | Recorded states (§4.2). |
| `summary` | object | always | always | without `section` | Count for the full result (§4.3). |
| `start_time` | string | absent | always | history, without `section` | Window start, UTC seconds. |
| `end_time` | string | absent | always | history, without `section` | Window end, UTC seconds. |

`get` declares every field above. None carries an identifier or untrusted
text itself. The records inside them do.

**Timestamps.** Accept an ASCII string of `YYYY-MM-DDTHH:MM:SS`, then an
optional fraction of 1 to 9 digits, then `Z` or an offset `+HH:MM` or
`-HH:MM`. It must be a real date, time and offset. Convert it to UTC and
write a new string: `YYYY-MM-DDTHH:MM:SSZ`, or with exactly six fraction
digits when the input had a fraction. Cut extra digits, never round. Anything
else, including a value outside years 1 to 9999 after conversion, is
unusable. Upstream timestamp text is never passed through.

### 4.1 Current states

`snapshot` includes `entities` and `summary`. HA returns the entities the
user may read. Select configured domains locally before saving or returning
data. Skip rows with invalid IDs or unreadable objects. For a repeated ID
keep the first valid row in the order HA sent them. Valid IDs outside
the configured domains are skipped without a warning. Each count above
zero adds its warning, in this order.

- `invalid state rows skipped: N`
- `repeated state rows skipped: N`

`data.entities[]`

| Field | Type | HA source | Meaning / format | Flags |
|-------|------|-----------|------------------|-------|
| `entity_id` | string | `entity_id` | Valid ID, at most 128 chars. | I, U |
| `name` | string? | `attributes.friendly_name` | Display name, 64 chars. | U |
| `state` | string? | `state` | Reported state text, 128 chars. | U |
| `unit` | string? | `attributes.unit_of_measurement` | Unit, 32 chars. | U |
| `device_class` | string? | `attributes.device_class` | Device class, 64 chars. | U |
| `state_class` | string? | `attributes.state_class` | State class, 64 chars. | U |
| `last_changed` | string? | `last_changed` | Time HA last changed state. | — |
| `last_updated` | string? | `last_updated` | Time HA last updated the record. | — |

Wrong-type, missing or blank optional text and unusable timestamps become
null. The module keeps HA's state text in its stated unit without conversion.
A null `unit` means the unit is unspecified. The domain is the part of
`entity_id` before the dot. Muse interprets numeric state text. This
follows D45's preference for keeping measurements and omitting redundant
derived fields.

### 4.2 History

`history` includes `samples`, `summary`, `start_time` and `end_time`. The
window times are UTC in exact form `YYYY-MM-DDTHH:MM:SSZ`. The first row
in each series names the entity. Later rows can omit the ID in a minimal
response. Non-array series, series without a valid ID in the first row
and repeated series for a requested ID count as invalid series. Empty
series and series with valid, unrequested IDs are skipped silently.
In a retained series, a non-object row, a row with a different or invalid
ID, or one with no usable time counts as an invalid row. The module
ignores attributes and keeps any usable initial boundary record HA
returns. The minimal-response shape and boundary behaviour still need a
test-instance check (HA-7). Each count above zero adds its warning, in
this order.

- `invalid history rows skipped: N`
- `invalid history series skipped: N`

`data.samples[]`

| Field | Type | HA source | Meaning / format | Flags |
|-------|------|-----------|------------------|-------|
| `entity_id` | string | `entity_id` from series | Requested ID, max 128. | I, U |
| `at` | string | `last_changed` or `last_updated` | Timestamp in UTC (§4.0). | — |
| `state` | string? | `state` | Reported state text, max 128 chars. | U |

Prefer a usable `last_changed` and fall back to a usable `last_updated`.
The fallback can reflect an update time. The history response alone
cannot establish how often a sensor reported the same value.
The timestamp and state text rules are in §4.0 and §4.1. Each sample
has the cleaned state text, time and ID. The command leaves the state
in HA's text form and includes no unit with the sample.

### 4.3 Summary

`data.summary`

| Field | Type | Source | Meaning / unit | Flags |
|-------|------|--------|----------------|-------|
| `entities_total` | integer | snapshot rows | Retained entities. Snapshot only. | — |
| `samples_total` | integer | history rows | Retained recorded states. History only. | — |

The total covers the whole result, so Muse knows its size when only a first
page was returned. Muse counts domains and `unavailable` or `unknown`
states from the records.

### 4.4 Order and paging

Sort current states by entity ID. Sort history by timestamp, then entity
ID, preserving upstream order for exact ties. Compare IDs by code point and
timestamps as instants.

Large `entities` and `samples` lists page within the core's 88 KiB SDK
output measure. Whole results include the summary and, for history, the
window. Section reads include only the requested list in `data`, with
the original collection time and label in the envelope. Snapshot reads
include the saved source fields. History reads have an empty source.
Follow `more.command` and `more.params` for the next page. The params
include the saved ID, section and offset. `get` never saves again.

`get` validates the full save before returning any rows. It requires
objects for `data`, `summary` and `source`, and validates that rows have
the declared types, text is already clean and within its length cap, and
timestamps are in their normalised form. Snapshot IDs must be valid and
unique. History IDs must be valid and the saved window must start before
it ends. The saved `collected_at` must be a valid UTC timestamp at second
precision. A label may be absent, null or a string of at most 200 characters.
Damage to any of these fields fails the entire read with `not_found`.
The module rebuilds the result from known fields. Missing nullable row
or source fields become null. The module recomputes totals and repeats
only the recognised warnings for that kind with duplicates removed,
including the plain HTTP warning when it was saved with the result.

The runner saves the sanitised full result once with mode 600. The store
caps loads and listing metadata reads at 32 MiB. Before the runner
applies the field caps, the handler encodes `[data, source]` as compact
UTF-8 JSON with `ensure_ascii=False`. If that exceeds 31 MiB, the command
fails with `upstream_unexpected` and saves nothing.

### 4.5 Source

The envelope's `source` contains two fields for snapshots and their `get`
reads. History leaves it empty. The module omits the HA host and other
config fields, including location name, latitude, longitude and elevation.

`source`

| Field | Type | HA config source | Meaning / format | Flags |
|-------|------|------------------|------------------|-------|
| `ha_version` | string? | `version` | HA version, max 64 chars. | U |
| `time_zone` | string? | `time_zone` | HA time-zone name, max 64 chars. | U |

Snapshot entities carry their own units when supplied. The module omits
HA's default units.

## 5. Config

Within `modules.home_assistant`, require string settings `base_url` and
`token_secret` (e.g. `ha_token`). Supply an `https://` or `http://` origin
with only an optional slash after the authority and no userinfo. For
example, use `https://192.0.2.1:8123`. The boolean `allow_http` defaults to
`false`. Use the shared `tls` object under the policy in §2.4. The
`request_timeout_s` number defaults to 15 seconds and accepts 1–60.

The string setting `domains` defaults to `sensor,binary_sensor`. Accept up
to 32 comma-separated names matching `[a-z][a-z0-9_]{0,63}` after trimming
spaces and tabs from each name.
Reject empty, repeated or invalid names before making a request.

Core `enabled` and `retention` apply. Retention counts both kinds together
and inherits the global default (500 files unless changed). Set 0 to keep
all files. A save that lands out of order can briefly leave one extra file.
Saved states retain identifiers and can reveal routines.

With `doctor --check`, read `GET /api/config` under doctor's shared deadline.
The core maps 401 and 403 to `upstream_auth`. A successful check returns
these lines in order.

- `Home Assistant answered and accepted the token`
- `confirm in Home Assistant that this account is not an administrator; doctor cannot check it`

Over HTTP only, doctor adds the plain HTTP warning from §4.0 as the last
check line. The warning does not count as a problem.

## 6. Tests

Start with invented fixtures. Include normal and empty results, 401 and
403 responses, wrong root types, invalid JSON, timeouts,
missing attributes and odd timestamps. Pin every normalised field,
including ordering, counts, sources, units, nulls and initial history
records. Test unexpected history IDs, a minimal series, window limits,
and absence of a request after invalid params.

Check transport refusals before token reads or requests. Check the warning
and its order in HTTP snapshots, histories, saved reads and doctor, and
its absence over HTTPS.

Include long, injection-style strings, controls, bidi, zero-width and
surrogate characters, huge numbers and non-finite values. Plant secrets
in excluded attributes, URLs, config fields and error bodies, and echo
the credential in a selected field. Check output, errors, saved files
and logs. Include a large fixture that pages within 88 KiB and a response
over 8 MiB that fails without a partial save. Check `get` across
both kinds, retention, zero network on saved reads, identifier omission
on every page, and the exact allow-list. Use the conformance suite and
fixture-only CLI evidence.

## 7. Open items for this module

- **HA-1.** Verify unencoded `Z` timestamps in the history path and query
  against a real Home Assistant instance.
- **HA-2.** Verify whether the UI lets the owner assign Read only.
- **HA-3 (dropped).** HEAD error-log probe needs test evidence to revisit.
- **HA-4.** Measure a large states response against the 8 MiB cap.
- **HA-5.** **Planned**: WebSocket transport for area and device names
  needs Jon's hard-rule amendment and a separate decision entry.
- **HA-6.** Jon approved verified HTTPS by default and opt-in plain HTTP
  on 2026-12-25. See [D54](../DECISIONS.md#d54-opt-in-plain-http-for-home-assistant-2026-12-25-jon).
- **HA-7.** Confirm the implemented history mapping on a test instance,
  including the minimal-response shape and initial boundary record.
- **HA-8.** V1 has no command to list saved results, like `unifi_wifi`
  today. Decide one shape for both modules later (UniFi Q1 and Q2).
