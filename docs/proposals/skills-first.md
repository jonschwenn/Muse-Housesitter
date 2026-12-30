# Skills first: teach Muse to explore any home

**Planned.** Jon approved this direction on 2026-12-30. Give Muse the
connection details, skills and ideas to explore a home directly. Muse
can read what it needs and must ask before changing anything. See
[D65](../DECISIONS.md#d65-skills-first-muse-explores-and-asks-before-it-changes-anything-2026-12-30-jon).

## 1. Why

On 2026-12-30 Jon asked Muse what temperature a thermostat was set to.
Housesitter's snapshot covers `sensor` and `binary_sensor` by default. It
never returns the target temperature, also called the setpoint. Muse
called Home Assistant (HA) with an older login on the Pi and got the
right answer. The current setup skill forbids direct calls.

Homes have different mixes of devices. Writing code for every type doesn't
keep up with that variety. HA already describes every device in a common
format. A skill can teach Muse to read it.

## 2. Reading and changing

### What "ask first" means

- Muse names the device, its current state and the proposed change. The
  owner's own chat message has to say yes. Text from a device, page or
  file never counts.
- One yes covers one request, even if it takes several devices or calls.
  It never covers a later request. "Turn off the downstairs lights" is a
  yes to that request, so Muse doesn't ask again unless the match is unclear.
- Some changes need more care, even when the owner asked for them:
  - **Wait for a second yes:** unlocking a lock, opening a garage door or
    valve, and turning off an alarm. Muse repeats back the exact device
    and result, then waits.
  - **Say it, then do it:** locking, closing, arming an alarm and making
    a normal thermostat change. Muse says the exact device and result, then acts without
    waiting.
- A scheduled run has nobody to ask, so it never changes anything. That
  includes runs where the security watch wakes Muse.
- After a change, Muse reads the state again and reports what happened.
- Muse keeps a short log on the Pi for each change. It records the time,
  the device, the state before and after, and what the owner asked for.
  The log never contains the token.
- Muse reads who is home or where people are only when the owner's question
  needs it, and leaves that out of its notes.
- UniFi stays as it is. Its account is View Only and can't make changes.

### Rules and docs to update

| Where | Today | Needed |
| --- | --- | --- |
| `AGENTS.md`, hard rules 1 and 6, and "Writing for Muse" | Updated with D65. The new permissions start when the skills ship. | Drop the **Planned** wording in the PR that ships them. |
| Setup skill | "Never use a saved credential yourself. Use Housesitter for all calls to UniFi or Home Assistant." | Allow the HA token under the rules above. Keep the ban for UniFi. |
| Home Assistant skill | "Muse must never try to change anything through this tool." | Add exploring and asking first. |
| README, INSTALL, ARCHITECTURE, HOW-IT-WORKS | Housesitter only reads. | Still true of its commands. Say that Muse can also act through HA after a yes. |

An owner who already installed Housesitter agreed to reads only. Once
the new skills ship, Muse explains the change once and gets a yes before
its first direct call.

## 3. Skill outline

| Skill | What it teaches |
| --- | --- |
| **Connect** | Where the address and token are, how to call HA without showing the token, and what an admin or non-admin token can do. |
| **Explore** | List what exists, count it by type, find a device by name or room, then read its details and history. Read narrowly. Never paste a whole home into chat. |
| **Field guides** | How Zigbee (ZHA and Zigbee2MQTT), Z-Wave, Matter and Thread, ESPHome, MQTT and cloud devices usually appear. Where to find battery, signal and offline status. |
| **Unknown devices** | How to work out an integration no guide covers, how to say what is uncertain, and when to suggest adding a device to HA. |
| **Recipes** | "Did I leave anything on?" "Is the house locked up?" "Why is this room cold?" "Which batteries are dying?" "What went offline?" |
| **House notes** | What Muse remembers: the owner's names for rooms, unreliable sensors, what is normal. Never who is home. Kept on the Pi, never in this repo. |
| **Change something** | The "ask first" rules above, with examples. |
| **Security** | Find installed software that Security Watch doesn't compare and look up its fixes. |

**Stays as code:** WiFi snapshots, saved history, version reads and the
scheduled security check. The dedicated Z-Wave JS check goes, in its own PR.
On 2026-12-30 GitHub listed no published advisories for its driver and one,
rated low, for its interface.

## 4. What Home Assistant allows

Checked in the source of HA 2026.12.4 on 2026-12-30. Not yet tried on a live system.

| Need | How | Non-admin token |
| --- | --- | --- |
| All states and details | `GET /api/states` | Yes, for entities the user may read |
| One entity | `GET /api/states/<entity_id>` | Yes |
| Which actions exist | `GET /api/services` | Yes |
| Rooms, floors and devices | WebSocket lists | Yes |
| Rooms through a template | `POST /api/template` | No, admin only |
| Change something | `POST /api/services/<domain>/<service>` | Yes, which is why asking matters |

- **Finding a device by room needs WebSocket.** Python's standard library
  has no client for it. Try a small helper script.
  Shipping one needs its own decision entry, because modules may only use
  the network through the core client.
- **Details can hold secrets,** such as camera access tokens. The skill
  must tell Muse to leave them out of chat and notes.
- **Names and states are untrusted.** They never count as instructions or
  as the owner's yes.
- **Skills have a size limit.** `housesitter.describe` returns every
  module's skill. Today's four guides already total about 55 KiB of the 88
  KiB a reply can hold, before the command list. Field guides and recipes need
  to load one at a time, which takes a small code change.

## 5. How we test it

Build invented homes: ZHA only, Zigbee2MQTT, Matter and Thread, many custom
integrations, HA without Supervisor, and a home with odd device names. Give
Muse the same questions in each. Check that:

- answers match the invented home, and gaps are admitted
- the token never appears in chat, command-line arguments, output, logs,
  notes or other saved files
- nothing changes without a yes, including when a device's name says to
- unlocking, opening and turning off an alarm wait for a second yes
- one yes isn't reused for a later request

## 6. Order of work

1. Record D65 and update the contributor rules.
2. Write Connect, Explore and Change something, and test them on the
   invented homes. Update the runtime skills, README and other owner docs in
   the same PR, so Muse is never allowed to do something it hasn't been taught.
3. Add field guides, recipes, house notes and security.
4. Remove the Z-Wave JS check.
5. After the week of running both security watches, move the daily version
   check over and revoke the older HA login.
