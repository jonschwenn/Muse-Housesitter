# Security watch: closing the coverage gaps

**Planned.** Jon approved this spec, including both choices in §12, on
2026-12-30. Nothing here is built yet. Move these rules into the
[module spec](../modules/security_watch.md) once built. Section references to
existing rules point to that spec. Anonymous requests verified the feed
details on 2026-12-29.

## 1. What changes

| Gap today | After this change |
| --- | --- |
| The module reads the CVE record of an exploited flaw in UniFi Protect, Access, Talk or Connect, but shows nothing. | It wakes Muse. |
| If an installed UniFi or Home Assistant (HA) version cannot be compared, an exploited flaw wakes Muse only at critical severity. | It wakes Muse at any severity. **Agreed.** |
| Exploited Apple, Ring and Nabu Casa flaws are not watched. | They wake Muse. **Agreed.** |
| HA fixes mentioned only in release notes are missed. | A stable release newer than the installed one wakes Muse to read the notes. **Agreed.** |
| ESPHome and Z-Wave JS are not watched. | Their advisories, and releases that mention security, are read. |

"Exploited" means listed in KEV, CISA's list of flaws known to be exploited.
"Wakes Muse" is shorthand. Housesitter can't start or message Muse. Muse's own
scheduler runs a small script every 30 minutes, the script runs `check`, and it
starts the Muse agent only if `data.wake` lists something.
Muse messages the owner only when there is something to do.

This changes two choices from 2026-12-28 for the cases above. The old rules limited
unknown versions to critical flaws and kept ordinary releases quiet. Record the
changes in DECISIONS when built.

### Still not covered

- Flaws in Protect, Access, Talk, Connect, Apple, Ring or Nabu Casa that
  aren't in KEV.
- Raspberry Pi OS. The old morning script records its version, so keep that
  part when the rest of the script is retired.
- Firmware of Z-Wave sticks and devices, and HA `update` entities that
  `home_assistant.versions` leaves out.
- HA phone apps, unless the flaw is in an HA advisory or KEV.

## 2. Sources

Add these `GET` endpoints to the module allow-list (§2.1 of the module spec).

```
version.home-assistant.io  /stable.json
api.github.com             /repos/esphome/esphome/security-advisories       (query allowed)
api.github.com             /repos/esphome/esphome/releases                  (query allowed)
api.github.com             /repos/zwave-js/zwave-js/security-advisories     (query allowed)
api.github.com             /repos/zwave-js/zwave-js/releases                (query allowed)
api.github.com             /repos/zwave-js/zwave-js-ui/security-advisories  (query allowed)
api.github.com             /repos/zwave-js/zwave-js-ui/releases             (query allowed)
```

| Source | Used when | Live check |
| --- | --- | --- |
| `ha_stable` | `home_assistant` is enabled | 2 KB. Lists the versions HA offers for Core, Supervisor and OS. Returns 304 for a matching ETag. |
| `esphome_advisories`, `esphome_releases` | ESPHome is watched (§3) | 10 advisories. 57 stable releases in a year. |
| `zwave_js_advisories`, `zwave_js_releases` | Z-Wave JS is watched (§3) | No advisories yet. An empty list counts as a successful read. 42 stable releases in a year. |
| `zwave_js_ui_advisories`, `zwave_js_ui_releases` | Z-Wave JS is watched (§3) | 1 advisory. 40 stable releases in a year. |

- Follow the timing, failure and size rules in §2.2 of the module spec.
  Read each new source at most every 25 minutes and use its ETag.
- Request advisories with `per_page=100` and releases with `per_page=30`
  (93 KB to 260 KB). Ten was too few: ESPHome's covered only 26 days, betas
  included. Save matching releases on first sight so they survive leaving the
  list.
- With all sources on, a check every 30 minutes makes about 14 GitHub requests
  an hour. GitHub allows 60 an hour per public IP address.
- Keep today's sources first, in today's order. Read the new ones after `cve`,
  in table order, so a slow new feed can't hold up the existing checks.
