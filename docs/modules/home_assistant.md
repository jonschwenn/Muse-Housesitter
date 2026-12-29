# Module spec: `home_assistant` — Home Assistant states, history and versions

Status: implemented in version 0.1.0. The module collects current states,
recorded history and installed versions, and reads saved results. The
`versions` live check is complete (§9.8). Other live checks are open (§7). Jon
approved the doctor and `versions` specs on 2026-12-28. Doctor checks
administrator access (§8). The `versions` command (§9) is implemented.

Schemas: `housesitter.home_assistant.snapshot/1`,
`housesitter.home_assistant.history/1`, `housesitter.home_assistant.versions/1`
and `housesitter.home_assistant.get/1`.

## 1. Purpose

Read and save Home Assistant (HA) states, bounded history and installed
versions on demand. Muse interprets the results.

### Questions this lets Muse answer

- What is `sensor.demo_room_temperature` reporting, and in what unit?
- Which of the configured entities report `unavailable` or `unknown`?
- When did a named entity's recorded state change during the last day?
- Which versions of Home Assistant and its apps are installed?

### What it cannot see

The module covers states and recorded history for entities in configured
domains that the account can read. See §9.6 for version coverage. Area
and device records, Spook repairs, images, calendars and logs are out of
scope. Muse handles comparisons.

## 2. Upstream

### 2.1 Account

