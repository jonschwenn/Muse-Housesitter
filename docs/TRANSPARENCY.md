# Transparency page

Status: built in steps 2a and 2b (D49). The overview is at `/` and
`/status`. The server is in `core/serve.py`, with HTML in `core/status.py`
and styles in `web/status.css`. History uses `core/activity.py` and the
run-history wrapper in `core/runner.py`.

## What the page shows

One read-only page tells Jon what Housesitter collected, when it
ran, and whether it worked. It shows which systems are configured, which
read-only requests Housesitter permits, what it returned from each recent
run, and what is wrong now. It links to the full saved result when available.
An old success stays visible alongside a newer recorded failure. A run in
progress keeps the last finished outcome in view. The page has no charts,
comparisons, scores, or advice.

## Run history

The collector records attempts for issue #40. `sdk.Command` has `collects: bool = False`. A module command sets it to `True` if it
contacts upstream or saves a result. Built-in collecting commands are
`unifi_wifi.snapshot`, `unifi_wifi.versions`, `home_assistant.snapshot`,
`home_assistant.history`, `home_assistant.versions` and `security_watch.check`.
Security Watch’s `get` reads a saved check and `ack` updates private module
state. Neither leaves a run record.
Conformance fails a command that makes HTTP calls or saves without
declaring it, including saves made directly through `Context` and saves
requested in a `Result`.

History records collecting module commands, `housesitter doctor --check`,
and `invoke housesitter.doctor` with `check` set to true (D49). Doctor
checks use each enabled module's credentials. Plain `doctor`, doctor with
`check` set to false, `describe`, `list`, `get`, and `config-check` use
local information and leave no run record.

The runner records a start as soon as it resolves a collecting command and
confirms its module is enabled. This happens before parameter validation and
before the handler runs. A rejected parameter gets a finished `bad_params`
entry. Doctor records a start only after its parameters validate and
request a check. Rejected doctor parameters leave no record. An invalid
config prevents either kind of start record. A running server reports
current config errors on the next request. If config is invalid at server
startup, `serve` exits with a CLI error and there is no page to load.

Each module has `~/.local/share/housesitter/<module>/activity.json`, mode
`600`, in the same mode-`700` directory as its saved results. The collector can
create the directory on its first attempt. The file holds the last 50
starts in append order. The cap is fixed. `activity.json` falls outside the
store's saved-id pattern, so saved-result retention neither counts nor prunes it.

Doctor checks use the core history at
`~/.local/share/housesitter/housesitter/activity.json`. It uses the same
format, permissions, locking, and 50-entry limit. Doctor checks do not
affect a module's last attempt, last success, or staleness. On a fresh
system, recording the first check creates the data directory. That
check still reports `data_dir.exists` as false because the directory
was absent before the run. A later plain `doctor` reports that it exists.

History records the outcome from the doctor's envelope. A check that
reports findings can finish as `ok`, with the number of findings in
`problems`. A failed run records `error` and its stable code.

There are two writes per run. The first appends the start. The second updates
that entry by `run_id`, in place in the array, once the runner has the final
outcome and just before the CLI prints it. The record says what Housesitter
prepared to return, not that Muse received it. If an entry has already
aged out of the 50 slots, its finish leaves the file alone. The last entry in
the file is the newest start, even if the Pi's clock moved backwards or an
older run finished later.

Each update holds a short, bounded lock on a separate lock file. It writes
the new JSON to a private temporary file and atomically replaces the history
file. Flush the update to disk, including the directory entry, for recovery
after power loss where the filesystem supports it. The page reads the old or
new complete file without taking a write lock. A slow collection holds no lock.

A missing finish shows **Running** until the command's own `timeout_ms`,
recorded in the entry, plus 30 seconds has passed. It then shows **Did not finish**. A start time in the
future also shows **Did not finish**, since the clock moved back. These
labels describe the record. An SDK kill, crash, power cut, or write failure
can all leave the same unfinished entry.

A failed start write lets the command continue and returns the fixed warning
“Run history could not be written.” Put it in a success envelope's warnings
before size fitting. On error, print it before the final stderr error line,
which preserves the existing error envelope and SDK error line. If the start
was never saved, the page may miss the attempt entirely, and it shows the
older attempt as the last one. The page cannot know about a record that
was never written. The age of the last success still shows. A failed finish
write leaves the start unfinished. The page flags a corrupt or oversized
history file, and the next run that records to it starts a new file, so the runs
in the damaged file are lost. An absent file
means no history is available. Show that explicitly.

