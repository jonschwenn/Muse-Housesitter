# Review gates

A change is **done** only after it passes every required gate below, in order.
Record the result of each gate in the PR description, with one line per
finding: `fixed`, `won't fix: <reason>`, or `not a problem: <reason>`.
Gates 2–4 are adversarial. The reviewer's job is to find what is wrong, not
to confirm that the author is right.

| # | Gate | Who | Required for |
|---|------|-----|--------------|
| 1 | Automated checks | CI | every change |
| 2 | Independent agent review | a fresh agent from a model family other than the author's | every change to code |
| 3 | Threat and privacy review | a fresh agent from a model family other than the author's, or Jon | new module; any change to http allow-lists, secrets, identifiers, envelope, storage, drop-ins, or install |
| 4 | Spec-vs-code review | a fresh agent from a model family other than the author's | every change that touches code or docs |
| — | Deep red-team review | a fresh agent from another model family | optional; considered for the changes listed in its section |
| 5 | Human sign-off | Jon | every merge to `main` |

## Evidence: before and after (every PR)

Open the PR's **CI** run and read the `evidence` job summary. The
`evidence` artifact contains the same report (`evidence.md`) and
`results.json`, with the full rendered before and after text for every
scenario. The artifact is kept for 30 days. The job reports "No output
change" when all scenarios are unchanged.

