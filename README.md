# PatchTheCode

> **AI Production Engineer for detecting, investigating, and fixing production issues.**

<p align="center">
  <img src="assets/patchthecode-logo.svg" alt="PatchTheCode logo" width="200">
</p>

PatchTheCode connects your existing **observability systems, code repositories, CI/CD, and LLMs through MCP**. It detects production exceptions and warnings, investigates the evidence, identifies the affected service and repository, traces the issue to the relevant code, generates a fix, validates it, and opens a pull request for human review.

**Your infrastructure. Your repositories. Your models. One production engineering agent.**

---

## Why PatchTheCode?

Production debugging often means jumping between multiple systems:

```text
Alert
  ↓
Logs / Errors / Traces
  ↓
Deployment History
  ↓
Service
  ↓
Repository
  ↓
Source Code
  ↓
Root Cause
  ↓
Fix
  ↓
Tests / CI
  ↓
Pull Request
```

PatchTheCode brings this workflow together into one AI-driven investigation and remediation loop.

Instead of manually moving between tools:

```text
Production issue
      ↓
PatchTheCode
      ↓
Investigate evidence
      ↓
Find affected repository
      ↓
Identify root cause
      ↓
Generate fix
      ↓
Run validation
      ↓
Open PR
      ↓
Human review
```

PatchTheCode is designed to work **with your existing engineering infrastructure**, not replace it.

---

## How It Works

### 1. Detect

PatchTheCode reads production exceptions and warnings from connected MCP servers.

It can work with the observability systems already used by your organization.

### 2. Investigate

The agent gathers relevant evidence instead of blindly sending large volumes of raw logs to an LLM.

Investigation can include:

- Exception details
- Stack traces
- Error frequency
- Recent occurrences
- Deployment information
- Related events
- Service metadata
- Recent code changes
- Repository history

### 3. Discover the Repository

PatchTheCode can search connected code repositories through MCP to determine:

```text
Production issue
      ↓
Service
      ↓
Repository
      ↓
Branch / Commit
      ↓
File
      ↓
Function / Code path
```

This is particularly useful in environments with many services and repositories where the source repository is not known beforehand.

### 4. Determine Root Cause

The agent forms hypotheses from the available evidence and investigates the most relevant information.

The goal is not simply:

> "Here is an error."

It is:

> "Here is the production failure, the evidence connecting it to this code path, and the likely reason it is occurring."

### 5. Generate a Fix

When sufficient evidence exists, PatchTheCode can modify the relevant code in a controlled development context.

Production environments remain read-only during investigation.

### 6. Validate

The generated change can be validated through:

- Unit tests
- Integration tests
- Static checks
- Build checks
- Repository CI
- Other configured validation workflows

### 7. Open a Pull Request

PatchTheCode can create a PR containing:

- The proposed code change
- Root-cause explanation
- Production evidence
- Investigation context
- Validation results
- Relevant affected files

A human engineer remains in control of the final review and merge.

---

## Architecture

```text
                     ┌──────────────────────────┐
                     │      PatchTheCode        │
                     │                          │
                     │  Detection               │
                     │  Investigation           │
                     │  Repository Discovery    │
                     │  Root Cause Analysis     │
                     │  Code Modification       │
                     │  Validation              │
                     │  PR Generation           │
                     └────────────┬─────────────┘
                                  │
                 ┌────────────────┼────────────────┐
                 │                │                │
                 ▼                ▼                ▼
        ┌────────────────┐ ┌───────────────┐ ┌───────────────┐
        │ Observability  │ │ Code / Git    │ │ CI / DevTools │
        │     MCPs       │ │     MCPs      │ │     MCPs      │
        └───────┬────────┘ └───────┬───────┘ └───────┬───────┘
                │                  │                 │
        Logs / Errors        Repositories       Tests / CI
        Events / Traces     Commits / PRs      Builds / Checks
        Deployments         Source Code
```

### Model Layer

PatchTheCode is designed to be **model agnostic**.

You can configure the LLMs appropriate for your environment rather than being locked into a single model provider.

The architecture can support different models for different tasks, such as:

```text
Investigation → Reasoning model
Code changes  → Coding model
Validation    → Test / review model
```

---

## MCP-Native

MCP is the integration boundary between PatchTheCode and your engineering systems.

This means PatchTheCode does not need to own your:

- Logs
- Error tracking
- Traces
- Source repositories
- CI/CD
- Developer communication
- LLM infrastructure