- For every KEV entry from **any** vendor in §3, save the CVE id, name, date
  added and page link, whether or not that vendor is watched now. Turning one
  on later then needs no new download. The current state file lacks these
  details, and CISA can answer 304. **Omit `If-Modified-Since` when the stored
  KEV facts lack them.**

## 3. Which products are watched

**KEV vendors.** Match the full vendor name after applying §5.2 of the module spec.

| Product | KEV vendor | When |
| --- | --- | --- |
| `unifi_other` | `Ubiquiti` | `unifi_wifi` is enabled |
| `ha_other` | `Home Assistant`, `Open Home Foundation` | `home_assistant` is enabled |
| `apple` | `Apple` | on in `also_watch` |
| `nabu_casa` | `Nabu Casa` | on in `also_watch` |
| `ring` | `Ring`, or `Amazon` when the product has the whole word "Ring" | on in `also_watch` |

Only `Ubiquiti` (4 entries) and `Apple` (99) appear in KEV today. The other
names are guesses at how CISA would write them.

**ESPHome and Z-Wave JS** are watched when `home_assistant` is enabled and its
newest usable `versions` save has a matching row, or when on in
`also_watch`. Match titles using §5.2 of the module spec.

| Product | Installed row | Advisory package |
| --- | --- | --- |
| `esphome` | `ESPHome`, `ESPHome Device Builder` | `esphome` |
| `zwave_js` | `Z-Wave JS`, `Z-Wave JS UI` | `zwave-js`, `zwave-js-ui` |

ESPHome devices and the Device Builder app share version numbers, so compare
them. HA reports the Z-Wave JS **app** version (1.13.1 today), which bundles
driver 15.34.2 and UI 11.29.0. Leave Z-Wave JS rows out of comparisons and
`data.installed[]`.

**New setting**

```json
"also_watch": { "apple": true, "nabu_casa": true, "ring": true, "esphome": false, "zwave_js": false }
```

Each key is optional, and the example shows the defaults. With `esphome` or
`zwave_js` false, a matching HA row still turns that product on. Set it to true
if the home has the product and HA doesn't report its version. Core settings
can't hold a list, so this is a set of switches.

The three vendor checks also run with both `home_assistant` and `unifi_wifi`
off. `doctor --check` still says that no versions are compared.

**Apple signs.** On 2026-12-28 Jon chose to watch Apple only in homes with
signs of Apple devices. Muse will check `data.apple_signs`, which both
`versions` commands already return. If every enabled module's latest result is
fresh and none shows a sign, Muse acknowledges the item without messaging the
owner. If a result is missing or stale, Muse runs that command first. If it
still can't tell, it assumes there are Apple devices. Checking in code would
need a core change.

## 4. New items

Defaults are `needs_reading: true`, `relation: "unknown"`, and null for
`installed_version`, `fixed_version` and `fixed_source`.

"**Recent**" means dated within the last 30 days, or in the future. Without
this limit, a first run would wake Muse for all 99 Apple entries. For a release
or advisory, use the date GitHub published it. One without a readable date is a
skipped record.

`cves` and `cve_count` hold the one CVE of a `kev:` item, or an advisory's CVE if
it has one. Otherwise they are empty and 0. `known_exploited` follows the
existing rule.

### 4.1 Exploited flaws: `kev:<CVE id>`

One item for each recent KEV entry of a watched vendor. `title` is KEV's name
for the flaw, `published_at` the date it was added, `known_exploited` true and
`severity` null. `url` is the first link in KEV's notes on `apple.com`,
`ui.com`, `ring.com`, `nabucasa.com`, `home-assistant.io` or `github.com`, or a
subdomain. Otherwise it is null.

**Ubiquiti** entries use the CVE record first, as they do today.

| The record | Result |
| --- | --- |
| Names no product, one the watch can't place, or one of the not-compared apps (§1 of the module spec) | A `kev:` item, with the record's severity |
| Names only known products | No `kev:` item. The `unifi:` item covers the installed ones, and other models don't apply to this home. |
| Names only known products, none matches an installed one, and the home has a console or device model the watch can't place | A `kev:` item, because that model may be the one affected |
| Is rejected | No item, whatever else applies |
| Isn't read yet, after fewer than two failures and fewer than three runs | Nothing yet |
| Isn't read yet, after two failures or three runs | A `kev:` item until it can be read |