The report opens with the event's base and head SHAs and says that the
PR's own code produced it in its own CI run. Treat it as author-attested.
A PR controls its evidence. The required
[`ci-guard` check](#ci-guard-and-the-protected-suites) protects the testing mechanism.

The read-only [`evidence` job](../.github/workflows/ci.yml) runs on every
PR. It checks out the PR merge commit as the head tree, fetches the event's
exact base and head commits by SHA at depth 1, and adds a base worktree
(D38). [`scripts/pr_evidence.py`](../scripts/pr_evidence.py) runs the
scenarios on both trees. A report build failure fails `evidence` and
`ci-ok`. So does a scenario whose head exit differs from its `"expect_exit"`
(default 0). The report is still written, shown and uploaded, and names the
scenario at the top (D63).

The table shows each scenario's status (including new and removed),
exit codes and raw stdout size as the Muse SDK measures it. For a stepped
scenario, the size is the largest single call. Changed scenarios show a
diff with collapsible full copies when space allows. Command output is
fenced and scenario labels use code spans. Diffs break long JSON text at
`\n` escapes (D46).

GitHub limits a step summary to 1 MiB. The report fits within 1,000,000
bytes. It drops full before and after copies from the largest sections
first, keeping their diffs. If needed, it then drops whole scenario
sections from the end. The omission notice points to `results.json` in the
artifact.
If the header and summary table alone exceed the cap, the job fails without
a report and still uploads `results.json` after that file passes the scan below.

Before writing either file, the builder scans the structured results
(rendered before and after text, skip reasons, IDs, titles, commands and
metadata) and the rendered report for an exact, case-sensitive match of
`PLANTED-SECRET`, which every planted test value contains, including the
invented password and hostile fixture values.
A match from either tree makes the builder exit with status 2 without
writing `evidence.md` or `results.json`, and the job fails.
The error lists every match location (scenario, side and field) while
keeping the matched values out of the message.
This catches leaks from older base code when it runs the head's scenarios,
and a clean scan leaves the output unchanged.

### The fixture house

- [`tests/evidence/scenarios.json`](../tests/evidence/scenarios.json)
  covers `describe`, `doctor`, other CLI calls, and UniFi snapshots with
  typical, empty and missing-config setups. It also covers rejected login,
  a wrong certificate fingerprint, large-snapshot paging, and a snapshot
  followed by `get` of its saved ID using the empty fixtures.
- For a scenario with `"fake"`, both trees run the real CLI against the
  head tree's [fake controller](../scripts/fake_unifi.py) and
  [invented fixtures](../tests/fixtures/unifi_wifi/). The fake listens on
  loopback with an OS-assigned port. Options are `fixture_set` (`typical`,
  `empty` or `large`), `reject_login` (401), `bad_fingerprint` (pin a
  wrong fingerprint) and `admin_role` (make the account report as an admin).
- A scenario with `"fake": {"module": "security_watch", "fixture_set":
  NAME}` instead runs every step through the head tree's
  [fake feeds](../scripts/fake_feeds.py), which answers the module's fixed
  public hosts from `tests/fixtures/security_watch/evidence/NAME.json`
  without touching the network. No certificate or server starts. The
  builder writes the config and one `versions` save per listed module
  into the scenario's fresh HOME first. A scenario touching
  security_watch without this block fails the run.
- Each side gets a fresh `HOME` and the SDK's minimal drop-in environment,
  plus `PYTHONPATH` and `PYTHONDONTWRITEBYTECODE`. Fake scenarios create a
  config and an invented `unifi_password` file. A test checks that the
  password stays out of output and `results.json`. This guards against
  accidentally finding real setup files. PR code can read absolute paths.
- The evidence run makes one throwaway certificate with `openssl`. A
  missing tool or a fake that cannot start is shown as a skip naming the
  side and reason. With `HOUSESITTER_REQUIRE_TEST_TOOLS=1`, as in CI, any
  such skip fails the run.
- Scenario IDs are unique and use letters, digits, `_`, `.` and `-`, up to
  64 characters. Titles are one line of at most 200. Anything else fails
  the run.
- In a fake scenario, `"steps"` shares one home across CLI calls.
  `$saved_id(N)`, `$more_command(N)` and `$more_params(N)` replay values
  from an earlier envelope, counting from zero. The report shows each
  step under its own header and joins the commands with `&&`.
- `"render": "data-counts"` changes lists anywhere inside `data` to
  `"<N items>"`. Scalars, objects and fields outside `data` stay visible,
  including paging, warnings and source. Each step labels the projection.
  Only the large scenario uses it. Per-record changes can leave its counts
  unchanged. The typical, empty and `get` scenarios compare records in full.
  The default is `"full"`. Unknown modes fail.
- Volatile values become `<volatile>`. The scenario list specifies keys
  such as `collected_at` and `saved` at any depth and paths such as
  `more.params.id` at the envelope root. The doctor TLS port and fingerprint also vary by run. AP and client IDs stay visible. Exact-string blanking of IDs and
  timestamps applies only to echoed step commands. Stderr stays verbatim.

### Rules

- **Fixture data only.** Use invented data for all evidence, including any
  screenshots. The script refuses to run if `HOUSESITTER_LIVE` or
  `HOUSESITTER_CONFIG` is set, or if `~/.config/housesitter/config.json`
  exists.
- A new module or command adds its scenarios in the same PR. Evidence
  tests check that every scenario runs. Conformance requires a scenario
  for every command in the installed built-in registry. The test-only
  demo and third-party entry points are excluded.
- Explain every changed scenario in the PR. An unexpected change counts
  as a gate 2 finding.
- If the PR changes a page Housesitter serves, say how you checked it.
  Jon checks the page on the Pi. CI renders no pages.
- If a change affects how Muse uses a command, you can add a screenshot
  of a fixture-house Muse chat under "Muse view" in the PR template.

## CI guard and the protected suites

The `main` ruleset also requires `ci-guard`
(`.github/workflows/ci-guard.yml`, D16): on `pull_request_target` from
the base commit, it lists the PR's changed files through the API and fails
when the PR touches a protected path unless its head branch is in this
repository and its author has admin, maintain, or write permission.
Fork PRs touching protected paths always fail; a maintainer must recreate
the change on a branch here (D32).

### Trusted hygiene scan (D31)

The same job runs the base commit's
`scripts/hygiene_scan.py` with `python -I`, which ignores environment
settings for the interpreter. It fetches `refs/pull/<N>/head` as git
objects, verifies the SHA against the event's head SHA, and reads the
whole head tree through `git ls-tree` and `git cat-file --batch`. It
never checks out, imports, or runs PR code. SHAs arrive through
environment variables. PR content stays data throughout.

- Any symlink or submodule entry anywhere in the head tree fails the
  check. Symlinks and submodules are not allowed in this repo.
- Limits are 10,000 tree entries, 2,000,000 bytes per file (2 MB), and
  32,000,000 bytes in total (32 MB). The entry cap applies while reading
  the tree. A 300-second deadline applies through the last file, and the
  scan step has a six-minute timeout. Exceeding a limit or encountering
  an unreadable or malformed tree fails the check.
- Each check records at most 1,000 problems per file, followed by an
  exact count of further problems; the check still fails. Problem
  messages give the rule, path, and file line, never the flagged value
  (only its length for SSIDs). Line numbers refer to the original file,
  including lines omitted by suppressions. JSON web token and
  session-cookie matching take linear time with unchanged detection
  rules.
- The workflow lists at most 200 problem records and 1,000 suppression
  locations, with counts of any remainder. Every `hygiene: ok` line is
  counted; listed suppressions show only `path:line`, never their content.
  A printed path, including one in an error, appears as itself only if
  it uses plain ASCII letters, digits, `.`, `_`, `/` and `-`, is at most
  200 characters, and no secret pattern matches it or any path component.
  Every other path appears as `[path N]`. The number repeats for that
  path within one scan, resets each scan, and is not derived from the
  name. Output is capped at 100,000 UTF-8 bytes, including the truncation
  marker. Capped problem and suppression lists keep exact totals.

### Protected-suite import check

A test in `tests/test_ci_guard.py`
checks that local imports from `tests/` and file loads from `scripts/`
used by protected suites are also protected (the full path list is in
[`scripts/ci_guard.py`](../scripts/ci_guard.py)). It follows imports transitively, including static imports at any
depth, relative imports, `from package import submodule`, parent package
`__init__.py` files, and `tests.*` imports from the repository root.
It also covers literal-string `import_module` and `__import__` calls,
including literal `package` and `fromlist` arguments, and literal
`spec_from_file_location` paths. Imports built at run time are out of
scope. This is a drift check for honest mistakes. The trusted hygiene
scan is the tamper-proof part; the protected-suite re-run in `ci.yml`
still executes PR code and pytest config. Conformance, the import lint,
and the stdio-guard tests must run PR code; human review, including
gate 3, covers changes through ordinary source files that cannot all be
protected.

## Gate 1: automated checks

- ruff, and the full test suite on Python 3.9 and the newest Python.
- The conformance suite and the hygiene scan.
- Each `test` job uses its local JUnit XML to write a test results table
  on its summary page. `scripts/test_results.py` caps the file size and
  element count, requires UTF-8, rejects `DOCTYPE` and `ENTITY`, and
  validates counts, suite names and displayed test names. A missing or
  invalid file gives a notice on that page. The author-attested summary
  shows counts and failing names. Failure messages and tracebacks stay in
  the test output.
- Automated checks run in two read-only workflows. `.github/workflows/ci.yml`
  ends in `ci-ok`, which passes only if `test` and `evidence` both passed
  or were skipped on purpose. `.github/workflows/ci-guard.yml` reports
  `ci-guard` (D16). The `main` ruleset requires both checks. See
  [GitHub setup](GITHUB.md#the-main-ruleset).
- If CI is red, stop. Don't argue with red CI in a PR description.

## When reviews run

Reviews cost tokens on plans Jon shares with the agents, so they run at
set stages:

| Stage | Review |
|-------|--------|
| Spec or docs only | Gate 4, by a family that did not write it. |
| While coding, and after fixes | Tests, plus one narrow check of the fixes by Claude or Muse, whichever family did not write them. |
| PR ready for Jon | Gate 2 once. Gate 3 once when it applies. Claude or Muse, whichever family did not write the change. |
| Before a release or a new module's first live use | The deep review below, only when Jon says yes. |

Never run a Codex model at `xhigh` or above for a review without Jon's yes
for that review (D51). Lower efforts follow the AGENTS.md table.

## Gate 2: independent agent review

The reviewer gets the **diff, the relevant spec, and AGENTS.md**. It does
not get the author's reasoning or summary. An author who explains the
change pre-loads the conclusion.

Choose a fresh reviewer from a model family other than the author's
(AGENTS.md, "Who does the work", D30). The exception there changes only
who writes the change. Gates 2 and 3 still use a different model family
from the one that actually wrote each part. A small fix written by the
reviewer's family also gets a look from Jon or another model family.

Reviewer brief (use as is, filling in the brackets):

> You are reviewing a change to Muse Housesitter, a read-only data-gathering
> tool for a Raspberry Pi. Read `AGENTS.md`, then `[spec path]`, then the
> diff on branch `[branch]` against `main`. Find correctness bugs, broken
> hard rules, missing tests, and behaviour the tests don't pin. For each
> finding give the file and line, a concrete failing input or scenario, and
> severity (blocker / should-fix / nit). Don't report style that ruff
> already enforces. If you find nothing, say what you checked.

- Blockers and should-fix findings are fixed, or answered in writing.
- A finding the author disputes goes to Jon, not back to the same reviewer.
- After fixes, run one **new**, narrow check of the fixes by a fresh agent
  from a family that did not write them, with the previous findings and
  replies. Don't reuse the old reviewer thread. If
  anything is still open after that, ask Jon.
- The `/code-review` skill can serve as this gate.

## Gate 3: threat and privacy review

Choose a fresh reviewer from a model family other than the author's, or
Jon (AGENTS.md, "Who does the work", D30). The exception changes only who
writes the change; the review rules for each part are the same as gate 2.

Use this checklist. Every item gets *yes*, *no (finding)*, or *n/a (why)*.

**Read-only**
- [ ] Every entry in `http_allow` is a read, or a login/logout that the API needs.
- [ ] No entry is broader than it needs to be (no `.*`, no wildcard methods).
- [ ] Nothing shells out, writes outside the data dir, or opens sockets
      directly. There are two exceptions. One is the status server's
      listening socket (below). The other is the core's handshake-only
      certificate probe in `core/http.py` (D43). It runs only for
      `doctor --check`, dials only a peer an allowed request already
      reached, and sends no application bytes. Module code never opens
      either.

**Secrets**
- [ ] Secrets come only from `ctx.secret`.
- [ ] Secrets are absent from argv, env dumps, logs, exceptions, envelopes, and saved files.
- [ ] The hostile fixture's planted secrets are asserted absent from output,
      saves, and captured logs. The suite scans Python streams and fds 1/2
      during command execution, plus records reaching `housesitter`
      (including default `ctx.log`). Import-time output, threads outliving
      the command, and buffered output after return are outside harness
      capture; the production CLI guard discards them through standard
      streams except for `serve` (ARCHITECTURE §4). Review covers deliberate
      guard bypass through reserved fds (which a module could discover through
      `/proc/self/fd`), guard startup failure, other or non-propagating
      loggers (including `ctx.log` with `propagate=False`), handlers writing
      elsewhere, and leaks beyond exact-substring matching (MODULES §4).
      The guard does not replace the rule that modules log only through
      `ctx.log`; captured text is discarded, never logged.
- [ ] Modules log only through `ctx.log`, as required by Context-only I/O
      (MODULES §3).
- [ ] Auth cookies and tokens are kept in memory only, and logout is called.

**Data leaving the house**
- [ ] Every returned field is in the spec.
- [ ] Identifier fields are marked, and the policy is applied by the core.
- [ ] Upstream fields that are secret-bearing or unnecessary are not
      fetched, or are dropped by allow-list. List them in the PR.
- [ ] Raw dumps (if any) are off by default and stripped of `x_*` and
      secret fields.

**Untrusted input**
- [ ] Device and network names are marked untrusted and capped. The suite
      checks declared untrusted fields; review checks that the declarations
      cover every field that needs them.
- [ ] No upstream string is used in a description, a file path, a regex,
      or a format string.
- [ ] Large or malformed upstream responses fail cleanly: size cap,
      timeout, and a JSON parse error becomes `upstream_unexpected`.

**TLS and auth**
- [ ] TLS is verified by default. `insecure` is explicit and warns on every
      envelope that carries warnings (error envelopes carry none by
      design).
- [ ] The account the docs recommend has the least privilege the upstream
      offers (e.g. UniFi View Only).

**Status page** (when it changes)
- [ ] GET and HEAD only. Every other method returns 405.
- [ ] It never contacts upstream, never triggers collection, and opens
      files read-only.
- [ ] The default bind is `127.0.0.1`. Unexpected `Host` headers get 421.
- [ ] No directory listings and no dotfiles.
- [ ] The CSP and other headers match the [server spec](TRANSPARENCY.md#server-and-rollout) exactly.
- [ ] The page uses no JavaScript. Plant hostile text in every rendered
      field and verify the server escapes it for its HTML context.

**Install surface**
- [ ] Drop-ins are root-owned 644, and `exec` is an absolute path to the
      installed entry point.
- [ ] Nothing the module needs requires sudo at run time.

## Gate 4: spec-vs-code review

The reviewer gets the docs (`README.md`, `AGENTS.md`, `docs/**`, every
`SKILL.md`) and the code. The job is to find every **claim that isn't
true**.

- List every factual claim the docs make about behaviour, such as "returns
  X," "refuses Y," "CI runs Z," or "mode 600." Check each one against the
  code or a test, and mark it *verified (file:line or test name)*, *false*,
  or *unverifiable*.
- Anything false or unverifiable is a finding. Fix the doc or the code.
- Check that every field in the code's `data` output is in the spec table,
  and every spec field is produced. Conformance compares spec tables with
  declarations and checks returned keys, not whether every declared field
  is produced; the reviewer checks coverage, *meanings and units* too.
- Check that SKILL.md's interpretation guidance (ranges, units, caveats)
  matches what the code returns.

This gate exists because the project's first handoff claimed CI, a browser
test, and assets that weren't there.

## Optional: deep red-team review

Consider this step for a new module or any change to http allow-lists,
secrets, identifiers, envelope, storage, drop-ins, install, CI, or
`ci-guard`. If one of these changes used the AGENTS.md exception
(assigned agent unavailable, or a small fix found in review), that is a
strong reason to run this review rather than skip it. The exception does
not waive cross-family review in gates 2–3 or put a low-risk change in scope.

Use a fresh agent from a model family that did not write the change:
for example, Codex for code Muse Spark or Claude wrote; Claude or Muse
Spark for changes Codex wrote. For Codex, use an astra-level GPT model at
`xhigh` effort, or `ultra` for core, `ci-guard`, or install changes. Ask
Jon before every such run: it can use up his ChatGPT limit for hours. The
review is read-only: the reviewer edits nothing. Give it the diff, the
spec, and the findings already handled, so it does not re-report them.

Tell Jon what the review covers and roughly how big it is when you ask.

Handle findings like any gate: `fixed`, `won't fix: <reason>`, or
`not a problem: <reason>`. For bugs, write a failing test first (AGENTS.md,
"Regression first").

Every PR in scope states exactly one line in its description:

- `Deep review: ran (<model>, <effort>), N findings`
- `Deep review: skipped: <reason>`

Out-of-scope PRs omit the line. Nothing in CI checks or enforces the
`Deep review:` line. The author records it, and Jon checks it at sign-off.

This review is optional. It does not replace gates 2–4, and it is not
required for doc-only or other low-risk changes.

## Gate 5: human sign-off

Jon reads the PR, which contains:

1. what changed and why
2. a link to the CI run with the **before/after evidence**, an
   explanation of every changed scenario, and how any changed page
   Housesitter serves was checked. Jon checks changed pages on the Pi.
3. the gate results with findings and their dispositions
4. what was **not** tested, such as "live controller not available"
5. for a new module, the spec link

Only Jon merges to `main`. Agents don't commit or push without Jon's
explicit instruction for that change.
