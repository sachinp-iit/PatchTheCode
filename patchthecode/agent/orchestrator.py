"""Agent core: orchestrates detect → investigate → remediate → notify.

This is a working skeleton. Each step delegates to a module; steps that are
not yet implemented raise clearly and leave the report partially filled so
the top-level loop stays honest about what happened.
"""

from __future__ import annotations

import logging
from typing import cast

from patchthecode.config import MCPConnection, Settings
from patchthecode.domain.models import CodeLocation, InvestigationReport, PullRequestData, RootCause
from patchthecode.integrations.factory import adapter_for
from patchthecode.integrations.github import GitHubClient
from patchthecode.investigation.analyzer import RootCauseAnalyzer
from patchthecode.investigation.evidence import EvidenceCollector
from patchthecode.investigation.planner import InvestigationPlanner
from patchthecode.llm.gateway import LLMGateway
from patchthecode.notifications.notifier import Notifier
from patchthecode.remediation.branch import branch_name
from patchthecode.remediation.fixer import FixGenerator
from patchthecode.repository.discovery import RepositoryDiscovery
from patchthecode.security.approver import Approver, AutoApprover, LoggingApprover
from patchthecode.storage.store import Store
from patchthecode.validation.checkout import CheckoutBuilder
from patchthecode.validation.runner import ValidationRunner
from patchthecode.validation.static import StaticValidator

logger = logging.getLogger(__name__)