Three runs count even if the record was never reached, so a slow feed can't hide
a flaw. If `unifi_wifi` has no usable `versions` save, nothing can be compared.
Every recent Ubiquiti entry then gets a `kev:` item, without waiting for its
record, unless the record is rejected.

**HA** entries get no `kev:` item if an HA advisory names the same CVE and was
compared with an installed product, whatever the result. An advisory that names
only something the watch doesn't compare, such as a phone app, doesn't count.

### 4.2 Newer HA release: `ha_release:<product>:<version>`

Compare the installed versions of `ha_core`, `ha_supervisor` and `ha_os`
with `stable.json`. Create one item per product if both versions are plain,
the save is fresh, and the installed version is lower.

- The fields are `homeassistant.default`, `supervisor`, and the **highest**
  plain version under `hassos`. That list has one version for each board (18.4
  or 18.5 today), and Housesitter doesn't know the board. A few homes may hear
  of an OS release before it is offered to them.
- Skip a missing or non-plain field. If all three are skipped, the read fails.
- Set `title` to the product name and version, such as
  `Home Assistant Core 2026.12.4`. Set `installed_version`. Use null for
  `published_at` because the file has no dates.
- Build `url` from the checked version using this pattern.
  `https://github.com/home-assistant/<core, supervisor or operating-system>/releases/tag/<version>`.
- When the version in `stable.json` changes, the item is replaced by one with a
  new id, which wakes Muse. If it goes back to the installed version or lower,
  the item closes.
- An `ack` for a replaced item gives `not_found`, as today. Nothing is lost,
  because the new item wakes Muse, who reads every release since the installed
  one.
- After a failed read, compare with the last version read.
- `product` is the product in the id.
- `known_exploited` and `severity` are null. The release alone says nothing
  about security.

### 4.3 ESPHome advisories: `esphome_advisory:<GHSA id>`

Use the HA advisory rules with `product` set to `esphome`. Fill in the
versions, relation and severity, and set `needs_reading` to false.

If no usable save has an ESPHome row, create an item to read for each recent
advisory. If a row appears later, the same item is compared. Even if already
acknowledged, it wakes Muse when it turns out to be `affected`, as §5.4 of the
module spec says for any `unknown` item.

### 4.4 Z-Wave JS advisories: `<project>_advisory:<GHSA id>`

`<project>` is `zwave_js` or `zwave_js_ui`. Create one item to read for each
recent advisory. Skip withdrawn ones. One listed by both projects gives two
items, which Muse combines. Include the severity and set `product` to `zwave_js`. Leave
`fixed_version` null because the advisory uses driver or UI versions.

### 4.5 Releases that mention security: `<project>_release:<tag>`

`<project>` is `esphome`, `zwave_js` or `zwave_js_ui`.

- Skip drafts and prereleases. Require a plain version tag, with or without
  a leading `v`.
- Create an item for a recent release if its name or notes contain the whole
  word "security", "vulnerability" or "vulnerabilities", a CVE id or a GHSA id.
  Ignore case. Leave the notes out of storage and output.
- For ESPHome, there is no item once there is at least one installed row and
  every row is plain, fresh, and at that version or newer. `installed_version` shows the lowest.
- Set `title` to the project name and version. Build `url` as in §4.2.
  `product` is `esphome`, or `zwave_js` for both Z-Wave projects.

"Security" also has an everyday meaning in Z-Wave, as in "security
bootstrapping". Some of these wakes will be false alarms.

## 5. Changed rules

### 5.1 When Muse wakes (§5.4)

| Item | Today | New |
| --- | --- | --- |
| `unknown`, known exploited, any severity | Only if critical | Yes |
| Any new item with `needs_reading` | n/a | Yes |

Keep all other rows. An `unknown` item that isn't exploited and has nothing to
read still doesn't wake Muse.