Create a dedicated Home Assistant user in Settings with **Administrator**
off. This user can still control devices. Settings offers only the
Administrator switch and cannot assign the Read only group (HA-2).
Create and revoke the long-lived token in the user's profile. It acts as
that user without separate scopes.
[HA authentication](https://developers.home-assistant.io/docs/auth_api/)
· [HA permissions](https://developers.home-assistant.io/docs/auth_permissions/)

`token_secret` names a mode-600 file in `secrets/` beside the active
config. The module reads it through `ctx.secret` for Context log redaction.
After the secret reader removes one optional trailing line ending, the
token must be nonempty and contain only printable ASCII characters
U+0021 through U+007E. The module sends it as a bearer token in the
Authorization header only to the configured origin. Home Assistant
serves plain HTTP by default and supports HTTPS. See §2.4 for connection
options and the risk of plain HTTP. Housesitter only sends reads.
Keep it out of arguments, config values, output, logs, saves and errors.
The core refuses redirects.

### 2.2 API

Run REST reads through `ctx.http` on demand.
[HA REST API](https://developers.home-assistant.io/docs/api/rest/)

### 2.3 HTTP allow-list (complete)

| Method | Full path match | Query | Used by |
|--------|-----------------|-------|---------|
| GET | `/api/config` | refused | Doctor, snapshot source and versions |
| GET | `/api/backup/download/housesitter-access-check` | refused | Doctor access check (§8.1) |
| GET | `/api/states` | refused | Snapshot and versions |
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

Home Assistant serves plain HTTP until the owner adds a certificate.
The defaults below were checked against Home Assistant source and docs on
2026-12-29.

| Installation | Default HTTP port |
| --- | --- |
| Home Assistant OS, including the Raspberry Pi image, new installs since 2026.8 | 80 |
| Home Assistant OS installed before 2026.8 | Usually still 8123 |
| Home Assistant Container | 8123 |

The owner can change the port or add a certificate in **Settings →
System → Network → HTTP server**. Ask for the address the owner uses in
their browser, including any port.

An `http://` address works with an empty `tls` object and the default
`allow_http` setting (see §5). Anyone who captures traffic between the
Pi and Home Assistant can read the token and act as that user, including
controlling devices, until the token is revoked. A dedicated non-admin
account limits the damage.

For HTTPS, use system trust, a trusted `tls.ca_file` with
`tls.server_hostname` when needed, or a leaf certificate pin in
`tls.fingerprint_sha256`. The client sends the token only after TLS
verification. The module refuses `tls.insecure: true` for both schemes.
Housesitter never falls back from HTTPS to HTTP. Muse needs the owner's
clear consent before switching to HTTP (HA-6).

## 3. Commands

Every command name starts with `housesitter.home_assistant.`. Envelope schemas use
`housesitter.home_assistant.<command>/1`. Params with `?` are optional.

| Command | Timeout | Parameters and behaviour |
|---------|---------|--------------------------|
| `snapshot` | 60 s | `label?: string`, at most 200 characters. Reads `GET /api/config`, then `GET /api/states`. Saves as kind `snapshot`. |
| `history` | 60 s | `entity_ids: array`, `hours: integer`, `end_time?: string`, `label?: string` (at most 200 characters). One history request. Saves as kind `history`. |
| `versions` | 60 s | No parameters. Reads `GET /api/config`, then `GET /api/states`. Saves as kind `versions` (§9). |
| `get` | 10 s | `id: string` (saved result ID), `section?: string` (`entities`, `samples` or `versions`), `offset?: integer` (default 0, min 0). Reads a saved result or one list from its offset. |

Run history records attempts to run `snapshot`, `history` and `versions`. See [D49](../DECISIONS.md#d49-transparency-page-and-run-history-2026-12-21-jon).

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

Before opening a connection for `snapshot`, `history`, `versions` or
`doctor --check`, the module checks the following in order.

1. Refuse `tls.insecure: true` with `config_invalid`.
2. Refuse an HTTP URL when `allow_http` is `false` with `config_invalid`
   and “This config only allows HTTPS. Use an HTTPS address, or remove allow_http to use plain HTTP.”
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
It uses the ID prefix to select the kind (`snapshot_`, `history_` or
`versions_`).
Other prefixes, invalid IDs and missing, unreadable or damaged saves give
`not_found` with “That saved result was not found.” Once the save passes
validation (§4.4), a section that does not fit its kind gives `bad_params`.
Use `entities` for a snapshot, `samples` for a history or `versions` for
a versions result. An offset past the list's end returns an empty list.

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

New collections omit the plain HTTP warning listed in §5. Older saves
can still carry it (see §4.4).

Each command includes the listed fields in `data`.

`data`

| Field | Type | `snapshot` | `history` | `versions` | `get` | Meaning / format |
|-------|------|------------|-----------|------------|-------|------------------|
| `entities` | array | always | absent | absent | for a snapshot | Entity records (§4.1). |
| `samples` | array | absent | always | absent | for a history | Recorded states (§4.2). |
| `versions` | array | absent | absent | always | for a versions result | One row per distinct title and version (§4.6). |
| `apple_signs` | array | absent | absent | always | versions, without `section` | Kinds of Apple sign seen. Empty when none (§9.4). |
| `apple_signs[]` | string | absent | absent | for each sign | versions, without `section` | One sign, `integration` or `device_name` (§9.4). |
| `summary` | object | always | always | always | without `section` | Count for the full result (§4.3). |
| `start_time` | string | absent | always | absent | history, without `section` | Window start, UTC seconds. |
| `end_time` | string | absent | always | absent | history, without `section` | Window end, UTC seconds. |

`get` declares every field above. Identifiers and untrusted text appear
in the row fields marked below.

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
| `update_entities_not_listed` | integer | `update` entities | Entities left out because they gave no usable title or installed version. Versions only (§9.3). | — |

Each count covers the whole result, even when the list spans several
pages. Muse counts domains and `unavailable` or `unknown` states from
the records.

### 4.4 Order and paging

Sort current states by entity ID. Sort history by timestamp, then entity
ID, preserving upstream order for exact ties. Compare IDs by code point and
timestamps as instants.

Large `entities`, `samples` and `versions` lists page within the core's
88 KiB SDK output measure. Whole results include the summary, plus the
window for history or Apple signs for versions. Section reads include
only the requested list in `data`, with the original collection time and
label in the envelope. See §4.5 for source fields.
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
The module rebuilds the result from known fields. For snapshots and
histories it recomputes totals and uses null for missing nullable row or
source fields. Versions saves have additional rules in §9.5.
Saved reads repeat only the recognised warnings for that kind with
duplicates removed. This includes the exact plain HTTP warning from §5
if an older save contains it. For versions, the other recognised
warnings are the two state-row warnings in §9.3.

The runner saves the sanitised full result once with mode 600. The store
caps loads and listing metadata reads at 32 MiB. Before the runner
applies the field caps, the handler encodes `[data, source]` as compact
UTF-8 JSON with `ensure_ascii=False`. If that exceeds 31 MiB, the command
fails with `upstream_unexpected` and saves nothing.

### 4.5 Source

The envelope's `source` contains two fields for snapshots and their `get`
reads. History and versions, including their saved reads, have an empty
`source`. The module omits the HA host and other config fields, including
location name, latitude, longitude and elevation.

`source`

| Field | Type | HA config source | Meaning / format | Flags |
|-------|------|------------------|------------------|-------|
| `ha_version` | string? | `version` | HA version, max 64 chars. | U |
| `time_zone` | string? | `time_zone` | HA time-zone name, max 64 chars. | U |

Snapshot entities carry their own units when supplied. The module omits
HA's default units.

### 4.6 Version rows

`data.versions[]`

| Field | Type | HA source | Meaning / format | Flags |
|-------|------|-----------|------------------|-------|
| `title` | string | Constant `Home Assistant Core` for the Core row, `attributes.title` of an `update` entity for the others | Name of the software, 64 chars. | U |
| `version` | string? | `version` in `GET /api/config` for the Core row, `attributes.installed_version` for the others | Installed version as HA reports it, 64 chars. Null only for Core. | U |
| `count` | integer | derived | 1 for Core. For the others, entities with this title and version, at least 1. | — |

## 5. Config

Within `modules.home_assistant`, require string settings `base_url` and
`token_secret` (e.g. `ha_token`). Supply an `http://` or `https://` origin
with no userinfo and no path beyond an optional trailing slash. For HTTP,
`http://192.0.2.10` uses port 80 and `http://192.0.2.10:8123` uses port
8123. The boolean `allow_http` defaults to `true`. Set it to `false` to
require HTTPS. Use the shared `tls` object under the policy in §2.4. The
`request_timeout_s` number defaults to 15 seconds and accepts 1–60.

The string setting `domains` defaults to `sensor,binary_sensor`. Accept up
to 32 comma-separated names matching `[a-z][a-z0-9_]{0,63}` after trimming
spaces and tabs from each name.
Reject empty, repeated or invalid names before making a request.

Core `enabled` and `retention` apply. Retention counts snapshots, histories
and versions results together and inherits the global default (500 files
unless changed). Set 0 to keep all files. A save that lands out of order
can briefly leave one extra file. Saved states retain identifiers and can
reveal routines.

With `doctor --check`, the module first sends `GET /api/config` under
doctor's shared deadline. A failed token check ends the module check
without a second request. A 401 or 403 from this first request gives
`upstream_auth`. On success, the module sends the access request in §8.1
under the same deadline and returns these lines in order.

1. `Home Assistant answered and accepted the token`
2. The fixed account access line from §8.1.
3. Over plain HTTP only, `plain HTTP: the Home Assistant token and data cross the network unencrypted`.

Of these lines, only the administrator finding counts as a problem. It sets
the module's `problem` to `check_problem`.

## 6. Tests

Start with invented fixtures. Include normal and empty results, 401 and
403 responses, wrong root types, invalid JSON, timeouts,
missing attributes and odd timestamps. Pin every normalised field,
including ordering, counts, sources, units, nulls and initial history
records. Test unexpected history IDs, a minimal series, window limits,
and absence of a request after invalid params.

For `snapshot`, `history`, `versions` and doctor, cover HTTP with
`allow_http` omitted, `true` and `false`, HTTP with TLS options, verified
HTTPS with each `allow_http` setting, and refusal of insecure TLS. Check
refusals before token reads or requests. Confirm that HTTP defaults to
port 80 and honours an explicit 8123. Check that an HTTPS failure never
causes an HTTP request and that an HTTP-to-HTTPS redirect is refused.
Check that new collections omit the HTTP warning and preserve the other
warnings and their order. An older save repeats the exact warning and
drops near-miss text. Doctor puts the warning last over HTTP and omits it
over HTTPS. The warning does not set `problem`.

Check that the example config passes `config-check` with Home Assistant
enabled and that the setup guide stays under 32 KiB.

For doctor, pin request order, no second request on token-check failure,
and the fixed lines for administrator, non-administrator and unverified
access. Check that only the administrator line sets `check_problem` and
that collection never calls the access route.

Include long, injection-style strings, controls, bidi, zero-width and
surrogate characters, huge numbers and non-finite values. Plant secrets
in excluded attributes, URLs, config fields and error bodies, and echo
the credential in a selected field. Check output, errors, saved files
and logs. Include a large fixture that pages within 88 KiB and a response
over 8 MiB that fails without a partial save. Check `get` across
all three kinds, retention, zero network on saved reads, identifier
omission on every page that carries identifiers, and the exact allow-list.
Use the conformance suite and fixture-only CLI evidence. See §9.7 for
versions cases.

## 7. Open items for this module

- **HA-1.** Verify unencoded `Z` timestamps in the history path and query
  against a real Home Assistant instance.
- **HA-2.** The UI gives owners no way to assign Read only, based on the
  2026-12-28 source check of HA 2026.12.3 and its frontend. Live UI
  verification is open. The Read only group has been ruled out as a
  setup option because it can still run commands in HA 2026.12.3. See §8.
- **HA-3 (dropped).** HEAD error-log probe needs test evidence to revisit.
- **HA-4.** Measure a large states response against the 8 MiB cap.
- **HA-5.** **Planned**: WebSocket transport for area and device names
  needs Jon's hard-rule amendment and a separate decision entry.
- **HA-6 (decided).** Follow Home Assistant's HTTP default and support
  verified HTTPS. See [D59](../DECISIONS.md#d59-use-home-assistants-default-connection-2026-12-29-jon).
- **HA-7.** Confirm the implemented history mapping on a test instance,
  including the minimal-response shape and initial boundary record.
- **HA-8.** V1 has no command to list saved results, like `unifi_wifi`
  today. Decide one shape for both modules later (UniFi Q1 and Q2).

## 8. Account access in doctor

In the Home Assistant 2026.12.3 source, Users and Administrators share
the policy `{entities: true}`, which lets both groups control devices.
Doctor checks whether a token belongs to an administrator. If the check
cannot establish that, it reports access as unverified (§5 and §8.1).

In Claude's 2026-12-29 test on a throwaway HA 2026.12.3 instance, a
Read only group token got 401 when toggling a helper. The token could
still call `shell_command`, which ran, and `script.turn_on` returned
200, although the toggle inside the script had no effect. The group
can perform actions, so Housesitter does not document it as a read-only
setup option. This has not been tested on Jon's own Home Assistant.

### 8.1 Access check

After `GET /api/config` succeeds, doctor sends
`GET /api/backup/download/housesitter-access-check` with no query. The
allow-list permits that exact GET path and refuses queries. HA requires
`agent_id` before it looks up a backup, so this request cannot download
one. Doctor uses the probe status for the account access line.

| Probe response | Doctor line |
| --- | --- |
| 400 (administrator, missing `agent_id`) | `problem: this token belongs to an administrator. In Home Assistant, turn Administrator off for the Housesitter user, or create a new token while signed in as that user.` |
| 401 (non-administrator) | `account access: not an administrator (verified from the API). This token can still control devices: Home Assistant has no read-only token. Housesitter only sends reads.` |
| Any other outcome, including 404 without the backup integration or on HA before 2025.1, 403, 5xx, redirect, or timeout | `account access: not verified. Treat this token as able to control devices: Home Assistant users made in Settings can, even with Administrator off. Housesitter only sends reads.` |

Doctor interprets 401 from the probe as an access finding because
`/api/config` already accepted the token. Probe failures leave access
unverified and keep the token-accepted line. A reverse proxy that answers
this path with its own 401 would make an administrator token read as
non-administrator, because doctor sees only the status.

Claude tested this on 2026-12-29 with a throwaway HA 2026.12.3 instance
installed with pip on loopback, invented users, and real long-lived tokens.
The owner and an administrator got 400. A non-admin and a Read only user
got 401. HA showed no notification. The 2025.1.0 and 2025.12.0 source has
the same handler logic.

The rejected `GET /api/config/config_entries/flow/<invented id>` probe
also distinguished administrators (404) from non-admins (401). Every
non-admin run raised HA's “Login attempt failed” notification and the
source shows that it counts toward an IP ban. A write probe would
violate hard rule 1.

### 8.2 Account access during setup and collection

Housesitter permits collection with an administrator token. During setup,
Muse explains the risk and lets the owner choose whether to continue
with that token. Collection never runs the access check.

## 9. `versions` command

The [security watch design](../proposals/security-watch.md) explains why
Housesitter collects installed versions.

### 9.1 Purpose

`housesitter.home_assistant.versions` answers "Which versions of Home
Assistant and its apps are installed?" It also reports signs of Apple
devices. It reports no available updates and makes no comparisons.

### 9.2 Behaviour

The command uses the two existing allow-list entries and the same
connection checks (§3), failure rules and saved-size limit as `snapshot`.

**Outside `domains`.** The command checks `update`, `device_tracker`
and `media_player` rows even if `domains` leaves them out. From the last
two, it returns only the Apple sign in §9.4 (V-1, §9.8). An invalid
`domains` setting still fails with `config_invalid`. `snapshot` and
`history` still follow `domains`.

### 9.3 Output

The field tables are in §4. Only titles and versions are untrusted text,
and none of the fields is marked as an identifier.

- **Core** always has one row, titled `Home Assistant Core`, with count 1.
  Its version comes from `version` in `GET /api/config`, cleaned and checked
  as in step 2. An unusable version is null. The row stays and is never
  counted as left out.
- **Supervisor and OS** appear as `Home Assistant Supervisor` and `Home
  Assistant Operating System` when HA has those entities. Other install
  types don't have them.
- **Apps and devices** use the integration's title, such as `ESPHome`.
  Untitled entities only add to the count. Their names can identify rooms
  or people.
- Process each state row in this order. Step 1 covers all three domains.
  The other steps cover `update` entities only. The other two feed only
  `apple_signs`.
  1. Check the row and its entity ID as `snapshot` does, before filtering
     by domain. Count failures in `invalid state rows skipped: N`. Skip valid
     IDs outside the three domains silently. Keep the first valid row for
     each ID and count later ones in `repeated state rows skipped: N`. Give
     each warning only when its count is above zero. Neither count adds to
     `update_entities_not_listed`. A row with a valid ID can have missing
     or unusable attributes. An `update` row then counts as left out, and
     the other two domains still contribute their entity IDs to the Apple
     name check.
  2. Clean `title` and `version` and check them for the token (§4.0). Cap
     each at 64 characters and trim the ends again. A value that is missing,
     not a string, blank after cleaning or contains the token becomes null.
  3. If the title is now exactly `Home Assistant Core`, drop the row without
     counting it.
  4. If either value is now null, count the entity as left out. It gets no
     row, so a listed title is never null.
  5. Group the rest by title and version.
- Sort by title, then version, by code point.
- Output and saves omit entity IDs, entity names, latest versions and
  release notes. Cleaned titles and versions can still contain custom
  names or addresses. They are saved, returned and shown on the status
  page.

### 9.4 Apple signs

`data.apple_signs[]` lists each sign at most once, in the order below.

| Word | When |
|------|------|
| `integration` | `components` in `GET /api/config` is a list with a string item exactly equal to `apple_tv` or `icloud`. Ignore any other shape or item. |
| `device_name` | The entity ID or `friendly_name` of a `device_tracker` or `media_player` entity contains an Apple device word. |

The Apple device words are `iphone`, `ipad`, `ipod`, `imac`, `macbook`,
`macbookpro`, `macbookair`, `homepod`, `appletv`, `apple tv` and `apple
watch`. In the last two, the space can also be `-` or `_`. Ignore case.
Match only when the character on each side is not an ASCII letter, or is the
end of the text. `Demo-iPhone15` matches. `ipaddress` doesn't. Check
`friendly_name` only when it is a string, after cleaning it as in §4.0 and
before any cap. Skip a name that contains the token. Check the entity ID
as validated in §9.3. Its format allows only lowercase letters, digits, `_`
and `.`, so the forms with a space or `-` can match only a name.
The `unifi_wifi` spec uses the same words. Modules can't
share code, so each keeps its own copy and uses the same test examples.

Ignore `mobile_app` because HA loads it by default and it covers Android.
An empty list means this reading found no sign. Apple devices may still be
present. This command reports one moment. The planned `security_watch`
module remembers signs for 30 days.

### 9.5 Saved reads

Whole-save validation follows §4.4 before `get` returns any page. The
save must contain exactly one Core row with count 1. Only that row can
have a null version. Each title and non-null version must already be
clean, nonblank and within its cap. Counts must be at least 1, title and
version pairs must be distinct, Apple signs must be known words without
repeats, and the left-out count must be nonnegative.

Damage gives `not_found` without repair. A Core row with no `version`
key reads as null. Saved reads ignore extra keys and keep saved row order.

Retention and the status page treat all of a module's collections alike. A
`versions` save can push out an old snapshot, and frequent snapshots can
push out the last `versions` save. A successful `versions` run counts as the
module's last success, so it clears an earlier failed snapshot from the
current problems. The failed run stays in the run list.

This describes retention today. Before `security_watch` ships, core must keep
the last `versions` save
([core changes](../proposals/security-watch.md#core-changes-this-needs)).

### 9.6 What it cannot see

- **Offline or disabled entities.** HA drops the title and version of an
  unavailable entity, so it only adds to the count. HA disables some
  update entities by default, including those for devices managed by the
  ESPHome dashboard. Disabled entities are absent, even from the count.
- **An OS update waiting for a restart.** HA reports the pending OS version
  as installed. Until the restart, the older version is still running.
- **Z-Wave JS driver.** The reported version belongs to the app. The driver
  has its own version.
- **Radio device firmware.** Z-Wave, Zigbee, Matter and Shelly entities set
  no title in HA's source, so they are only counted.
- **Apple versions.** HA keeps them in its device registry.

### 9.7 Tests

- **Fixtures:** a typical house, a container install without Supervisor
  or OS, no update entities, a hostile house and a list large enough to page.
- **Odd values:** missing, blank, non-string and over-long titles and
  versions, the token inside each, absent or unusable attributes, a repeated
  entity, and two entities whose titles match only after cleaning or the cap.
- **Core:** an `update` entity titled `Home Assistant Core` with a different
  version changes nothing.
- **Apple signs:** each word, each separator, near misses such as
  `ipaddress`, matches in other domains (ignored), and a wrong-type
  `components`.
- **Privacy:** plant names, entity IDs and addresses in all three domains
  and check that none reach output, saves, errors or logs. A custom title
  is the documented exception.
- **Saved reads:** no network, rejection of damaged saves (§9.5), extra
  keys ignored, saved row order, recognised warnings and every follow-up
  page.
- **Paths:** the narrow default `domains`, invalid `domains`, transport
  and warnings (§6), the allow-list, run history, the saved-result page,
  mixed runs on the status page, shared retention and conformance.
- **Evidence:** one typical scenario, with a `get` of its save, and one
  with no `update` entities.

### 9.8 Apple name check and live checks

- **V-1 (decided 2026-12-28).** Jon agreed to reading `device_tracker` and
  `media_player` rows outside `domains`. Only the yes-or-no sign leaves the
  command. `snapshot` already downloads the same rows and drops them.
- **V-2 (closed 2026-12-29).** Jon ran `versions` on a live Home Assistant
  OS install with a non-admin account. It returned Core, Supervisor, OS
  and app rows.
