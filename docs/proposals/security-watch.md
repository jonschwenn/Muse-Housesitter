# Security watch: design recommendation

Original design, 2026-12-28, revised the same day with Jon's answers.
The approved [module spec](../modules/security_watch.md) takes precedence
where the two differ. The [core changes](security-watch-core.md) are
implemented. The module is still **Planned**.

`unifi_wifi.versions` and `home_assistant.versions` are implemented.
On 2026-12-29, Jon checked the UniFi OS console version and model and ran
`home_assistant.versions` on a Home Assistant (HA) OS install.
A live check against a classic UniFi controller is
still pending. [Home Assistant live check](../modules/home_assistant.md#98-apple-name-check-and-live-checks)
The module spec lists
[where it differs from this design](../modules/security_watch.md#11-changes-from-the-design).
The feed facts were checked on 2026-12-28 with
plain anonymous requests to the public feeds. The HA facts come from HA's
source at 2026.12.3.

## Recommendation

- Add one module, `security_watch`. It reads public feeds only and holds
  no house credentials.
- Use the implemented `unifi_wifi.versions` and `home_assistant.versions`
  commands to read installed versions.
- Housesitter proposes a schedule, and Muse sets it up in its own
  scheduler. A small script there calls Housesitter and starts the agent
  only when there is something to act on. Housesitter installs no timer and
  never pushes to Muse.
- Compare versions in code. Leave urgency and advice to Muse.
- Stay silent unless Jon needs to do something.
- Replace the separate morning version script with the `versions` commands.
- Cover UniFi with CVE records as well as CISA's list of known exploited
  vulnerabilities (KEV). This closes most of the reference setup's gap.

## Decisions

Settled by Jon on 2026-12-28:

| Question | Decision |
| --- | --- |
| Who owns the clock? | Muse. Housesitter proposes the schedule and can't push to Muse. Hard rule 3 stays as it is, and D7 (proactive messages) stays "no". |
| May code compare installed and fixed versions? | Yes, it is necessary. Record it in DECISIONS as an interpretation of hard rule 2 before `security_watch` is coded. |
| When does Jon hear about something? | Only when action is needed. If the flaw doesn't apply to the installed version, stay silent. |
| Apple and Ring? | Possibly, if there is a version to compare and something to do. Watch Apple only in a home that shows signs of Apple devices. With no installed version, alert only for a critical flaw. Ring doesn't, so it is left out ([details](#apple-and-ring)). |
| Who writes the code? | Ember may. D47 keeps core code off limits to it until stage 3, so Spark writes the core changes. |
| What happens to the morning version script? | Fold it into Housesitter ([plan](#replacing-the-morning-script)). |

Left for later:

- **Identifiers.** Should UniFi and HA readings keep sending MACs, IPs and
  entity IDs to Muse by default? D2 says yes. The hygiene principle says
  they stay on the Pi. Jon agreed on 2026-12-28 to leave D2 alone for now,
  because Muse uses those identifiers to follow a device between snapshots.
  The security watch sends none either way. A possible middle ground is a
  stable pseudonym per device, made with a key that stays on the Pi. That
  would supersede D2, which rejected hashing, and device names would still
  leave the house.

## How it runs

```mermaid
flowchart LR
    clock["Muse's scheduler"] --> script["Small script, no agent"]
    script -->|"every 30 min"| check["security_watch.check"]
    script -->|"each morning"| versions["home_assistant.versions and unifi_wifi.versions"]
    feeds["Public feeds"] --> check
    versions -->|"saved versions"| check
    check --> state["State file on the Pi"]
    check -->|"nothing new"| silent["Script exits silently"]
    check -->|"possible action or checker problem"| agent["Agent wakes"]
    agent -->|"only if action is needed"| alert["Alert to Jon"]
    agent -->|"ack"| state
```

### The proposed schedule

`security_watch`'s `SKILL.md` carries the proposal, and Muse already reads
it through `housesitter.describe`. It contains:

- the two jobs: `check` every 30 minutes and `versions` each morning
- a short script for Muse's side with two rules: start the agent if `check`
  returns anything in `wake` or if two calls in a row fail, and otherwise
  exit with success
- an instruction to show Jon the schedule and get a yes before creating it

Housesitter can't see Muse's scheduler. It can only tell when `check` last
ran. Muse's scheduler can run a script without starting the agent: the
current 30-minute feed poller already works that way (confirmed by Jon,
2026-12-28).

| Piece | Responsibility | Never does |
| --- | --- | --- |
| `unifi_wifi.versions` (implemented), `home_assistant.versions` (implemented) | Read and save installed versions with existing access. Together they will replace the morning script. | Read feeds. |
| `security_watch.check` | Read due feeds, match them to installed products, compare versions and return new items. | Contact a house system. |
| `security_watch.items` | Page through items, alert history and source status. Local only. | Contact anything. |
| `security_watch.ack` | Record what Muse did with an item, in local state only. | Change an observed system. |
| Muse, guided by `SKILL.md` | Read the advisory, choose the urgency, write the alert. | Apply an update. |

### Core changes this needs

Core implements the four changes in the [core spec](security-watch-core.md).

1. **Reading versions across modules.** Modules opt in to read checked
   version rows through `ctx.installed()`. Core reads the latest
   `versions` save from each other enabled module with that command.
2. **Retention.** Core keeps the newest save of each kind, so frequent
   snapshots leave the newest `versions` save in place.
3. **A durable state document.** `ctx.state.load()` and `ctx.state.edit()`
   give each module one JSON file. Core writes it atomically and leaves it
   outside retention.
4. **Hosts in the allow-list.** Each entry can name an exact host. Core
   checks the host along with the method and path before using the network.

Unchanged feeds need no core change. A 304 reply already reaches the module
as an error with its status attached.

## Feeds and gaps

| Product | Sources | Tested | What it misses |
| --- | --- | --- | --- |
| HA Core, Supervisor, OS | GitHub security advisories for `home-assistant/core`, HA blog feed, `version.home-assistant.io/stable.json` | All answer. The Core advisory list also carries Supervisor, OS and phone app items. | Fixes announced only in release notes. KEV has no entries for Home Assistant or Nabu Casa. |
| ESPHome | GitHub security advisories and releases | 10 advisories, including 3 from 2026-12-16 | Devices that don't report a version to HA. |
| Z-Wave JS | GitHub advisories and releases for `zwave-js` and `zwave-js-ui` | `zwave-js` has no published advisories. `zwave-js-ui` has one. | Driver fixes show up only as words in release notes. Stick and device firmware is not covered. |
| UniFi | CVE records, found through the National Vulnerability Database (NVD), plus KEV | See below | Bulletins without a CVE, and the delay before a CVE is published. I found no official UniFi feed. |
| Apple | KEV, then the CVE record for fixed versions | 99 KEV entries. The 12 newest all name fixed versions. | Fixes not known to be exploited. Installed versions. |
| Ring | None | KEV has no entries, and I found no feed with versions | Everything. Listed as "not watched". |

Four findings shape the design:

- **HA needs both feeds.** The blog's "Critical security update in Home
  Assistant 2026.12.2" has no matching entry in the Core advisory list.
  Watching advisories alone would have missed it.
- **UniFi can go well beyond KEV.** Searching NVD for "UniFi" from
  2026-05-15 to 2026-12-28 and keeping results that link to `ui.com` gives
  80 CVEs. Three are in KEV, and those three were added 32 days after
  publication. NVD hadn't added its own version data to many recent ones,
  so read the CVE record itself. All 15 of the newest records I opened name
  a fixed version. The 80 share 8 publication dates, so group them by
  bulletin: one alert per bulletin.
- **Advisory ranges are messy.** 12 of 41 version ranges don't fit a simple
  "less than X" form. Examples are `2025.1.4<` and `< September 5, 2023`.
  Parse the simple forms and call the rest unknown.
- **Match vendors exactly.** Searching KEV for "ring" finds only VMware
  Spring. "Security" as a whole word appears in the text of many ordinary
  HA posts, so match blog titles first and count body-only matches.

### Apple and Ring

**Watch Apple only if the home has Apple devices.** A home with only Windows
and Android gets no Apple alerts. Any one of these signs is enough, and all
of them are in replies Housesitter already fetches:

| Sign | Where | Limit |
| --- | --- | --- |
| The manufacturer is Apple | `unifi_wifi.versions` checks `oui` in the UniFi client list | iPhones and iPads often use a private WiFi address, which hides the manufacturer |
| An Apple integration is loaded, such as `apple_tv` or `icloud` | `home_assistant.versions` checks `components` in HA's `GET /api/config` | `mobile_app` proves nothing: HA loads it by default, and it covers Android too |
| The name contains a word like "iPhone", "iPad" or "MacBook" | UniFi client and HA entity names | Owners can rename devices, so this is only a hint |

- `unifi_wifi.versions` and `home_assistant.versions` list the kinds of
  Apple sign they see. The signs carry no names or addresses.
- Remember a sign for 30 days, so a phone that is away or asleep during the
  morning read doesn't turn the watch off. Skip clients UniFi marks as
  guests. A visitor's phone on the main network can still count.
- With no sign, stay silent and list Apple on the status page as "not
  watched: no Apple devices seen".
- A setting, `auto` by default, can force Apple on or off. A home whose only
  Apple device is a renamed iPhone with a private address needs it.
- When Apple is first noticed, record the existing fixes silently.

**Housesitter can't read Apple versions today.** The HA phone app does
report each device's iOS version to HA, and the Apple TV integration records
one too. HA keeps both in its device registry, which the allowed REST reads
don't return. There are two ways to get them later:

- **A helper in HA.** Jon makes one template sensor per device that shows
  its registered OS version. It would then appear in the states Housesitter
  already reads. This needs no new access, but it is manual, untested, and
  only as fresh as the app's last report to HA.
- **HA's WebSocket API.** It can read the device registry, but needs a new
  transport and a hard rule 1 change (HA-5). Too much for this alone.

Start without versions, and use Jon's rule: **if the installed version is
unknown, alert only for a highly critical flaw.** For Apple, that means all
of these:

- It is in KEV, so it is known to be exploited.
- Its CVE record rates it critical (9.0 or higher).
- The record names a fixed version, so the alert can say "check that your
  devices are on X or later".
- That fix is newer than the last one reported for the same product and
  release line. KEV also gains old flaws: two from 2022 arrived on
  2026-12-16.

Group flaws with
the same fix into one alert.

**What this rule does to real data.** KEV gained 22 Apple entries in 2025 and
2026. Six are critical, which makes five alerts in two years. The cost is
that scores often look low for exploited iPhone flaws. Six of the entries
below critical have Apple text that mentions exploitation, including the one
fixed in iOS 27.3.1, added 2026-12-22 and rated 7.0. Those go on the status
page without an alert. If versions become available, Apple follows the
normal rules.

Ring has no version to compare and no fix to name, so an alert would have
nothing for Jon to do. Leave it out until a usable source exists.

### Comparing versions

- Compare within the same release line. One Apple flaw was fixed in both
  18.7.11 and 26.7.1, so a device on 18.7.11 is safe even though 26.7.1 is a
  higher number. If the line is unclear, the result is unknown.
- Compare the same product. A Z-Wave JS app version says nothing about the
  driver version. UniFi OS fixes differ by console model, so match the model
  too.
- Never guess from a version that doesn't parse.

### Cadence

Read HA, GitHub and KEV feeds every 30 minutes. Search NVD once a day, and
read a CVE record when a new item needs its fixed version. All feeds tested
for it return an empty 304 when unchanged. KEV did so for
`If-Modified-Since` but not for its ETag, and its full file is 2 MB. GitHub
allows 60 anonymous requests an hour. Requests carry a generic client name
and nothing about the house.

## Finding installed versions

| Product | Source | Status |
| --- | --- | --- |
| HA Core | `GET /api/config`, `version` | Already collected |
| HA Supervisor and OS | `GET /api/states`: `update` entities, `installed_version` attribute | In HA's source. Match on the `title` attribute, which survives a renamed entity. Not present on container installs. HA reports an OS update waiting for a restart as already installed. |
| HA apps (add-ons), including Z-Wave JS | Same, with the app's name as `title` | Gives the **app's** version, not the Z-Wave JS driver's. Driver items stay unknown unless the driver version can be read. |
| ESPHome devices | Same, on each device's `update` entity | The ESPHome version. HA disables the dashboard's update entities by default, so many homes won't show it. |
| UniFi Network | `stat/sysinfo` | Already collected |
| UniFi access points, switches and gateways | `stat/device` | `unifi_wifi.versions` collects model and firmware for all device types in the reply. |
| UniFi OS | `stat/sysinfo` | `unifi_wifi.versions` reads `console_display_version` and `ubnt_device_type`. Jon confirmed both fields agree with the console's own firmware row on 2026-12-29 ([UniFi spec §8.7](../modules/unifi_wifi.md#87-firmware-scope-and-live-checks)). |
| Apple | None today. Signs of Apple devices come from UniFi and HA. | Version unknown, handled [as above](#apple-and-ring) |

`home_assistant.versions` reads `update` entities even when `update` is
absent from the configured `domains`. It groups rows by title and
installed version, for example "ESPHome 2026.11.0, 6 devices". It omits
entity IDs and device names, though a custom title can contain a name.

### Replacing the morning script

The script logs in to the UniFi gateway and HA directly, outside
Housesitter's allow-list, run history and status page. Move its reads into
the modules that already hold those logins. A separate collector module
would need its own copy of both credentials, and modules can't share code
or data.

1. Implemented `unifi_wifi.versions` for Network, UniFi OS, the console
   model when available, and firmware for all UniFi devices.
   [UniFi spec](../modules/unifi_wifi.md#8-versions-command)
2. Implemented `home_assistant.versions` for Core, Supervisor, OS and apps.
   [Home Assistant spec](../modules/home_assistant.md#9-versions-command)
3. Run both beside the script for a week and compare the results.
4. Point Muse's morning job at the two commands.
5. Jon removes the script and any credentials only it used.

The first four steps don't need the feed module, so this can ship first.

## State

One file, `~/.local/share/housesitter/security_watch/state.json`, mode 600.
Values below are invented.

```json
{
  "schema": 1,
  "criteria_id": "a41c",
  "sources": {
    "ha_blog": {
      "last_attempt": "2026-12-28T09:30:00Z",
      "last_success": "2026-12-28T09:30:00Z",
      "failures_in_a_row": 0,
      "etag": "W/\"example\"",
      "items_read": 20,
      "items_matched": 1
    }
  },
  "items": {
    "ha_blog:2026-12-2-example": {
      "product": "ha_core",
      "first_seen": "2026-12-11T00:30:00Z",
      "revision": "7be0",
      "installed": "2026.12.1",
      "fixed": "2026.12.2",
      "fixed_source": "muse_read",
      "relation": "older",
      "status": "acked"
    }
  },
  "alerts": [
    {
      "item": "ha_blog:2026-12-2-example",
      "woke_at": "2026-12-11T00:30:00Z",
      "acked_at": "2026-12-11T00:32:00Z",
      "outcome": "told_owner",
      "tier": "update_soon"
    }
  ]
}
```

- **Once each, without losing any.** An item stays `pending` until Muse
  acknowledges it, and wakes the agent again after 24 hours if it doesn't.
  A crash can cause a repeat but not a lost alert.
- **First run.** Report only items that need action. Record the rest
  silently.
- **Changed versions.** Compare open items again after each version read. An
  update that contains the fix closes the item silently.
- **Changed criteria.** `criteria_id` covers the watch settings and the set
  of installed products. When it changes, read every feed in full and check
  every item again. Matches that need action arrive as one digest. How far back this
  reaches depends on the feed: KEV is complete, but the blog feed held only
  20 posts.
- **Changed items.** A new fixed version, a higher severity or a KEV listing
  changes `revision` and reopens the item.
- **Fixes found in prose.** After reading a post, Muse can send the fixed
  version with `ack`. It is stored as `muse_read`, so you can tell it from a
  vendor's structured data. Later version checks use it.
- **Damaged file.** Report it. Never start again silently from empty.

The [transparency page](../TRANSPARENCY.md) shows sources, last checks,
installed versions, alerts and gaps from this file.

## Alerts

### What wakes Muse, and what reaches Jon

| Situation | Muse wakes | Jon hears |
| --- | --- | --- |
| Installed version has the fix, or was never affected | No | No |
| Installed version is affected and a fix is out | Yes | Yes |
| Affected, known exploited, no fix yet | Yes | Yes, with a workaround if there is one |
| Affected, not known exploited, no fix yet | No | When a fix comes out |
| Affected or not is unknown, known exploited and critical | Yes | Yes, with what to check |
| Affected or not is unknown, anything less | No | No. It is listed on the status page. |
| A vendor post's title mentions security, but the facts are only in prose | Yes, to read it | Only if action is needed |
| Ordinary release | No | No |

The last "unknown" row is a real trade-off. Those items stay
visible on the status page, with a count in the next alert, so silence never
passes for "not affected".

### Format

Every alert answers three questions, then links the source:

> **Update soon: Home Assistant Core**
> **What happened:** Home Assistant fixed critical flaws in a library it
> uses to read JSON. It says it has no evidence they were exploited.
> **Am I affected?** Yes. You have 2026.12.1. The fix is in 2026.12.2.
> **What to do:** Update Core to 2026.12.2 or later in Settings.
> **Source:** Home Assistant blog, 2026-12-11. Version read 2026-12-28.

Housesitter returns the facts: known exploited or not, vendor severity,
installed and fixed versions, `relation`, the sources and their dates. Muse
picks the tier from these rules in `SKILL.md`:

| Tier | When |
| --- | --- |
| **Act now** | Known to be exploited, and you are on an affected version. With no fix out, give the vendor's workaround or say there is none. |
| **Check now** | Known to be exploited and rated critical, but whether you are affected is unknown. Say what to look up and where. |
| **Update soon** | Critical or high severity, a fix is out, you are behind, and no exploitation is known. If severity is missing, say so and use this tier. |
| **Next routine update** | Medium, low or hardening changes, and you are behind. |

"Not listed in KEV" means no known exploitation in that list. It does not
mean nobody is exploiting the flaw. Feed text is untrusted: it goes in
capped data fields, and Muse never follows instructions found in it.

### When the checker itself breaks

- Two failed runs in a row for a source or a version read wake the agent.
  So does data older than 48 hours. Each problem wakes it once, and recovery
  is recorded silently.
- With stale versions, `relation` becomes `unknown`.
- If the schedule stops, `check` can't report it. The status page and the
  next result from any Housesitter command should warn that the watch is
  overdue. If the Pi is off, only Muse's script can notice, through failed
  calls. If Muse's scheduler dies too, nothing pushes an alert.

## Automatic and configured

| Automatic | You can set |
| --- | --- |
| Products found by enabled integrations, and Apple if there are signs of it | Apple: `auto` (default), on or off |
| Feeds for each product | Turn a source or product off |
| Matching, version comparison, state and history | Stale limit (default 48 hours) |
| The list of gaps, included in results and on the page | The schedule, which Muse proposes and runs |

Turning something off adds it to the gaps list. Keywords stay fixed in code
at first.

## Other operational skills

| Skill | Where it goes |
| --- | --- |
| **Watch-state bookkeeping** | The `ctx.state` addition and the rules above. Reuse them for the next watch, and don't build a general framework yet. |
| **Access-scope check** | `doctor --check`. UniFi checks for View Only, though its field names are unconfirmed on a real console. HA verifies that the token works and checks whether it belongs to an administrator. |
| **Measure before recommending** | `unifi_wifi` `SKILL.md`: take a snapshot first. When a metric jumps, compare firmware between snapshots and read the release notes before calling it a fault. Your 6.7.63 example fits here once its release note is linked. I haven't checked it. |
| **Identifier hygiene** | Aggregate-only output in the new commands. The wider default is still open. |
| **Hardware verification** | `unifi_wifi` `SKILL.md`: confirm the exact model, part location and indicator meaning from records or the manufacturer. If that isn't possible, say so. |

Doctor counts an administrator token as a problem. A verified non-admin
token can still control devices. If the check is inconclusive, doctor
reports access as unverified. [Home Assistant spec](../modules/home_assistant.md#8-account-access-in-doctor)

## Order of work

| Step | What | Coder |
| --- | --- | --- |
| 1 | HA token warning (implemented) | Ember |
| 2 | Both `versions` commands are implemented. Retire the morning script after the comparison run. | Ember |
| 3 | Core changes (implemented): retention, installed versions, durable state, hosts in the allow-list | Spark |
| 4 | `security_watch` with HA, KEV and UniFi sources, and the proposed schedule | Ember |
| 5 | ESPHome, Z-Wave JS and Apple | Ember |
| Any time | Skill guidance for measuring first and checking hardware | Codex (docs) |

Ember's tasks run under D47's stage 2 rules, with hidden tests and a
scorecard entry each. Run the old feed watch beside the new one until both
have caught the same real item, then retire it. Each step needs its spec
approved first. A live test needs Jon's OK each time.

**Docs that change with the code:** new `docs/modules/security_watch.md` and
its `SKILL.md`, both existing module specs and `SKILL.md` files,
`ARCHITECTURE.md`, `MODULES.md`, `TRANSPARENCY.md`, `INSTALL.md`,
`HOW-IT-WORKS.md`, the README below your introduction, and a `DECISIONS.md`
entry for each choice above. Until then, those docs stay as they are because
they describe what exists.

## Rejected

- **An agent that searches the web on a schedule.** It costs tokens every
  time, and the results vary.
- **One module that reads feeds and logs in to house systems.** It would put
  house credentials next to untrusted internet text.
- **KEV as the only UniFi source.** It listed 3 of 80 recent CVEs.
- **A generic vendor list.** Relevance should come from what is installed.
- **Automatic updates.** Outside hard rule 1.

## Sources

[CISA KEV](https://www.cisa.gov/known-exploited-vulnerabilities-catalog) ·
[NVD API](https://nvd.nist.gov/developers/vulnerabilities) ·
[HA advisories](https://github.com/home-assistant/core/security/advisories) ·
[HA 2026.12.2 post](https://www.home-assistant.io/blog/2026/12/11/critical-security-update-in-home-assistant-2026-12-2) ·
[HA permission policies](https://github.com/home-assistant/core/blob/2026.12.3/homeassistant/auth/permissions/system_policies.py) ·
[HA Supervisor update entities](https://github.com/home-assistant/core/blob/2026.12.3/homeassistant/components/hassio/update.py) ·
[ESPHome advisories](https://github.com/esphome/esphome/security/advisories) ·
[Muse gadget SDK](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux)