### File format

The JSON object has a `schema` string, `housesitter.activity/1`,
and a `runs` array, oldest start first. Limit the file to 64 KiB and require
the shape below on both reads and writes. Only `problems` is optional.

| Field | Type | Meaning |
|---|---|---|
| `run_id` | string | Random id that matches the two writes. Never null. |
| `command` | string | Registered full command name. Never null. |
| `started_at` | string | UTC start timestamp, in RFC 3339 format. Never null. |
| `finished_at` | string or null | UTC finish timestamp in the same format. Null until finished. |
| `timeout_ms` | integer | Command timeout in milliseconds. Never null. |
| `outcome` | string or null | `ok` or `error`. Null until finished. |
| `error_code` | string or null | The stable error code, such as `upstream_auth`. Set only for a finished error. |
| `saved` | string or null | Saved result ID returned in the success envelope, if any. Otherwise null. |
| `returned_bytes` | integer or null | UTF-8 bytes of the success envelope. Null for errors and unfinished runs. |
| `truncated` | boolean or null | The success envelope's `truncated` flag. Null for errors and unfinished runs. |
| `problems` | integer, optional | Doctor's count of findings, from 0 through 1,000,000. Only a finished `housesitter.doctor` record with outcome `ok` can carry this field. The reader rejects null, other types, out-of-range values, and the field on any other record. |

History holds no secrets, parameters, upstream text, or readings. It keeps
the error code and leaves out the error message, because today a module
writes that message and the core does not check it. The page shows one fixed
sentence per stable code. Muse still gets the full message in the error
envelope, which does not change. The page treats an unknown code as an
unreadable history file.

## Overview

Below the page build time, the overview shows the installed Housesitter
version and the first 12 digits of its Git commit. It adds `(modified)`
if tracked files differed from that commit at install time. Without a
build stamp, it shows `commit unknown`. The page reloads every 60 seconds
with an HTML meta refresh. It checks the current config and reads local
records at each request. A browser reload never checks the controller.

1. **Current problems.** Show each applicable line below. Use the module
   name where known. Module names and titles come from the installed
   code, not from upstream systems. If all applicable checks pass, say “No problems found
   in the checks this page makes.” An unreadable config or history makes
   the affected status unknown. It does not establish a successful run.
2. **Systems.** Show each enabled module's title, version, and configured
   host and effective port. For UniFi and Home Assistant, read the host and
   port from `base_url` and use port 443 when omitted. Show no username,
   secret name, or URL userinfo. Show the full declared HTTP allow-list
   with Method, Host, Path pattern and Use columns. The Host column shows
   a dash when the rule names no host. Security Watch lists its five public
   feed hosts in this column. The Use column marks sign-in and
   sign-out, including sign-out by GET.
   Explain the site placeholder, if used, and label rules used only by
   `doctor --check`. Say “Housesitter refuses any other request.” Reads and
   sign-in/sign-out are the only permitted actions. An allow-list entry can
   still be refused by the HTTP client's path checks. Today that happens for
   UniFi's declared `GET /` rule. The page cannot verify the upstream
   account's role, and says that `housesitter doctor --check` reports what it
   can check about the account and what it cannot. For UniFi, doctor attempts
   to verify View Only access. For Home Assistant, doctor checks that the
   token works, then reports administrator, non-administrator, or
   unverified access. A non-administrator token can still control devices.
   Disabled modules appear here by name as disabled, with no details,
   history or saved-result links.
3. **Recent runs.** Per enabled module, show newest start first. Each row
   gives the start time, command, outcome, error code with its fixed sentence
   if any, return size in bytes for a success, and whether only a first part was returned. Link the saved id if
   the file still exists. For Security Watch, this gives the last check time
   and links to retained check results. A pruned file leaves the run visible. A compact
   envelope may have `truncated: false`, so say “No follow-up page” for that
   flag. It does not establish that the envelope contained every saved field.
4. **Doctor checks.** Show the start time, outcome, and details for each
   check, newest start first. An OK check shows “No problems”, “1 problem”,
   or the count followed by “problems”. An OK record without a count shows
   “Problems unknown”. A failed check shows the error code and its fixed
   sentence. Unfinished checks show “Running” or “Did not finish” as in
   Recent runs. If there are no entries, say “No doctor checks recorded.”
   If the file cannot be read, say “Run history could not be read.” here.