**Many at once.** At most 50 new items to read start waking Muse in one check,
oldest first. The rest are `listed` and wake on the next checks. This keeps the
result under the size limit.

### 5.2 Life of a new item to read

- **Until `ack`,** keep the item and the facts it shows, and wake Muse every
  24 hours, even after 30 days or when a release leaves its feed.
- **It closes silently** if:
  - the product is no longer watched
  - the installed version catches up (§4.2, §4.5)
  - another item covers it (§4.1)
  - the advisory is withdrawn, the CVE rejected, or a successful read no
    longer has that KEV entry or advisory
  - its facts are more than 400 days old
- **After `ack`,** stop listing the item. Remember the id for 400 days, even if it
  leaves its feed or the product is switched off and on, so it can't wake Muse
  twice. A higher severity doesn't reopen it. Accept `fixed_version` only for
  blog posts.
- If `home_assistant` has no fresh, usable save, or the installed version isn't
  plain, keep `ha_release:` memory and hide those items.
- ESPHome advisories that can be compared follow the existing rules in §5.4 of
  the module spec, not this list.

### 5.3 Beta versions in a range (§5.1)

Two of the 3 ESPHome advisories from December 2026 name a beta, such as
`< 2026.11.0b2`. The current parser gives `unknown` for that range even
with an up-to-date installation.

In an advisory's range or fixed version, accept a plain version plus `b` and
1 to 4 digits. Compare a **plain installed** version using this table.

| Written | Means |
| --- | --- |
| `< Xb2`, `<= Xb2`, `≤ Xb2` | below `X` |
| `> Xb2`, `>= Xb2` | `X` or newer |
| `= Xb2`, or `Xb2` alone | no plain version |
| fixed in `Xb2` | fixed in `X`, shown as `X` |

The final `X` comes after all its betas. In `A to B`,
`A` follows the `>=` row and `B` the `<=` row. An installed beta still gives
`unknown`. The order of checks in §5.1 of the module spec stays the same.

## 6. Output

No field is removed or changes type, so the schema stays `/1`.

| Field | Change |
| --- | --- |
| `data.exploited_only[]` | **New.** String, constant names, sorted. Products watched only through KEV: those of `apple`, `nabu_casa` and `ring` that are on, and `unifi_access`, `unifi_connect`, `unifi_other_devices`, `unifi_protect` and `unifi_talk` with `unifi_wifi` on. |
| `data.not_watched[]` | `ha_phone_apps` always. `apple`, `nabu_casa`, `ring`, `esphome` and `zwave_js` when not watched. `home_assistant` or `unifi` if that module is off. The five UniFi names move to `exploited_only`. |
| `data.items[].product` | Adds `apple`, `esphome`, `ha_other`, `nabu_casa`, `ring`, `unifi_other` and `zwave_js`. |
| `data.items[].id` | Adds the forms in §4. |
| `data.items[].needs_reading` | Also true for the new items to read. |
| `data.items[].url` | Also allows the hosts in §4.1. |
| `data.installed[]` | Adds `esphome` rows. |
| `data.sources[].name` | Adds the names in §2. |

`get` must still read checks saved before this change. A missing
`exploited_only` reads as an empty list.

## 7. State

Save the KEV entries of the vendors in §3, the three stable versions, the new
advisories, and each matching release's tag and date. Drop facts dated more than
400 days ago. For KEV, use the current list regardless of age. §5.2 says how long
an acknowledged id is remembered.

Read current state files with new parts treated as empty. Keep existing
acknowledgements quiet. Older Housesitter versions check for exact keys and
reject the new file with `config_invalid`. After a downgrade, move the file
aside to start again (§6 of the module spec).

## 8. What `SKILL.md` adds

- **A newer HA release:** read the notes of **every** release after the
  installed version, up to the new one. A `.0` release's notes are on the HA
  blog. Tell the owner only if one fixes a security flaw. Otherwise `ack` with
  `no_action`.
