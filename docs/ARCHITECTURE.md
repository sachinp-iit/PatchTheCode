# PatchTheCode Architecture

> Working skeleton. Every module below is a contract you can extend; where the
> real behavior is not wired yet it raises or returns a placeholder with a
> `TODO` marker pointing at the intended implementation.

## Technology

- **Python 3.11+** package (`patchthecode/`)
- **MCP** (official `mcp` Python SDK) is the *only* integration boundary to
  external systems: observability, git, CI, communication, validation
- **LiteLLM** gateway for a model-agnostic LLM layer with per-task routing
- **Pydantic** models as the shared domain contract
- **SQLite** (`data/patchthecode.db`) for dedup + investigation history
- **Typer** CLI; **pytest** for tests

## Repository layout

```text
patchthecode/
├── agent/             Agent core (orchestrator)
├── detection/         normalization + fingerprinting
├── investigation/     evidence collection
├── repository/        incident -> repo/file resolution
├── remediation/       fix proposal
├── validation/        validate a fix
├── mcp/               MCP client wrapper, redaction, registry
├── integrations/      vendor adapters (coralogix/, github/, ...)
├── llm/               LiteLLM gateway + prompts
├── notifications/     Slack/Teams/log notifiers
├── storage/           SQLite store (dedup + history)
├── domain/            shared Pydantic models
├── cli.py             entry point
├── config.py          settings (.env based)
├── docs/
│   └── ARCHITECTURE.md
├── config/
│   └── mcp.example.json
├── examples/
│   └── incident.*.json
└── tests/
    ├── unit/
    └── integration/
```

## Vertical slice you can run today

```text
                ┌──────────────┐
                │ CLI: replay/ │
                │     demo     │
                └──────┬───────┘
                       ▼
                ┌──────────────┐          ┌─────────────┐
                │    Agent     │─────────▶│  Store      │
                │  (orchestr.) │          │  (dedup)    │
                └──────┬───────┘          └─────────────┘
                       │
        ┌──────────────┼───────────────────┐
        ▼              ▼                   ▼
 Evidence       Repository            Notifiers
 Collector      Discovery             (log/slack)
        │              │                   │
        └── MCP client wrapper (registry) ─┘
                │
        ┌───────┴────────┐
        ▼                ▼
 Coralogix MCP     GitHub MCP
 (query_logs,      (search_repo,
  deployments)      file resolve,
                    PR create*)
```

Steps wired so far:

1. **detection** → `Incident` model (normalized payload)
2. **dedup** via fingerprint in the SQLite `Store`
3. **evidence** via the evidence plan against configured connectors
4. **repo discovery** (`repository/discovery.py`): searches the git connector,
   scores candidates against the affected service, and recovers the deployment
   branch/commit from evidence
5. **root cause** (`investigation/analyzer.py`) with a confidence gate
6. **fix** (`remediation/fixer.py`) with diff/related-file safety checks
7. **validation** (`validation/runner.py`) with fail-closed policy
8. **PR** (`integrations/github/client.py`) with deterministic branch naming
   and a change-carrying PR body

## Model-agnostic LLM layer

`llm/gateway.py` maps **task → model**:

| Task           | Env                                   |
|----------------|---------------------------------------|
| investigation  | `PATCHTHECODE_MODEL_INVESTIGATION`    |
| codegen        | `PATCHTHECODE_MODEL_CODEGEN`          |
| validation     | `PATCHTHECODE_MODEL_VALIDATION`       |
| default        | `PATCHTHECODE_MODEL_DEFAULT`          |

Any provider LiteLLM supports (OpenAI, Anthropic, OpenRouter, Gemini, ...) with
the corresponding API key in `.env`. Custom JSON-output parsing lives in
`LLMGateway.complete_json`.

## MCP connections

`config/mcp.example.json` → copy to `config/mcp.json`, set
`PATCHTHECODE_MCP_CONFIG` in `.env`.