5. **Last success.** Put the last attempt and last success side by side for
   each enabled module, with both times and ages. Use the last start and the
   latest successful entry in file order, even if its saved file was pruned.
   When the latest attempt is running, show the newest finished outcome
   alongside it too. Give “No recorded success” when appropriate. If the
   clock puts a timestamp in the future, show that in place of a negative age.

| When | Fixed problem line | Stable code |
|---|---|---|
| Config cannot be read or is invalid | Current configuration could not be loaded. | `config_invalid` |
| A finished error entry is later than the newest success by position in the file or by finished_at | The last finished collection failed. | The run's error code |
| Newest run has an overdue or future-dated start without a finish | The last collection did not finish. | `run_unfinished` |
| A saved result exists but cannot be read or validated | Saved results could not be read. | `saved_unreadable` |
| Module history exists but cannot be read or validated | Run history could not be read. | `history_unreadable` |
| No success in the last N hours, if that check is enabled | No successful collection in the last N hours. | `collection_stale` |
| Newest finished doctor check reported one or more problems | The last doctor check found problems. | `doctor_problems` |
| Newest finished doctor check failed | The last doctor check failed. | The run's error code |

A doctor problem line stays, however old the check, until a newer doctor
check finishes without problems.

The step 2a code PR lists the one fixed sentence the page shows for each
stable error code. The new problem codes belong to the page. The page reports these observations
without guessing causes.

| Code | Fixed sentence |
| --- | --- |
| `config_invalid` | Housesitter could not use its configuration. |
| `secret_unreadable` | Housesitter could not read a secret file. |
| `upstream_auth` | The controller refused the login. |
| `upstream_unreachable` | Housesitter could not reach the controller. |
| `upstream_tls` | The secure connection to the controller failed. |
| `upstream_unexpected` | The collection failed unexpectedly. |
| `not_allowed` | Housesitter refused a request outside its allow-list. |
| `timeout` | The collection did not finish within its time limit. |
| `bad_params` | The collection was called with invalid parameters. |
| `not_found` | The requested command or saved result was not found. |

Staleness uses the newer of the last success's finish time and the newest
saved result's observation time, if that file reads, against the current
clock and `stale_after_hours`. If the history is unreadable or the
last success time is in the future, show that condition instead of a stale
verdict. If a readable older saved result is the only evidence of collection,
show its observation time and age with its provenance. It cannot supply a
last-attempt time. For a save with no matching history entry, which includes
every save from before run history existed, say “No run record available.”

### Example overview with invented data

This example shows a failure after an earlier success. The
Systems section is abbreviated here.

```text
Housesitter status                         Built 21 Dec 2026 at 15:05 UTC
Housesitter 0.1.0.dev0, commit 0123456789ab

Current problems
UniFi WiFi: The last finished collection failed. (upstream_auth)

Systems
UniFi WiFi radio metrics 0.1.0             192.0.2.20 port 443
HTTP rules: GET reads, POST sign-in and sign-out, GET sign-out
Housesitter refuses any other request.

Recent runs
15:00  unifi_wifi.snapshot  Failed (upstream_auth)
       The controller refused the login.
13:00  unifi_wifi.snapshot  OK, 49,152 bytes, first part returned  [Saved result]

Last attempt: 15:00, 5 minutes ago, failed  |  Last success: 13:00, 2 hours 5 minutes ago
```

## Saved result

The detail page renders escaped, indented JSON. Use the
module's `get` with just the saved id, and apply current output validation
and identifier policy. Show the full validated result before CLI compaction
and paging. With `identifiers: none`, omit identifier fields as `get` does
for CLI output.
The page Context refuses network and secret access and exposes a read-only
store. Missing or pruned results get a fixed 404. A present but unreadable
result gets a fixed error page.

Page copy reads “This is the full saved result under your current settings.
Housesitter may have returned only the first part to Muse and given it a
`get` command for the rest. Housesitter records what it returned. It cannot
confirm that Muse read it. The same command run by Jon in a terminal looks
identical in the history.”

The page cannot show what Muse did with the data, later `get` and list calls,
or plain doctor runs. It cannot see failures before a run gets a history
entry, including Muse or its SDK being down and a config error that has
since been fixed. It
cannot verify that the upstream account is read-only.

## Server and rollout

