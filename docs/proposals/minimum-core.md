# Minimum core for Housesitter

Jon approved the direction on 2026-12-21. Move to text-only PR evidence
and replace the dashboard with a plain transparency page. Each PR still
needs his approval. Steps 3 to 6 remain proposals.

## The short version

Keep Housesitter as an on-demand collector for Muse. Keep the UniFi WiFi
module, saved snapshots and paging, Muse's collection and lookup
commands, and all three safety nets. Move fixture-house text diffs into
the required CI run and retire the evidence publisher, automatic PR
comment and screenshots.
Replace the dashboard with a plain page that shows what Housesitter
collected, what Muse received and any collection problems. Keep
`serve` and its service unit. Drop the charts, change view and Muse
note. Muse compares and explains results in chat.

The proposed later cuts cover the installer, the output guard,
certificate fingerprint lookup and the docs.

## Inventory

The baseline is main at `c3df107`, measured on 2026-12-18 on the
eight-core development host with Python 3.9.25. The serial suite ran
3,475 tests in 118.9 s wall time, with 115.6 s of test time. The review
figures count PRs touching an area and lines changed, including fixtures,
across the last 50 merged PRs. The cost measurements group some pieces
together. A shared cost applies to the whole group, and a dash marks a
cost without its own measurement. Rule numbers refer to
[AGENTS.md](../../AGENTS.md#hard-rules).

| Piece | Lines | Tests | CI | Review PRs / lines | What it gives Muse or Jon | Rule or safety net | Verdict |
| --- | ---: | ---: | --- | ---: | --- | --- | --- |
| SDK, registry, config, context | 1,764 | Core | Test jobs | Core | Module contract and a way to add systems | 5, 9 | Keep |
| HTTP client | 968 | Core | Test jobs | Core | Allowed reads, refusal of redirects and ambiguous paths, TLS pin checks | 1, 6, 8 | Keep |
| Secrets reader | 112 | Core | Test jobs | Core | Jon keeps the password in one file | 6 | Keep |
| Envelope, paging, store | 667 | Core | Test jobs | Core | Results fit the SDK's 96 KiB limit. Muse can read more pages and reopen saves | 2, SDK limit | Keep |
| Runner and field policy | 1,324 | Core | Test jobs | Core | Typed, sanitised names and the owner's identifier policy | 8 | Keep |
| CLI, drop-ins, describe | 1,142 plus shared built-ins | Core and built-ins | Test jobs | Core | Muse discovers and calls commands and reads each module's SKILL.md | 3, 5 | Keep |
| Doctor setup checks | Shared built-ins | Built-ins | Test jobs | Core | Jon can check the install and the UniFi account role | — | Keep |
| Doctor certificate probe | Shared built-ins and HTTP | Built-ins | Test jobs | Core | Jon can see the fingerprint to pin | — | Remove, optional |
| CLI output guard | 618 | 39.2 s | Test jobs | 5 / 4,531 | Stray module output stays out of JSON and off standard error | 6, defence in depth | Simplify |
| UniFi WiFi module | 2,554 | 8.2 s | Test jobs | 7 / 40,786 | Muse's WiFi measurements and their interpretation guide | 2 | Keep |
| Dashboard, web, note | 1,092 core + 1,969 web, plus shared built-ins | 9.0 s | Tests and UI evidence | 11 / 33,813 | Jon sees saved WiFi data and changes. Muse can post a note | 3 permits the server | Replace with a transparency page, retire note |
| Installer and service unit | 705 | 3.1 s | Test jobs | 4 / 1,964 | Jon can install in one command | — | Simplify |
| PR evidence | 600 publisher workflow, plus scripts | 19.5 s | 4 m 55 s evidence job, then ~1 m to publish after CI | 18 / 16,639 | Jon sees before and after output and screenshots on the PR | D13 | Simplify to text, remove publisher |
| Hygiene scan | — | 7.1 s | Test jobs and trusted guard scan | 3 / 3,654 | Flags likely secrets and real house data in the repo | 6, 7 | Keep |
| `ci-guard` | — | 0.9 s | ~15 s | 12 / 2,788 with workflows | Protects validation from changes by outside contributors | D16, D31, D32 | Keep |
| Conformance | — | 4.8 s | Test jobs | 2 / 23,007 | Checks each built-in module against the contract | 1, 2, 6, 8, 9 | Keep |
| Docs | 5,205 | — | — | 40 / 7,039 | Setup for Jon and a contract for contributors and Muse | Spec and review | Simplify |

Core tests took 21.3 s and core review touched 16 PRs and 19,120 lines.
The shared built-ins (`describe`, `doctor`, `note`) were 1,002 lines
and their test group took 2.6 s. The dashboard test and fixture group
totalled 27,342 lines, and evidence tests totalled 9,643 lines. Across
the repo, there were 11,251 lines under `src/`, 8,724 under `scripts/`,
1,046 under `.github/`, and 74,067 fixture lines, including 24,172 for
the dashboard.

The CI timings come from PR #74. The Python 3.9 and newest-Python test
jobs took 3 m 48 s and 3 m 02 s. They ran alongside the evidence job,
which set the required CI duration in that run. The comment took about
six minutes from push.

## What stays in the minimum core

Keep the SDK, registry, config, context, HTTP client, secrets reader,
envelope, runner, store and drop-ins. Keep a process-wide output guard
and the CLI commands `invoke`, `list`, `describe`, `doctor`, `dropins`,
`install-commands`, `config-check` and `serve`. Keep the service unit
and use it to run the read-only transparency page. The minimum includes
the doctor setup and role checks. The TLS display cut is optional.

`unifi_wifi` stays the data source. Muse runs `housesitter.unifi_wifi.snapshot`
on demand and can reopen or page saved snapshots with
`housesitter.unifi_wifi.get`. The CLI's `list` lists available commands.

| Hard rule or safety net | What enforces it in the proposed core |
| --- | --- |
| 1. Read-only upstream | `Context` and the core HTTP client's per-module allow-list permit reads and necessary login/logout. Conformance checks recorded calls. |
| 2. Gather measurements | The module spec and output tests pin fields, units and provenance. The runner and envelope carry the results for Muse to interpret. |
| 3. Collect on command | Muse or Jon runs a command through the CLI or a drop-in to collect. `serve` remains the single long-running process. It serves saved information, never contacts upstream, never triggers collection and never writes. |
| 4. Stdlib runtime, Python 3.9 or later | Runtime packaging and the Python 3.9 and newest-Python CI jobs. |
| 5. Independent of the Muse SDK | CLI and generated drop-ins supply the integration. Conformance checks the drop-ins, and the default tests run without the SDK. |
| 6. Keep secrets confined | File-backed secret access through `Context`, in-memory HTTP sessions, the CLI output guard, planted-secret conformance checks and repo hygiene. |
| 7. Keep real house data out of the repo | Invented fixtures, the local hygiene test, and main's trusted scan of PR blobs in `ci-guard`. |
| 8. Treat upstream text as data | Typed module fields and runner policy cap names and strip control characters. Conformance checks declared fields, and review checks their coverage. |
| 9. Isolate modules | The public `housesitter.sdk` API and `Context` define the boundary. Import lint and review check it. |
| `ci-guard` | The required base-side check keeps protected paths, collaborator and same-repository head checks, the symlink ban, and the trusted hygiene scan. |
| Hygiene scan | The local suite and the trusted CI scan check for likely secrets and real-looking house data. |
| Conformance | Required CI runs the built-in modules and a test module against the same contract, including output budgets, drop-ins and HTTP calls. |

## Tracks

- **0. Decisions.** This PR records the direction and the Ember trial.
- **A. Text-only evidence (D48).** Land before C removes the old
  dashboard.
- **B. Paging crash (issue #75).** Land before C changes core to add an
  activity record.
- **C. Transparency page (D49).** Jon reviews the page spec before
  work starts on the code.
- **D. Home Assistant reader (D50).** Its design and spec come in its
  own PR. Jon reviews the spec before coding. The code also waits for
  Ember to pass stage 1. If Ember falls short, Spark at max takes the
  task.

Tracks A through D can run in parallel after track 0, subject to the
dependencies above. Muse runs one task at a time. Steps 3 to 6 wait
until all tracks have merged.

## Implementation steps

Each PR needs Jon's approval. PRs touching protected paths come from
Jon's branch in this repository.

### 1. Move fixture-house evidence to the CI run

**Done in #80 (D48).** Jon deleted the `pr-evidence` branch on
2026-12-22.

Keep the same fake controller, CLI scenarios and before/after text
diffs. Keep the evidence job in required `ci-ok` and write the diffs
to its job summary and an artifact, with PR-run attribution. Remove
`evidence-publish.yml`, the bot comment, the orphan `pr-evidence`
branch, screenshots and their checks, cropping and base-skip logic.
Keep test results in the test-job summaries. Update the review and
GitHub docs with the new location.

- **Order.** Retire the screenshot machinery and the workflow with a
  write token before step 2b removes the old dashboard.
- **Estimated saving.** About 3,500 script lines, 6,100 test lines and
  7 s of serial test time, plus the 600-line publisher workflow.
  Removing browser setup and capture should shorten the evidence job.
  The test jobs still set a floor for CI.
- **Main risk.** Jon loses rendered before/after screenshots and the
  comment. Reviewers open the CI run to find the text diffs.
- **Alternative.** Keep the comment and drop screenshots alone.
- **Decisions.** Supersede the publishing and screenshot parts of D13,
  D21, D33, D34, D35, D38 and D46. Update the publishing descriptions in
  D12 and D16. Keep D37's fixture-house method, D38's exact-SHA fetches,
  readable text diffs and both required checks. See proposed entry A
  (D48).

### 2a. Specify and build the transparency page

Build a plain, read-only page that shows Jon four things.

- What Housesitter collected, when it ran and whether the run worked.
- Which systems Housesitter is configured to reach and that its
  access is read-only.
- What data Muse received, with the saved result available to view.
- Current problems, such as a failed login or stale data.

Showing failed runs will probably need a small activity record from
the collector (issue #40). The spec settles that. The page runs through
`serve`, the one long-running process allowed by hard rule 3. It never
contacts upstream, never triggers collection and never writes.
Hard rule 3 names the dashboard, so its wording changes when the page
is added. That is a hard-rule change: D49 records it, and Jon approves
the exact words. The one-server limit and read-only rules stay.

- **Order.** Write the spec and get Jon's review before building the
  page. Jon tests it on the Pi before step 2b removes the old
  dashboard and note command.
- **Main risk.** The page could show an old success and hide a more
  recent failed run. The spec covers how the page reports run status.
- **Decisions.** Keep D14's rule for the server. See proposed entry B
  (D49).

### 2b. Switch installs to the new page and retire the dashboard

**Done (2026-12-22).** See the [transparency page spec](../TRANSPARENCY.md#server-and-rollout) for the shipped behaviour. The original plan follows.

Keep the `serve` command and its service unit on installs and upgrades.
Remove the old dashboard, including its charts and change view, and
retire `housesitter.note`. Muse compares and explains results in
chat and can still use `get` for saved data.

Remove any installed `housesitter.note.json` drop-in on upgrade.
This needs new code: `install-commands` leaves a stale drop-in in
place with a warning, and doctor only checks for the expected files. Keep saved notes on disk. Existing
`housesitter.dashboard` config must still allow collection.

Update the install and CLI help, wheel packaging, config example,
UniFi's SKILL.md, note evidence scenario, conformance and docs as
needed. Remove tests and fixtures for the retired features. Update
the protected-path list for the files removed.

- **Order.** Keep the old dashboard until the new page works on Jon's
  Pi. Land track A before removing the old dashboard. Make upgrade
  cleanup part of the switch.
- **Estimated saving.** The code, fixture and test savings will be
  smaller than with full removal. They have yet to be measured.
- **Main risk.** An upgrade leaves a stale note command, breaks
  collection with an old config or leaves Jon without a working page.
- **Alternative.** Keep the current dashboard and note command.
- **Decisions.** Update D14, D23 and D25 for the new page and service.
  Retire D17's dashboard design and D44's change view and note.
  Carry forward the identifier policy from D24. See proposed entry B
  (D49).

### 3. Shrink the installer

Limit the installer to the venv, config skeleton, Muse drop-ins and
the read-only serve unit.

- **Order.** Do this after the tracks merge. Step 2b covers upgrades
  from the old dashboard.
- **Estimated saving.** Fewer installer branches to maintain. Line and
  timing savings are unmeasured.
- **Main risk.** Jon may need a manual step for setup tasks the script
  used to handle.
- **Alternative.** Keep the installer at its post-migration scope.
- **Decisions.** Amend D25. See proposed entry C.

### 4. Simplify the process-wide output guard

Keep the guard before registry loading. Route ordinary stdout and
stderr (fds 1 and 2) to `/dev/null` and send CLI output through reserved
streams. Keep the exit seal and the bounded final write, including the
hard exit if Muse stops draining the pipe. Drop the Linux memory-backed
file (memfd), the discarded-byte count and the thread that trims that
file. Use D36's shorter watchdog waits for the remaining timing tests.

- **Order.** This can land on its own after the tracks merge.
  `serve` stays outside the guard.
- **Estimated saving.** About 250 core lines and most of the current
  39 s of output-guard tests.
- **Main risk.** Import-time output or a thread that outlives a timeout
  can corrupt JSON or leak a secret if the guard starts late or stops
  early. Keep process-wide coverage when changing the sink.
- **Alternative.** Keep the current guard and its byte count.
- **Decisions.** Supersede D26's sink and counting design. Narrow D36
  to the watchdog tests that remain. See proposed entry D.

### 5. Make certificate fingerprint lookup manual (optional)

Drop doctor's extra TLS handshake and fingerprint display. Have doctor
print the `openssl` lookup command for Jon to run. Keep TLS pin
enforcement and the UniFi account role check.

- **Order.** Do it separately so the optional setup change can be
  reviewed and approved on its own.
- **Estimated saving.** A small code and test reduction. It removes
  the only outbound socket that bypasses the HTTP client request path.
- **Main risk.** Jon has one more manual step to find the fingerprint.
- **Alternative.** Keep the built-in probe and display.
- **Decisions.** Supersede the certificate part of D43. See proposed
  entry E.

### 6. Consolidate the docs

Shorten the roughly 450-line evidence section in REVIEW.md in step 1.
Document the transparency page and its service in step 2. Remove the
old dashboard instructions and update their references in step 2b.
Use a final docs PR to consolidate ARCHITECTURE.md and any remaining
duplication once the tracks and earlier approved changes have landed.
Codex writes and Claude checks the technical claims.

- **Order.** Update changed behaviour in the owning PR. Consolidate the
  remaining explanation once the approved cuts have landed.
- **Estimated saving.** A smaller set of setup and review instructions.
  The line savings are unmeasured.
- **Main risk.** Stale setup or review instructions mislead Jon or Muse.
- **Alternative.** Keep the current doc structure with only the needed
  edits in the owning PRs.
- **Decisions.** Apply the approved entries above. No separate decision
  is needed for prose consolidation.

## Expected end state (estimate)

| Measure | Baseline | Working estimate |
| --- | --- | --- |
| Source under `src/` | 11,251 lines | Smaller reduction than with full dashboard removal, unmeasured |
| Serial test wall time | 118.9 s | Smaller reduction than with full dashboard removal, unmeasured |
| Required CI duration | 4 m 55 s on PR #74 | About 4 min, close to the current Python 3.9 test job |
| Time from push to bot comment | About 6 min on PR #74 | Evidence available in the CI run |
| Workflows | Three, one with a write token | Two, both read-only |
| Active decisions | Current log | Fewer retirements with the server and service in use. Final count depends on which entries the follow-up PRs supersede. |

These are planning estimates from the baseline. The full test matrix,
required `ci-ok` and `ci-guard`, trusted hygiene scan and conformance
suite stay in the plan. Jon can view saved results and collection
status in the transparency page. Muse handles comparisons and
explanations in chat.

## Proposed decision entries

### Proposed entry A (D48). Keep text evidence in required CI

- **Decision:** Keep fixture-house CLI diffs in the `ci-ok` run's job
  summary and artifact as PR-produced evidence. Retire screenshots,
  the publishing workflow, the PR comment and its results line, and
  the `pr-evidence` branch. Keep the test-job summaries.
- **Why:** Jon can review command output changes with no write-token
  workflow to maintain.
- **Rejected:** Keep the comment and drop screenshots alone. That
  retains the publisher and its write token.
- **Status:** Direction approved on 2026-12-21. The PR needs Jon's
  approval.

### Proposed entry B (D49). Replace the dashboard and retire notes

**Historical proposal.** D49 was implemented in steps 2a and 2b.

- **Decision:** Replace the dashboard with a plain page that shows
  collections, their status, configured read-only access, the saved
  results Muse received and current problems. Keep `serve` and its
  service unit under hard rule 3. The server never contacts upstream,
  triggers collection or writes. Jon reviews the spec, then tests the
  page on the Pi. Once it works, retire the old dashboard, charts,
  change view and note command. Remove the stale note drop-in on
  upgrade. Keep saved notes and let collection run with old config.
  Reword hard rule 3 in AGENTS.md to name the page in place of the
  dashboard, with Jon's explicit approval of the new words.
- **Why:** Jon can see what Housesitter has done and what Muse was
  given. Muse can open saved snapshots through `get` and compare and
  explain results in chat.
- **Rejected:** Keep the old dashboard and note command. That keeps
  the charts, comparison view and note handling. Removing the web
  page entirely would take away Jon's view of collection and results.
- **Status:** Direction approved on 2026-12-21. The spec and each PR
  need Jon's approval.

### Proposed entry C. Limit installer scope

- **Decision:** After the page and upgrade changes land, limit the
  installer to the venv, config skeleton, Muse drop-ins and the
  read-only serve unit.
- **Why:** These are the setup pieces the collector needs.
- **Rejected:** Keep the broader post-migration installer.
- **Status:** Proposed, pending Jon

### Proposed entry D. Simplify the CLI output guard

- **Decision:** Keep process-wide output suppression, reserved CLI
  streams, the exit seal and the delivery watchdog. Use `/dev/null` as
  the sink. Retire byte counting and trimming. Keep shortened
  watchdog waits for the remaining timing tests.
- **Why:** Import-time output and late worker threads still need
  suppression. A discard-only sink needs fewer moving parts.
- **Rejected:** Keep the memfd sink and byte count. Also reject a
  handler-only redirect because it leaves output paths uncovered.
- **Status:** Proposed, pending Jon

### Proposed entry E. Move fingerprint lookup out of doctor

- **Decision:** Keep doctor's UniFi role check and normal TLS pin
  enforcement. Replace the certificate probe and display with an
  `openssl` command for Jon to run when he needs the fingerprint.
- **Why:** Routine setup checks can stay on the HTTP client request
  path and omit the extra handshake.
- **Rejected:** Keep the fingerprint display with its extra handshake.
- **Status:** Proposed, pending Jon