If your system exposes the capabilities PatchTheCode needs through MCP, it can potentially become part of the investigation workflow.

### Example MCP Connections

**Observability**

- Error tracking
- Log management
- Cloud logging
- APM
- Distributed tracing
- Monitoring

**Code**

- GitHub
- GitLab
- Bitbucket
- Internal Git systems

**Engineering**

- CI/CD
- Issue trackers
- Slack / Teams
- Deployment systems

> MCP is the integration layer. The core intelligence lives in PatchTheCode's investigation, evidence gathering, repository discovery, reasoning, remediation, and validation workflow.

---

## Example

Suppose production starts reporting:

```text
NullPointerException

PaymentService.processPayment()
PaymentService.java:184

Occurrences: 1,842
First seen: 10:32 UTC
Spike began after deployment: payments-api v2.8.4
```

PatchTheCode can investigate:

```text
Exception
   ↓
Payment Service
   ↓
Recent Deployment
   ↓
Repository Discovery
   ↓
PaymentService.java
   ↓
Relevant Code Path
   ↓
Recent Commit
   ↓
Root Cause Hypothesis
   ↓
Candidate Fix
   ↓
Tests
   ↓
Pull Request
```

The resulting PR can provide both the code change and the reasoning/evidence behind it.

---

## Safety & Human Review

PatchTheCode is designed around a **human-reviewed remediation workflow**.

The intended execution boundary is:

```text
Production
   │
   │ Read-only
   ▼
Investigation
   │
   ▼
Code Change
   │
   ▼
Tests / CI
   │
   ▼
Pull Request
   │
   ▼
Human Review
   │
   ▼
Merge / Deploy
```

PatchTheCode should not silently make irreversible production changes.

The final merge and production deployment remain subject to the team's existing engineering controls.

See [SECURITY.md](SECURITY.md) for security guidance.

---

## Project Status

🚧 **Early development**

PatchTheCode is being developed as an open-source AI Production Engineer.

The initial focus is:

- [x] MCP-first architecture
- [x] Production exception and warning detection
- [x] Exception fingerprinting and deduplication
- [x] Evidence collection
- [x] Automatic repository discovery
- [x] Root-cause investigation
- [x] AI-assisted code changes
- [x] Automated validation
- [ ] Pull-request generation
- [x] Developer notifications
- [x] Investigation history
- [x] Fix outcome feedback
- [x] Learning from accepted/rejected fixes
- [x] Debugging playbooks
- [x] Strategy learning from merged fixes
- [x] Autonomous watch mode

Items marked as incomplete are part of the development roadmap and should not be interpreted as currently implemented functionality.

---

## Roadmap

### Phase 1 — Investigation

- MCP connector registry
- Exception normalization
- Fingerprinting and deduplication
- Evidence collection
- Investigation planner
- Root-cause analysis
- Repository discovery

### Phase 2 — Remediation

- Code modification
- Test selection
- Automated validation
- PR generation
- Investigation reports
- Slack / Teams notifications

### Phase 3 — Learning

- Fix outcome tracking
- Accepted/rejected fix feedback
- Investigation history
- Reusable debugging skills
- Production debugging playbooks
- Continuous improvement of investigation strategies

---

## Design Principles

### Bring Your Own Stack

PatchTheCode should work with the infrastructure you already operate.

### Evidence Before Action

The agent should gather relevant evidence before proposing or applying a code change.

### Read Production, Modify Development

Production is investigated through read access. Code changes happen in a controlled development workflow.

### Human Review

AI-generated fixes should pass through the organization's normal review and deployment process.

### Model Agnostic

The system should not depend on a single LLM provider.

### Explainable Remediation

A proposed fix should include the evidence and reasoning that led to it, together with validation results.

---

## Getting Started

> **Note:** PatchTheCode is currently under active development. Setup instructions will evolve as the first runnable release is published.

### Clone

```bash
git clone https://github.com/<your-org>/patchthecode.git
cd patchthecode
```

### Configure MCP

Configure the MCP servers that expose your observability and code systems.

A typical deployment may look like:

```text
PatchTheCode
    ├── Observability MCP
    ├── Git / Repository MCP
    ├── CI / Validation MCP
    └── Communication MCP
```

### Configure Your Model

Provide the LLM configuration required by your deployment.

PatchTheCode is intended to support configurable model providers rather than requiring a single provider.

### Run

Detailed installation and execution instructions will be added alongside the first stable runnable release.

