# Module spec: `home_assistant` — Home Assistant states and history

Draft for Jon's review. **Planned**. No code exists. Code waits for Jon's
spec approval and Ember to pass stage 1, with Spark at max as the fallback.
[Minimum-core plan](../proposals/minimum-core.md#tracks)

## 1. Purpose

Read and save Home Assistant (HA) states on demand. Muse interprets the
readings and bounded history.

### Questions this lets Muse answer

- What is `sensor.demo_room_temperature` reporting, and in what unit?
- Which of the configured entities report `unavailable` or `unknown`?
- When did a named entity's recorded state change during the last day?

### What it cannot see

V1 covers states and recorded history. Area and device names, Spook repairs,
images, calendars and logs are out of scope. Muse handles comparisons.

## 2. Upstream

### 2.1 Account

Use a dedicated non-admin HA account in the Read only group where available.
UI assignment is unverified (HA-2). Create and revoke the long-lived token
in the user's profile. It acts as that user without separate scopes.
[HA authentication](https://developers.home-assistant.io/docs/auth_api/)
· [HA permissions](https://developers.home-assistant.io/docs/auth_permissions/)

`token_secret` names a mode-600 file in `secrets/` beside the active
config. Read it through `ctx.secret` for Context log redaction. Send it
only in the Authorization header as a bearer token to the configured
origin, over HTTPS under the proposed policy. Keep it out of arguments,
config values, output, logs, saves and errors. The core refuses redirects.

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

### 2.4 TLS

Proposed pending Jon's decision (HA-6). Require verified HTTPS using
system trust, a trusted `tls.ca_file` with `tls.server_hostname` when
needed, or a leaf pin in `tls.fingerprint_sha256`. The module would
reject HTTP and `tls.insecure: true`. Failed verification sends no token.
HA defaults to HTTP, so the owner would have to set up TLS. The alternative
is an explicit plain-HTTP setting that warns on every result and sends
the token readable on the LAN.

## 3. Commands

Command prefix: `housesitter.home_assistant.`. Envelope schemas use
`housesitter.home_assistant.<command>/1`. Params with `?` are optional.

| Command | Timeout | Parameters and behaviour |
|---------|---------|--------------------------|
| `snapshot` | 60 s | `label?: string`, at most 200 characters. Reads config and states with at most two requests. Saves as kind `snapshot`. |
| `history` | 60 s | `entity_ids: array`, `hours: integer`, `end_time?: string`, `label?: string` (at most 200 characters). One history request. Saves as kind `history`. |
| `get` | 10 s | `id: string` (saved result ID), `section?: string` (`entities` or `samples`), `offset?: integer` (default 0, min 0). Reads a complete saved result or one list from its offset. |

**Planned.** If [D49](../proposals/minimum-core.md#proposed-entry-b-d49-replace-the-dashboard-and-retire-notes)
is approved, `snapshot` and `history` are collecting commands and will
be recorded in run history.

The SDK supports string, integer, number, boolean and object settings
and params. Only params also support arrays. Declare the label length
and the section enum in the params. The runner checks the
array type, and the handler checks its elements.

History takes 1–20 distinct entity IDs, all in configured domains, and
`hours` from 1 through 168. Each ID is at most 128 characters and matches
`[a-z][a-z0-9_]*\.[a-z0-9_]+`. Invalid IDs, duplicates, empty lists and
out-of-range windows give `bad_params` without a request. `end_time` is a
valid UTC calendar timestamp in exact form `YYYY-MM-DDTHH:MM:SSZ`. It
defaults to `ctx.now()` rounded down to the second. Subtract `hours` to
form the start. Reject a window whose start cannot be represented.

From invocation start the runner gives collection 57 s and saved reads
7 s. The HTTP client caps each socket wait at the smaller of
`request_timeout_s` and the time left. A watchdog enforces the remaining
handler deadline across the request.
Successful reads require HTTP 200 and a JSON body of the expected root
shape. Oversized bodies (over 8 MiB), unreadable JSON or a wrong root shape
give `upstream_unexpected`. Fail the command and save no partial result.
Output paging applies only after the full response has been read.

`get` gives `not_found` for an invalid, missing or unreadable save.
`section` must fit the saved kind: `entities` for a snapshot, `samples` for
a history. The wrong one, or a positive offset without a section, gives
`bad_params`. Past the list's end the page is empty. Domain settings apply
at collection.

## 4. Output schema

### 4.0 Conventions

**I** marks identifiers, **U** untrusted text and **—** neither. A type
with `?` allows null. Counts are nonnegative. Empty arrays are valid.

Mark identifiers and untrusted text in `Field` declarations for collection
and saved reads. With `housesitter.identifiers: "none"`, declaring `data.entities[].entity_id`
and `data.samples[].entity_id` as identifiers omits those keys from output,
including `get` pages. The runner strips control, formatting and surrogate
characters, collapses whitespace and caps declared untrusted strings.
Validate IDs before shaping. Keep text in field values, away from keys,
instructions, descriptions, warnings and paging params.

Build fresh objects from the declared fields at collection and on saved
reads. The runner saves full normalised data and source before applying
output projection. Discard all other attributes and all `context`, including
`context.user_id`.

Look for the token as an exact, case-sensitive substring of each upstream
string, first as received and again after shaping. Where it is found, set a
nullable field to null and drop the row if the field is `entity_id`, the
only required upstream text. Reject a label or entity ID argument that
contains it as `bad_params`. Use fixed text for errors and counted warnings.

Fields of `data` by command. A key not listed for a command is absent, not
null or empty.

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
keep the first valid row in the order HA sent them. Warn with the counts of invalid and duplicate
rows. Excluded domains are expected and need no warning.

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

Wrong-type or missing text and unusable timestamps become null. Keep the
state as HA's text, in its stated unit, with no conversion. If `unit` is
null the unit is unspecified. There is no separate domain or numeric
field: the domain is the part of `entity_id` before the dot, and Muse can
interpret numeric state text. This follows D45's preference for keeping
measurements and omitting redundant derived fields.

### 4.2 History

`history` includes `samples`, `summary`, `start_time` and `end_time`. The
window times are UTC in exact form `YYYY-MM-DDTHH:MM:SSZ`. The proposed
mapping reads rows by series. The first row names the entity, and a later
row in that series may omit the ID when HA sends a minimal response.
Skip a series whose first ID is missing, invalid or unrequested. Skip a
row that carries a different ID, is not an object or has no usable time.
Report malformed rows and series with fixed, counted warnings. Ignore
attributes and discard any entities the caller did not request. Keep any
initial boundary record HA returns. The minimal-response shape and
boundary behaviour still need a test-instance check (HA-7).

`data.samples[]`

| Field | Type | HA source | Meaning / format | Flags |
|-------|------|-----------|------------------|-------|
| `entity_id` | string | `entity_id` from series | Requested ID, max 128. | I, U |
| `at` | string | `last_changed` or `last_updated` | Timestamp in UTC (§4.0). | — |
| `state` | string? | `state` | Reported state text, max 128 chars. | U |

Prefer a usable `last_changed` and fall back to a usable `last_updated`.
The fallback can reflect an update time. The history response alone
cannot establish how often a sensor reported the same value.
Use the timestamp and state text rules in §4.1. History returns raw state
text with its time and ID. V1 fetches no extra metadata to infer a sample's
unit, convert its state or join it to a current reading.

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

Page `entities` or `samples` within the core's 88 KiB SDK output measure.
Keep the summary and window on the whole result. Section-only `get`
returns the list with the original source and collection metadata.
Revalidate saved fields and repeat only recognised, fixed collection
warnings. Replay `more.command` and `more.params` with the saved ID,
section and offset. For section reads, pass that offset as the paging
start. `get` never saves again.

The runner saves the sanitised full result once with mode 600. The store
caps loads and listing metadata reads at 32 MiB. Writes have no matching
cap. An 8 MiB response, shaped to the fields above, stays well under that,
but the handler checks: `json.dumps` of data and source with
`ensure_ascii=False` and compact separators must be at most 31 MiB in UTF-8,
or the command fails with `upstream_unexpected` and saves nothing.

### 4.5 Source

Fill the envelope's `source` for snapshots and their `get` reads. History
leaves it empty. Omit the HA host and other config fields,
including location name, latitude, longitude and elevation.

`source`

| Field | Type | HA config source | Meaning / format | Flags |
|-------|------|------------------|------------------|-------|
| `ha_version` | string? | `version` | HA version, max 64 chars. | U |
| `time_zone` | string? | `time_zone` | HA time-zone name, max 64 chars. | U |

Each entity carries its own unit, so HA's default units are left out.

## 5. Config

Within `modules.home_assistant`, require string settings `base_url` and
`token_secret` (e.g. `ha_token`). Supply an origin such as
`https://192.0.2.1:8123`, with only an optional slash after the authority
and no userinfo. Use the shared `tls` object under the proposed policy
in §2.4. The proposed `request_timeout_s` number defaults to 15 seconds
and accepts 1–60.

The string setting `domains` defaults to `sensor,binary_sensor`. Accept up
to 32 comma-separated names matching `[a-z][a-z0-9_]{0,63}` after trimming.
Reject empty, repeated or invalid names before making a request.

Core `enabled` and `retention` apply. Retention counts both kinds together
and inherits the global default (500 files unless changed). Set 0 to keep
all files. A save that lands out of order can briefly leave one extra file.
Saved states retain identifiers and can reveal routines.

With `doctor --check`, read `GET /api/config` under doctor's shared deadline.
The core maps 401 and 403 to `upstream_auth`. On success return exactly:

- `Home Assistant answered and accepted the token`
- `confirm in Home Assistant that this account is not an administrator; doctor cannot check it`

## 6. Tests

Start with invented fixtures. Include normal and empty results, 401 and
403 responses, wrong root types, invalid JSON, timeouts,
missing attributes and odd timestamps. Pin every normalised field,
including ordering, counts, sources, units, nulls and initial history
records. Test unexpected history IDs, a minimal series, window limits,
and absence of a request after invalid params.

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

- **HA-1.** Verify unencoded `Z` timestamps in history path and query.
- **HA-2.** Verify whether the UI lets the owner assign Read only.
- **HA-3 (dropped).** HEAD error-log probe needs test evidence to revisit.
- **HA-4.** Measure a large states response against the 8 MiB cap.
- **HA-5.** **Planned**: WebSocket transport for area and device names
  needs Jon's hard-rule amendment and a separate decision entry.
- **HA-6.** Jon chooses whether to permit an explicit HTTP exception.
- **HA-7.** Confirm history mapping on a test instance.
  Review the proposed schemas and bounds before implementation.
- **HA-8.** V1 has no command to list saved results, like `unifi_wifi`
  today. Decide one shape for both modules later (UniFi Q1 and Q2).