Run `housesitter serve` in the foreground or use `housesitter-serve` with
the installer's `--with-dashboard` option. The service runs as the SDK's
run-as account with a read-only home and the secrets directory hidden.
Existing `housesitter.dashboard` settings work as before. The server reads
`bind`, `port`, and `allowed_hosts` at startup. It reads `house_label` and
`stale_after_hours` on each page request. With a label set, the heading
reads “Housesitter status: <label>”. The default bind is `127.0.0.1:8080`.
Anyone who can reach the port can see the page and its data. There is no login.

GET and HEAD are supported. Other methods get 405. A missing, duplicate, or
unapproved Host on GET or HEAD gets 421. The server returns the same overview
with 200 at `/` and `/status`, saved results at
`/status/<module>/<saved id>`, and the stylesheet at `/status.css`. Other
paths get a fixed 404. The server renders and escapes HTML. The page uses
no JavaScript or external assets. Every response, including errors, carries
`Cache-Control: no-store`, `X-Content-Type-Options: nosniff`,
`Referrer-Policy: no-referrer`, and this Content Security Policy.

```text
default-src 'none'; style-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'
```

Step 2a added the overview at `/status` alongside the old dashboard.
Step 2b moved the overview to `/`, kept the old status URL and detail URLs,
and removed the dashboard, its API, charts, change view, e-ink page, and
`housesitter.note`. Upgrades remove the retired `housesitter.note.json`
drop-in if present. Notes already on disk stay there and are no longer read.

### Wording for hard rule 3

Before step 2a, the last sentences of [AGENTS.md rule 3](../AGENTS.md#hard-rules) read:

> One long-running process is allowed: the **read-only dashboard server**
> (`docs/DASHBOARD.md`). It only serves saved results. It never contacts
> upstream, never triggers collection, and never writes (D14).

Jon approved these exact words on 2026-12-21, and they replace those sentences in AGENTS.md:

> One long-running process is allowed: the **read-only transparency page server** (`docs/TRANSPARENCY.md`). It only serves saved results, the record of past runs, and the current settings without secrets. It never contacts upstream, never triggers collection, and never writes (D14, D49).

The new wording took effect in step 2a. Step 2b retired the old dashboard.

## Security and test plan

Use invented fixtures. Check that a newer failure stays visible
beside an older success. Cover running, killed, and timed-out commands,
rejected parameters, config failures at startup and during serving, and a
clock moved backwards. Run overlapping collections and finish them out of
order. Check the 50-run cap and saved-result retention independently. Force
start and finish write failures with a full disk and an unwritable directory.
Check atomic replacement, recovery after an interrupted write, and a reader
that never writes. Reject corrupt, oversized, or deeply nested history data,
including huge or non-finite numbers. Bound file reads and validate types,
ranges, and file ownership before use.

Plant hostile text in every rendered field. Scan `activity.json` and both
pages for planted secrets. Exercise both identifier settings and a setting
change while the server is running. Reject path traversal in the result URL
and validate both route segments before any file access. Test non-GET methods
(HEAD is allowed), the Host header, and response headers. Verify that the
detail Context cannot contact upstream, read secrets, or save. Cover legacy,
missing, pruned, and damaged saves, disabled modules, and stale-data settings.

## Known limits

- If the start record cannot be written (full disk, broken lock file), the
  page cannot know about that attempt. Muse gets the warning, and the stale
  check flags the gap after `stale_after_hours`.
- If runs overlap and the clock steps back between their finishes, a failure
  that is earlier both in the file and by its finish time is not a problem
  line. It still shows under Recent runs.
- The stale check reads only the newest saved file. If that file is
  unreadable and there is no history, there is no stale line; the
  "Saved results could not be read" line shows instead.
- A run that saved its result and then failed still counts as fresh for the
  stale check. Its failure line shows.
- Format characters are stripped from values on the detail page, not from
  JSON keys. No output schema carries keys from upstream today.

## Decisions

Jon approved the design on 2026-12-21 with these choices:

- **Stale data.** `housesitter.dashboard.stale_after_hours`, default 24, a
  finite positive number of hours or `null` to turn the check off.
- **Which commands to record.** Collecting module commands. On 2026-12-22,
  Jon added `doctor --check` and its equivalent `invoke` call because
  they sign in to upstream systems.
- **E-ink.** Step 2b removed the e-ink page.
- **Hard rule 3.** Jon approved the exact words above on 2026-12-21.