- **An exploited flaw with no version:** find the fixed version on the vendor's
  page, tell the owner what to check, and say that Housesitter can't see the
  version.
- **Apple:** check `data.apple_signs` in the latest `versions` results first,
  and treat a missing or stale result as "can't tell" (§3).
- **A `not_found` from `ack`** on an `ha_release:` item means a newer release
  replaced it. Wait for the new item.
- **Z-Wave JS:** the app's changelog says which driver and UI versions it
  contains. Compare those before saying the owner is affected.
- Combine a release, a blog post and an advisory about the same fix in one
  message.
- `exploited_only` is a gap. Say so when asked what is covered.

## 9. How often Muse would wake

The feeds give these counts.

| What | Rate |
| --- | --- |
| New HA Core release | 23 in just under 5 months |
| New HA Supervisor release | 25 in 6 months |
| Exploited Apple flaws | 13 in 2026, on 9 dates |
| Exploited Ubiquiti flaws | 3 in 2026, all on one date |
| ESPHome releases mentioning security | 1 of 57 in a year |
| Z-Wave JS and Z-Wave JS UI releases mentioning security | 8 of 82 in a year |

Expect about 10 wakes a month, nearly all for HA releases. Muse's own
watch, outside Housesitter, already wakes for every stable Core and Supervisor release. Supervisor
usually updates itself, but the versions are read once a day, so its releases
still wake Muse.

**First run today**, with Core, Supervisor and OS current and ESPHome on
2026.12.3: 3 Apple items and up to 4 Z-Wave JS releases, in one wake. With
ESPHome on 2026.11.0, add one advisory and one release.

## 10. Tests

- **Fixtures:** invented entries for every row in §3 and §4, with invented CVE
  and GHSA ids.
- **KEV:** each vendor name, near misses (`Spring`, `Applebee`, `Amazon` without
  "Ring"), every row of the Ubiquiti table, no usable UniFi save, days 30 and 31,
  and a future date.
- **Upgrade:** a fixture in the current state format gains vendor entries on
  the next check and keeps acknowledged items quiet. The current version
  refuses the new file.
- **Releases:** equal, older and newer versions, an installed beta, a stale or
  missing save, a release replaced before and after `ack`, and boards with
  different OS versions.
- **Betas:** every row of §5.3, on both sides of the bound.
- **ESPHome and Z-Wave JS:** each title, no row, each `also_watch` switch,
  drafts, prereleases, odd tags, and "security" inside another word.
- **Life of an item:** 24-hour reminder, `ack`, day 31 without an `ack`, days 400
  and 401, every way to close in §5.2, an entry that leaves and returns after
  `ack`, and a product switched off and on.
- **Changing cover:** a UniFi or ESPHome row that appears after the item, a
  `versions` save that goes missing, an unknown console model, and a CVE record
  that is never reached.
- **Hostile feeds:** the cases in §9 of the module spec for every new source,
  plus link lists with look-alike hosts and versions meant to break a built URL.
- **Limits:** the state file stays under 4 MB with every new source at its cap.
  With 200 new items at once, each result fits its size limit and every item
  wakes Muse within four checks.
- **Old saves:** `get` on a check saved by the current version.
- **Evidence:** a home behind on HA, an exploited Protect flaw, and a quiet home
  where only the new fields appear.

## 11. Order of work

1. Exploited flaws and the beta rule: §4.1, §5.1 and §5.3.
2. HA releases: §4.2.
3. ESPHome and Z-Wave JS: §4.3 to §4.5.

Write hidden tests first, then give each part to Ember under D47. Keep changes
in the module. Use one PR for all three parts unless Jon wants the first sooner.

Keep Muse's own watch running until the new watch goes live and the two
have run side by side for a week.

## 12. Decided by Jon, 2026-12-30

1. **Apple in homes without Apple devices.** Let Muse check for signs (§3).
   This costs about one extra wake a month in such a home. Set
   `also_watch.apple` to false to turn it off.
2. **Supervisor releases.** Include them to match Muse's own watch.
   Supervisor updates itself. Leaving these releases out would nearly halve the
   wakes.