### Development (working skeleton)

A runnable skeleton is in place for the vertical slice. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the layout and the "Where to build next" list.

```bash
pip install -e ".[dev]"
pytest                      # unit + integration tests
patchthecode demo           # run the pipeline on a synthetic incident
patchthecode watch --once    # investigate everything waiting in the inbox
patchthecode watch           # keep watching (Ctrl-C to stop)
patchthecode watch --issues sentry_mcp --issues-query 'is:unresolved'  # poll Sentry issues via MCP feed
```

In watch mode, drop incident JSON files (the same `Incident` payload `replay`
accepts) into the inbox directory — `data/inbox` by default, or
`PATCHTHECODE_WATCH_INBOX`. Each cycle the loop investigates new incidents,
refreshes open pull-request outcomes, and moves finished payloads to
`data/inbox/processed/`. A malformed file is retried on the next poll, and one
failing incident never stops the loop.

Alerting systems can also push instead of drop files:

```bash
patchthecode watch --webhook-port 8765
curl -X POST http://127.0.0.1:8765/incidents \
  -H 'Content-Type: application/json' \
  -d '{"title": "NullPointerException in PaymentService.processPayment", "service": "payments-api", "severity": "critical"}'
```

The webhook accepts a full `Incident` payload or a minimal alert envelope
(`title` plus optional `service`, `severity`, `message`, `stack_trace`,
`occurrences`, `first_seen`/`last_seen`); envelopes are normalized and
fingerprinted through the same detection path as live occurrences, so
duplicate alerts dedupe and repeat problems hit the learning loop.

Detection keeps warnings and above by default. Set
`PATCHTHECODE_DETECTION_MIN_SEVERITY` (`warning`, `error`, or `critical`) to
tighten what the MCP issue feed turns into incidents.

---

## LLM policy tweaks

Set these to steer codegen/validation for your repo and org conventions:

- `PATCHTHECODE_LINT_COMMAND` - e.g. `ruff check {file}`
- `PATCHTHECODE_TYPECHECK_COMMAND` - e.g. `mypy {file}`
- `PATCHTHECODE_TEST_COMMAND` - e.g. `pytest -q`
- `PATCHTHECODE_CONVENTIONS` - free-form notes injected into the fix prompt
- `PATCHTHECODE_MIN_ROOT_CAUSE_CONFIDENCE` - minimum confidence (0-1, default
  0.5) before a root cause is allowed to drive a fix
- `PATCHTHECODE_REQUIRE_VALIDATION` - set to `true` to fail a fix closed when no
  validation adapter (static lint, test command, or CI) is configured

These override the built-in per-language defaults in `StaticValidator` and bias the fix generator toward your gates.

## Repository Structure

The project is organized around the production debugging workflow:

```text
patchthecode/
├── agent/             agent core (orchestrator, planner)
├── detection/         normalization, fingerprinting, incident build-up
├── investigation/     evidence collection
├── repository/        incident -> repo/file resolution
├── remediation/       fix proposal
├── validation/        validate a candidate fix
├── mcp/               MCP client wrapper, redaction, connector registry
├── integrations/      vendor adapters (coralogix/, github/, ...)
├── llm/               LiteLLM gateway + prompt templates
├── notifications/     Slack / Teams / log notifiers
├── storage/           SQLite store (dedup + investigation history)
├── domain/            shared pydantic models
├── cli.py             entry point (demo / replay / inspect-mcp)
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

The full pipeline and the current vertical-slice scope are described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Contributing

Contributions are welcome.

Useful contributions include:

- MCP integrations
- Investigation strategies
- Repository discovery
- Evidence extraction
- Root-cause analysis
- Validation adapters
- Test integrations
- Developer workflows
- Security improvements
- Documentation

See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## Security

If you discover a security vulnerability, please do not open a public GitHub issue.

See [SECURITY.md](SECURITY.md) for the reporting process.

PatchTheCode may interact with production observability systems and source repositories. Treat credentials, tokens, source code, logs, and production data as sensitive.

---

## License

PatchTheCode is released under the **MIT License**.

See [LICENSE](LICENSE).

---

## Vision

PatchTheCode aims to move production debugging from:

> **"An engineer received an alert and now has to investigate everything manually."**

toward:

> **"An AI Production Engineer investigated the issue, found the relevant code, prepared a validated fix, and opened a PR for the engineer to review."**

**Detect. Investigate. Patch the code.**
