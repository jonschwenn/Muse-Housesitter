# Home Assistant as a Housesitter data source

Original design, 2026-12-18. See the [module spec](../modules/home_assistant.md)
for current behaviour.

The HTTPS requirement below is historical.
[D59](../DECISIONS.md#d59-use-home-assistants-default-connection-2026-12-29-jon)
records the current decision.

## Questions for Jon

Jon approved the design on 2026-12-21: three GET routes for config, states
and filtered history, `sensor` and `binary_sensor` as default domains, and
verified HTTPS only. Still open:

- For later live checks, which HA test instance will you set up with a
  dedicated non-admin account and token? Save the token in the local
  secrets directory. Never paste it in chat.

The reader would run on the Pi alongside the Muse SDK. Code waits for
Jon's spec approval and Ember to pass stage 1, with Spark at max as the
fallback. [Minimum-core plan](minimum-core.md#tracks)

## Spook

Spook is an MIT-licensed community integration for HA, maintained by Franck
Nijhof and installed through HACS. It requires HA 2026.12.1 or later. Its
actions, repairs, automation triggers, helpers, admin panel and AI tools
run inside HA. Spook has no network API of its own.
[Spook](https://spook.boo) · [Spook repository](https://github.com/frenck/spook)
· [Spook security](https://spook.boo/security)

Even a read-like action such as `repairs.list` uses the same service-call
route as actions that disable entities, delete backups or restart HA.
Clients call these actions through `POST /api/services/<domain>/<action>`
or WebSocket `call_service`. The module registry permits POST only on literal
paths ending in `login` or `logout`. Opening the service route would expose read and
write actions through the same API, and a broad path match could admit
either. Repairs are outside `/api/states` because they are separate from
entities. If HA exposes any Spook entities in its states response, the
reader can treat them like any other eligible entity.
[Spook actions](https://spook.boo/actions) · [Spook repairs](https://spook.boo/all-repairs)
· [HA REST API](https://developers.home-assistant.io/docs/api/rest/)
· [HA WebSocket API](https://developers.home-assistant.io/docs/api/websocket/)

## HA APIs and hard rule 1

- **REST.** GET reads include health, configuration, states, history,
  logbook, calendars, cameras, error logs, and lists of components, events
  and services. Collection uses three GET routes for config, states and
  filtered history. Doctor also uses an allow-listed access check.
  The core rejects the health route's trailing slash.
  Template rendering and config checking use admin POSTs, outside the v1
  allow-list. Setting or deleting state, firing events, calling services and
  submitting intents or conversation requests are also outside it.
  [HA REST API](https://developers.home-assistant.io/docs/api/rest/)
- **WebSocket.** `get_states`, `get_config`, `get_services` and entity
  registry listings are reads. The display listing includes area and
  device IDs. The cited API page does not document area or device registry
  listing commands. Entity subscriptions deliver updates, while service
  calls, event firing and changes to exposure settings can write.
  [HA WebSocket API](https://developers.home-assistant.io/docs/api/websocket/)
- **HA's MCP server.** One `POST /api/mcp` surface carries tools. The
  Device control set can read and control exposed entities. The Home
  Assistant set requires admin access and can call any action or reload
  config entries. The main URL has an opt-in read-only setting and the
  per-set URLs lack that setting. The server uses OAuth 2.0 with PKCE
  and Streamable HTTP with an SSE fallback. Entity names reach clients as
  supplied. [HA MCP server](https://www.home-assistant.io/integrations/mcp_server/)
  · [HA LLM tools](https://www.home-assistant.io/integrations/llm/)

| Option | What it needs | Hard rule 1 verdict |
|--------|---------------|---------------------|
| REST reader | Core HTTP client and fixed allow-listed GET routes. | Meets the rule with the documented allow-list. |
| WebSocket | A new core transport and message-type allow-list. Python's stdlib has no WebSocket client. | Outside the current rule. Requires Jon's explicit amendment and a decision entry. |
| HA's MCP server | OAuth, streaming and HA tool exposure settings. | Outside the current rule. The path allow-list cannot distinguish reads from controls and Housesitter cannot verify HA's read-only switch. |
| Add-on or custom integration | Deployment in HA and work tied to its releases. An integration runs with the full `hass` object. | Outside the proposed read boundary. In-process access bypasses the core allow-list, and the deployment moves collection away from the SDK on the Pi. |

## Account, token and hard rule 6

Use a dedicated HA user with Administrator off. This account can still
control devices. Long-lived tokens are created in the user's profile, are
valid for ten years, and act as that user without separate token scopes.
The owner can revoke the token in the profile. With `doctor --check`,
the module checks token acceptance with `GET /api/config`, then checks
whether the token belongs to an administrator. An inconclusive result
leaves access unverified. [Doctor access check](../modules/home_assistant.md#81-access-check)
[HA authentication](https://developers.home-assistant.io/docs/auth_api/)
· [HA permissions](https://developers.home-assistant.io/docs/auth_permissions/)

Store the token in `~/.config/housesitter/secrets/<name>` with mode 600.
Config names the file through `token_secret`. The secrets directory is beside the active config.
Use `ctx.secret` for Context log redaction. The token travels only in
the Authorization header of allow-listed requests. Redirects are never
followed. Keep it out of config, arguments, saves, output and errors.
Verified HTTPS is required (Jon, 2026-12-21), with system trust, a CA
file or a certificate pin. HA defaults to plain HTTP, so the owner sets up
TLS first. A plain-HTTP setting was rejected: it would send the token
readable on the LAN, and anyone who obtains the token gets the account's
permissions, which can include controlling devices.

## Untrusted text and hard rule 8

HA entity IDs, friendly names, states and units are data supplied through
HA. Give them typed fields, cap their lengths and use the runner's control
character stripping. Keep them out of command descriptions, warnings and
instructions. Build new records from declared fields. Read only four
attributes for current states: `friendly_name`, `unit_of_measurement`,
`device_class` and `state_class`. Other attributes can contain tokens
directly or in URLs. [HA REST state objects](https://developers.home-assistant.io/docs/api/rest/)

## Privacy

The default domains are `sensor,binary_sensor`. The owner opts in to
other domains such as lights, locks and alarm panels. HA's states listing
returns entities the token's user can read. Domain filtering happens on
the Pi before saving or returning results. History asks HA for explicitly
named entities and drops any others it returns. HA's config contributes
its version and time zone. The design excludes location name, coordinates, elevation, context user IDs, images and personal logs.

State readings and timestamps can reveal routines or presence even with
the default domains. Results go to the owner's Muse. Entity IDs are
returned by default under D2 and omitted with `identifiers: "none"`.
That setting still leaves names and state readings in the output. Saved
files keep full normalised records locally under the SDK run-as account
and follow Housesitter retention. [Decision D2](../DECISIONS.md#d2-personal-tool-real-identifiers-by-default-no-hashing-2026-11-04-jon)
· [Identifiers and privacy](../ARCHITECTURE.md#7-identifiers-and-privacy)

## What v1 cannot see

V1 has no area or device registry names, Spook repairs, camera images,
calendar entries, logbook, or error log. A snapshot is one observation
of HA's state. History covers the recorded states HA returns for the
requested entities and window. It gives Muse timestamps for those records
without filling gaps, averaging, or inferring what happened between them.

## Checklist for a new system

1. Run the reader on the Pi through the core HTTP client. Define the
   allow-list, deadlines, retention, paging and oversized-response errors.
2. Use the least-privilege account available and read credentials through
   `ctx.secret`. Say what doctor can verify about account access.
3. Build typed records field by field, marking identifiers and untrusted
   text. Drop unnecessary personal data. Leave interpretation to Muse.
4. Get Jon's spec approval. Start with invented fixtures, pin output fields
   and exercise conformance. Write the module's `SKILL.md` with command
   guidance, reliability, privacy and collection limits.
   [Module guide](../MODULES.md) · [UniFi spec](../modules/unifi_wifi.md)

## Open items

- **HA-1.** Verify that HA accepts unencoded UTC timestamps ending in
  `Z` in the history path and query. The core refuses any `%` in either.
- **HA-2.** Verify on a live instance that Settings has no option to
  assign the Read only group, as shown in the Home Assistant 2026.12.3 source.
- **HA-3.** The `HEAD /api/error_log` admin probe is out. HA's HEAD
  behaviour is unverified. Revisit only with test evidence.
- **HA-4.** Measure a large installation's states response against the
  8 MiB body cap. A larger body fails the snapshot with
  `upstream_unexpected` and leaves no partial save.
- **HA-5.** **Planned** behind its own decision entry and hard-rule
  amendment: a WebSocket read transport for area and device names.
- **HA-6.** Decided: verified HTTPS only (Jon, 2026-12-21).
  [D59](../DECISIONS.md#d59-use-home-assistants-default-connection-2026-12-29-jon)
  supersedes this decision.
- **HA-7.** Confirm history response mapping on a test
  instance. Review the limits and schemas in the
  [draft module spec](../modules/home_assistant.md).
- **HA-8.** Decide saved listing for both modules, including the page size.
  [UniFi spec](../modules/unifi_wifi.md#7-open-items-for-this-module)

## Proposed entry D50. Home Assistant REST reader (2026-12-18)

- **Decision.** Run `home_assistant` beside the Muse SDK on the Pi. Use
  three allow-listed GET routes, a dedicated non-admin account and a token
  from the secrets directory. Require verified HTTPS. Save snapshots and bounded histories on demand.
- **Why.** The core can enforce the REST method and path boundary. The
  module gives Muse current states and recorded history without taking
  actions or calculating verdicts.
- **Rejected.** Spook actions, HA's MCP server, an add-on or custom
  integration, a WebSocket transport in v1, and state change, personal
  log and image endpoints.
- **Status.** Proposed, pending Jon