class Agent:
    """Top-level orchestration loop for one incident."""

    def __init__(
        self,
        *,
        gateway: LLMGateway,
        store: Store,
        notifiers: list[Notifier],
        connectors: dict | None = None,
        auto_pr: bool = False,
        approver: Approver | None = None,
        static_validator: StaticValidator | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.gateway = gateway
        self.store = store
        self.notifiers = notifiers
        self.connectors = connectors or {}
        if static_validator is None and settings is not None:
            static_validator = StaticValidator.from_settings(settings)
        self.evidence_collector = EvidenceCollector(planner=InvestigationPlanner(gateway=gateway))
        self.repository_discovery = RepositoryDiscovery()
        self.min_root_cause_confidence = (
            settings.min_root_cause_confidence if settings is not None else 0.5
        )
        self.analyzer = RootCauseAnalyzer(
            gateway=gateway, min_confidence=self.min_root_cause_confidence
        )
        self.fixer = FixGenerator(gateway=gateway, conventions=settings.conventions if settings else None)
        self.validation = ValidationRunner(
            static=static_validator,
            test_command=settings.test_command if settings else None,
            require_checks=settings.require_validation if settings else False,
        )
        self.checkout_builder = CheckoutBuilder()
        self.github = self._find_git_connector()
        self.ci = self._find_ci_connector()
        self.approver = approver or (AutoApprover() if auto_pr else LoggingApprover())

    def _find_git_connector(self) -> GitHubClient | None:
        """Wrap the git-capable MCP connector using the adapter factory."""
        for client in self.connectors.values():
            connection = cast(MCPConnection | None, getattr(client, "connection", None))
            if connection is not None and connection.kind == "git":
                return adapter_for(connection, client)
        fallback = self.connectors.get("github_mcp")
        if fallback is None:
            return None
        fallback_connection = cast(MCPConnection | None, getattr(fallback, "connection", None))
        if fallback_connection is not None:
            return adapter_for(fallback_connection, fallback)
        return adapter_for(MCPConnection(name="github_mcp", kind="git"), fallback)

    def _find_ci_connector(self):
        """Wrap the CI-capable MCP connector via the adapter factory, if any."""
        for client in self.connectors.values():
            connection = cast(MCPConnection | None, getattr(client, "connection", None))
            if connection is not None and connection.kind == "ci":
                return adapter_for(connection, client)
        return None

    async def handle(self, incident) -> InvestigationReport:
        """Run the full pipeline for a new incident, or short-circuit duplicates."""
        if self.store.has_fingerprint(incident.fingerprint):
            # Fold the occurrence into the canonical incident even when the
            # source-specific id differs, so one bug never forks into two
            # investigations. Counts and time windows stay accurate.
            incident = self.store.merge_fingerprint_occurrence(incident)
            known = self.store.known_fix(incident.fingerprint)
            if known is not None:
                fix, pr = known
                logger.info(
                    "recurring incident %s (fingerprint %s) already fixed by %s",
                    incident.id,
                    incident.fingerprint,
                    pr.url,
                )
                return InvestigationReport(
                    incident=incident,
                    status="already_fixed",
                    fix=fix,
                    pull_request=pr,
                )
            if not self.store.has_rejections(incident.fingerprint):
                logger.info("skipping duplicate incident %s (fingerprint %s)", incident.id, incident.fingerprint)
                return InvestigationReport(incident=incident, status="duplicate")
            # A reviewer rejected the last attempt: re-investigate the merged
            # canonical incident so the rejection feeds the next fix prompt.
            logger.info(
                "re-investigating %s after a rejected fix (fingerprint %s)",
                incident.id,
                incident.fingerprint,
            )
        else:
            incident = self.store.upsert_incident(incident)
        report = InvestigationReport(incident=incident)

        try:
            report.evidence = await self.evidence_collector.collect(
                incident,
                self.connectors,
                successful_strategies=self._learned_strategies(incident.fingerprint),
            )
        except Exception:  # noqa: BLE001
            logger.exception("evidence collection failed for %s", incident.id)

        if report.evidence:
            discovered = await self._discover_repository(incident, report.evidence)
            report.root_cause = await self.analyzer.analyze(
                incident,
                report.evidence,
                history=self.store.playbook(incident.fingerprint),
                repository_hint=discovered,
            )
            report.root_cause = _overlay_location(report.root_cause, discovered)
            await self._propose_fix(report)
        else:
            report.status = "no_evidence"

        self.store.save_report(report)
        for notifier in self.notifiers:
            await notifier.send(report)
        return report

    async def _discover_repository(self, incident, evidence) -> CodeLocation | None:
        """Find the repository/branch/commit the incident belongs to."""
        if self.github is None:
            return None
        try:
            location = await self.repository_discovery.resolve(incident, self.github, evidence)
        except Exception:  # noqa: BLE001 - discovery is best-effort; analysis can still proceed
            logger.warning("repository discovery failed for %s", incident.id, exc_info=True)
            return None
        if location is not None:
            logger.info(
                "discovered repository %s for incident %s",
                location.repository,
                incident.id,
            )
        return location

    def _learned_strategies(self, fingerprint: str) -> list[dict]:
        """Evidence that led to merged fixes, scoped to the fingerprint if known."""
        scoped = self.store.successful_strategies(fingerprint)
        if scoped:
            return scoped
        return self.store.successful_strategies()

    async def _propose_fix(self, report: InvestigationReport) -> None:
        """Generate a candidate fix when the root cause resolves to a file."""
        root_cause = report.root_cause
        if root_cause is None:
            return
        if root_cause.confidence < self.min_root_cause_confidence:
            report.status = "low_confidence"
            return
        if not root_cause.location.file_path:
            return
        snippet: str | None = None
        if self.github is not None:
            try:
                snippet = await self.github.resolve_file(root_cause.location)
            except Exception:  # noqa: BLE001 - a read failure just means no fix this round
                logger.warning("could not fetch source for %s", root_cause.location.file_path, exc_info=True)
        playbook = self.store.playbook(report.incident.fingerprint) or {}
        report.fix = await self.fixer.propose(
            root_cause.location,
            snippet or "",
            root_cause,
            rejected_fixes=playbook.get("rejections") or None,
        )
        if not report.fix.diff:
            report.status = "fix_unavailable"
            return
        report.status = "fix_proposed"
        checkout = None
        if self.validation.static is not None:
            checkout = await self.checkout_builder.build(report.fix, self.github)
        report.validation = await self.validation.validate(report.fix, self.ci_connector(), checkout=checkout)
        if not report.validation.passed:
            report.status = "validation_failed"
            return
        if self.github is None:
            report.status = "pr_write_failed"
            return
        if not await self.approver.approve(
            "open_pull_request",
            {
                "repository": root_cause.location.repository,
                "head_branch": self._pr_head_branch(report),
                "base_branch": root_cause.location.branch or "main",
                "files": report.fix.related_files,
            },
        ):
            report.status = "pr_pending_approval"
            if not getattr(self.approver, "prompts_itself", False):
                await self._notify_review(report)
            return
        try:
            report.pull_request = await self.github.open_pull_request(self._build_pr_data(report))
        except Exception:  # noqa: BLE001 - a failed write stays a failed write, not a crash
            logger.exception("failed to open PR for %s", report.incident.id)
            report.status = "pr_write_failed"
            return
        report.status = "pr_opened"
        self.store.save_pull_request(report.incident.id, root_cause.location.repository, report.pull_request)

    async def poll_pull_requests(self, git_client=None) -> list[dict]:
        """Check open PRs and record merged/closed outcomes in the store.

        An accepted (merged) PR becomes the learned fix for the incident's
        fingerprint; a recurring incident then fast-paths to `already_fixed`.
        """
        git = git_client or self.github
        if git is None:
            return []
        updates: list[dict] = []
        for entry in self.store.open_pull_requests():
            try:
                state = await git.get_pull_request(entry["pr"], entry["repository"])
            except Exception:  # noqa: BLE001 - keep polling the rest
                logger.exception("failed to poll PR for %s", entry["incident_id"])
                continue
            if state == "open":
                continue
            self.store.mark_pull_request(entry["incident_id"], state)
            updates.append(
                {
                    "incident_id": entry["incident_id"],
                    "repository": entry["repository"],
                    "url": entry["pr"].url,
                    "state": state,
                }
            )
            logger.info("PR %s for incident %s is now %s", entry["pr"].url, entry["incident_id"], state)
        return updates

    def ci_connector(self):
        """Return the CI-MCP connector, if any, for validation checks."""
        return self.ci

    async def _notify_review(self, report: InvestigationReport) -> None:
        """Ask every configured channel to surface the pending approval."""
        for notifier in self.notifiers:
            try:
                await notifier.request_review(report)
            except Exception:  # noqa: BLE001 - notifications never abort remediation
                logger.exception("review request failed for %s", report.incident.id)

    @staticmethod
    def _pr_head_branch(report: InvestigationReport) -> str:
        diff = report.fix.diff if report.fix is not None else None
        return branch_name(report.incident.id, diff)

    @staticmethod
    def _build_pr_data(report: InvestigationReport) -> PullRequestData:
        if report.root_cause is None or report.fix is None:
            raise RuntimeError("cannot build PR data without a root cause and fix")
        location = report.root_cause.location
        fix = report.fix
        incident = report.incident
        evidence = (
            "\n".join(
                f"- [{item.source_system}/{item.kind}] {item.confidence:.0%}"
                for item in report.evidence
            )
            or "- (none recorded)"
        )
        files = "\n".join(f"- `{path}`" for path in fix.related_files) or "- (none reported)"
        description = (
            f"Auto-detected by PatchTheCode.\n\n"
            f"## Incident\n"
            f"- id: `{incident.id}`\n"
            f"- fingerprint: `{incident.fingerprint}`\n"
            f"- source: `{incident.source.system}/{incident.source.kind}`\n"
            f"- severity: `{incident.severity.value}`\n"
            f"- occurrences: {incident.occurrences}\n\n"
            f"## Root cause\n{report.root_cause.hypothesis}"
            f" (confidence {report.root_cause.confidence:.0%})\n\n"
            f"## Evidence\n{evidence}\n\n"
            f"## Fix\n{fix.summary}\n\n"
            f"## Files changed\n{files}\n\n"
            f"## Validation\n{Agent._validation_summary(report)}\n\n"
            f"## Proposed diff\n```diff\n{fix.diff}\n```"
        )
        return PullRequestData(
            repository=location.repository,
            title=f"[PatchTheCode] {incident.title[:60]}",
            base_branch=location.branch or "main",
            head_branch=Agent._pr_head_branch(report),
            description=description,
            diff=fix.diff,
            files=fix.related_files,
        )

    @staticmethod
    def _validation_summary(report: InvestigationReport) -> str:
        validation = report.validation
        if validation is None:
            return "pending"
        if validation.checks:
            return "\n".join(
                f"- {check.get('name', 'check')}: {check.get('status', 'unknown')}"
                for check in validation.checks
            )
        return "passed" if validation.passed else "failed"


def _overlay_location(root_cause: RootCause, discovered: CodeLocation | None) -> RootCause:
    """Fill missing repository coordinates from automatic discovery.

    The analyzer is authoritative for file/function when it found them; the
    discovered repository/branch/commit fill any gap (including the
    insufficient-evidence case, where the analyzer returns ``unknown``).
    """
    if discovered is None:
        return root_cause
    location = root_cause.location
    updates: dict[str, str | None] = {}
    if not location.repository or location.repository.strip().lower() == "unknown":
        updates["repository"] = discovered.repository
    for field in ("branch", "commit", "file_path", "function"):
        if getattr(location, field) is None and getattr(discovered, field) is not None:
            updates[field] = getattr(discovered, field)
    if not updates:
        return root_cause
    return root_cause.model_copy(update={"location": location.model_copy(update=updates)})