Each connection is:

```json
{
  "name": "coralogix_mcp",
  "kind": "observability",        // observability | git | ci | validation | communication
  "transport": "stdio",           // "stdio" | "streamable-http"
  "command": "npx",
  "args": ["-y", "@coralogix/mcp-server"],
  "env": {},
  "url": ""                       // required for streamable-http
}
```

`kind` groups connectors so the agent can request "all observability
connectors" without hard-coding names (`ConnectorRegistry.by_kind`).

**Start here:** run `patchthecode inspect-mcp` with a real Coralogix / GitHub
MCP server and note the actual tool names (module TODOs assume
`query_logs`, `list_deployments`, `search_repositories`, `get_content`).

## Redaction (must-happen-before-LLM)

`mcp/redaction.py` masks secrets in evidence **before** any LLM call or store
write:

- regex patterns for `Authorization`, cookies, passwords, URLs with creds, keys
- configured field globs via `PATCHTHECODE_REDACT_FIELDS`

All evidence goes through `EvidenceCollector` (redaction-clean) → agent →
prompts. Do not bypass this path.

## Safety model

- Investigation = **read-only** on production systems
- The only write path is `GitHubClient.open_pull_request`, which currently
  raises `NotImplementedError` until the branch/commit/PR flow behind the
  human-review gate is implemented
- Fixes always land as a PR for human review; no silent production changes

## Where to build next (priority)

Done:
- Production detection (`detection/detector.py`): one severity-gated detector
  (<code>PATCHTHECODE_DETECTION_MIN_SEVERITY</code>, warnings by default) turns
  normalized exceptions and warnings into incidents, collapsing occurrences by
  fingerprint before they enter the pipeline.
- Automatic repository discovery (`repository/discovery.py`): service names
  from the incident/evidence are searched through the git connector, vendor
  result shapes are scored (exact/owner/name/token match, archived demoted),
  deployment branch/commit refs are recovered, and the discovery hint is fed
  to the root-cause analyzer before the file/function hypothesis is formed.
- Cross-source fingerprint dedupe (`detection/fingerprint.py`,
  `store.merge_fingerprint_occurrence`): UUID/timestamp/IP noise is stripped
  before hashing, Python and JVM frames are canonicalized, and the same
  fingerprint reported under different source-specific incident ids folds into
  one canonical incident. Rejected fingerprints still re-investigate so the
  rejection can steer the next fix.
- Test command wiring: `PATCHTHECODE_TEST_COMMAND` runs a local test command in
  the checkout as part of `ValidationRunner.validate`, recording a `test` check
  row that gates the fix (alongside static lint and CI).
- LLM policy tweaks: per-repo/org style knobs (`PATCHTHECODE_LINT_COMMAND`,
  `PATCHTHECODE_TYPECHECK_COMMAND`, `PATCHTHECODE_TEST_COMMAND`,
  `PATCHTHECODE_CONVENTIONS`) feed `StaticValidator.from_settings` and the fix
  prompt, so validation and codegen respect repository-specific gates and
  conventions.
- Live alignment tuning: `inspect-mcp --dump-to <dir>` writes one JSON alignment
  report per connector to `data/inspect/` (ignored in VCS), enabling tightening
  of `TOOL_SPECS` candidates against real servers.
- MCP issue feed: `patchthecode/agent/issues.py` wraps any observability
  facade's `execute(action, arguments)` as an `IncidentFeed` (Sentry
  `search_issues`, Coralogix `query_logs`, App Insights `list_exceptions` by
  default). Watch mode can poll it via `watch --issues <connector> [--issues-query ...]` or `PATCHTHECODE_ISSUES_CONNECTOR`. Each poll fingerprints hits and
  yields new incidents (deduped by an ack-tracking set); re-encountered
  issues still dedupe through the store, and all incidents flow through the
  same normalization/learning.
- Evidence planner (LLM-driven, `investigation/planner.py`): the deterministic
  fallback now picks observability/git connectors by kind and vendor, so
  Sentry + GitLab, App Insights + Bitbucket, and custom connector names all get
  logs, deployments, and repository-search evidence instead of only the
  documented Coralogix + GitHub pair.
- Validation fail-closed policy (`validation/runner.py`): with
  <code>PATCHTHECODE_REQUIRE_VALIDATION</code> the runner fails a fix when no
  adapter is configured instead of silently passing. Real test-command
  execution is typed and crash-safe.
- Fix safety (`remediation/fixer.py`, `remediation/patch.py`): generated diffs
  are rejected when empty or when they do not name a target file, and the
  files a diff touches are derived from its headers, so the commit/PR layer
  can never open a no-op change.
- Root-cause + fix flow (`analyzer.py`, `remediation/fixer.py`): root-cause
  results are schema-checked, evidence refs are sanitized, and a configurable
  confidence gate (`PATCHTHECODE_MIN_ROOT_CAUSE_CONFIDENCE`, default 0.5)
  stops weak hypotheses before code changes; those reports end as
  `low_confidence`.
- Git write path (`remediation/patch.py` + `open_pull_request`) behind the
  approval gate (`security/approver.py`; opt in via `PATCHTHECODE_AUTO_PR`).
  Branch names are deterministic per incident + diff and include a diff digest
  (`remediation/branch.py`), so retries reuse a branch while a new fix after a
  rejection gets a fresh one. PR bodies summarize incident, root cause, files,
  validation checks, and the diff; a PR with no applicable file changes is
  rejected rather than opened empty.
- Pluggable adapters: Sentry, Application Insights, and GitLab clients plus
  `integrations.factory.adapter_for` — selection is by MCP `kind` + optional
  `system` hint, never by connector name.
- Real vendor payload parsing (`integrations/payloads.py`): Coralogix v1 log
  results (key/value label lists, JSON `userData`, epoch timestamps, its 1-6
  severity enum) and exception groups, Sentry issue/event payloads (tag lists,
  `firstSeen`/`lastSeen`), and App Insights rows including Azure Monitor
  `tables`/`columns`/`rows` results. Severity words and numbers, ISO and epoch
  timestamps, and unparseable timestamps are all handled at the boundary.
- Learning loop (`storage/store.py`, `Agent.poll_pull_requests`): PR outcomes
  are tracked; a merged PR becomes the learned fix for the incident's
  fingerprint, and recurring incidents fast-path to `already_fixed`.
- Real validation: a `CIClient` MCP adapter, an injectable `StaticValidator`,
  and a `ValidationRunner` that gated on real checks when adapters are present
  and records an explicit skip row (never a silent empty pass).
- Local static checks (`validation/static.py`, `validation/checkout.py`): a
  `CheckoutBuilder` materializes the fixed tree from originals + the fix diff,
  and `StaticValidator` lints each changed file with per-language default
  commands (`ruff`, `eslint`, `gofmt`); tools missing from PATH surface as
  explicit skip rows, and validation now gates on this real output.
- MCP tool-name alignment (`integrations/names.py`): every system ships an
  ordered candidate tool map (first = preferred); clients resolve the concrete
  name against the server's advertised `list_tools()` on first use, and
  `tool_names` overrides win. `inspect-mcp --dump-to data/inspect` reports
  per-action aligned/fallback status and writes JSON per connector. To tune a
  real server, add candidates to `TOOL_SPECS` or pass `tool_names` overrides.
- Evidence through adapted facades (`investigation/evidence.py`): plan steps
  targeting an observability adapter run through `execute(action, arguments)`
  (with `UnknownActionError` fallback to the raw connector), so hits come back
  as normalized occurrences collapsed by fingerprint at the source; every
  Evidence payload is redacted before it leaves the collector. Steps that
  cannot be normalized (source fetch, deployments, repo search) still
  contribute their raw payload.
- Notifications (`notifications/notifier.py`, `notifications/render.py`):
  every `kind=communication` connector becomes a `ChannelNotifier` over a
  Slack / Teams adapter (`integrations/slack`, `integrations/teams`), posting
  a rendered investigation summary after each run and a review-request prompt
  when a PR is blocked on approval; channel failures never abort the run and
  the `LogNotifier` is always present.
- Interactive approval (`security/approver.py`): a `ChannelApprover` posts
  approval requests tagged with a correlation code and resolves approve/reject
  from channel replies or reactions (`✅`/`❌`, "approve"/"reject" text),
  blocking on timeout; Slack / Teams facades gained a `read_messages` seam
  with runtime-aligned tool names. Opt in via `PATCHTHECODE_APPROVAL_CHANNEL`.
  Approvers that surface their own prompt (`prompts_itself`) skip the
  duplicate review-request notification.
- Rejection feedback loop (`storage/store.py`, `remediation/fixer.py`): a PR
  closed without merge is recorded as a rejection for its fingerprint; the
  next fix generation for that fingerprint feeds the rejected summaries and
  diffs into the prompt so the model proposes a different approach.
- Debugging playbooks (`store.playbook(s)`, `analyzer` history, `cli`):
  `store.playbook(fingerprint)` consolidates recurrences, the latest title,
  any merged fix, and all rejections into one dict; the root-cause analyzer
  receives it as `KNOWN HISTORY FROM PREVIOUS ATTEMPTS`, `_propose_fix` reads
  rejections from it, and `playbooks` / `playbook <fingerprint>` print the
  learning state at a glance.
- Strategy learning (`store.successful_strategies`, `evidence_plan_prompt`):
  reports whose incident ended in a merged PR are mined for which
  (source_system, kind) evidence showed up, ranked by count; the orchestrator
  scopes that ranking to the current fingerprint and falls back to the
  fleet-wide ranking, then hands it to the planner as
  `PREVIOUSLY SUCCESSFUL EVIDENCE` so investigations lean on evidence that has
  already produced accepted fixes.
- Autonomous operation (`agent/sources.py`, `agent/watch.py`, `cli watch`):
  an `IncidentFeed` protocol (`fetch` / `acknowledge`) plus `FileInbox`, which
  reads `Incident` JSON files from a directory and moves acknowledged payloads
  to `processed/` (unreadable files are retried, not dropped). `WatchLoop` polls
  the feed, runs each new incident through the agent, refreshes open PR
  outcomes so merge/rejection signals stay fresh, and survives a failing feed,
  a failing incident, or a failing PR poll. `patchthecode watch
  [--inbox/--interval/--once/--cycles/--no-pr-poll]` exposes it, configured by
  `PATCHTHECODE_WATCH_INBOX` and `PATCHTHECODE_WATCH_INTERVAL_SECONDS`.
- Push ingestion (`detection/webhook.py`, `agent/webhook.py`, `QueueFeed`,
  `CompositeFeed`, `watch --webhook-port`): `incident_from_payload` accepts
  either a full `Incident` or a minimal alert envelope (`title` + optional
  service/severity/message/stack) and normalizes/fingerprints it through the
  same detection path as live occurrences, so pushed alerts dedupe and learn
  like everything else. `IncidentWebhook` is a dependency-free HTTP/1.1 server
  (`POST /incidents` → 202 queued; 400/404/405/413 for bad input, 1 MiB cap)
  feeding a `QueueFeed`; `CompositeFeed` fans the file inbox and the webhook
  queue together, routing each ack back to its origin and isolating a broken
  feed.
- Operator surfaces (`cli.py`, `store.summary`): `list-prs` shows the review
  queue, `rejections` shows the learning queue (fingerprint / incident /
  summary), and `status` prints operating totals — incidents, investigations,
  open PRs, merged fixes, and rejections at a glance.

## Test / lint

```bash
pip install -e ".[dev]"
pytest
ruff check patchthecode tests
```