"""Root-cause analysis from collected evidence via the LLM.

Turns the evidence gathered for an incident into a RootCause hypothesis with
a resolved code location. When no evidence exists, the model is unreachable,
or the response is malformed, it returns an explicit low-confidence "need
more evidence" result instead of guessing.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import ValidationError

from patchthecode.domain.models import CodeLocation, Evidence, Incident, RootCause
from patchthecode.llm.gateway import LLMGateway
from patchthecode.llm.prompts import root_cause_prompt

logger = logging.getLogger(__name__)

INSUFFICIENT_HYPOTHESIS = "Insufficient evidence to form a root cause"


class RootCauseAnalyzer:
    """Form a root-cause hypothesis for an incident from its evidence."""

    def __init__(self, gateway: LLMGateway, min_confidence: float = 0.0) -> None:
        self.gateway = gateway
        self.min_confidence = max(0.0, min(1.0, min_confidence))

    async def analyze(
        self,
        incident: Incident,
        evidence: list[Evidence],
        history: dict | None = None,
        repository_hint: CodeLocation | None = None,
    ) -> RootCause:
        if not evidence:
            logger.info("no evidence for %s; returning insufficient-evidence result", incident.id)
            return self.insufficient(incident, reason="No evidence was collected for this incident.")
        service = (incident.raw.get("service") or None) if incident.raw else None
        messages = root_cause_prompt(
            incident.model_dump(mode="json"),
            [e.model_dump(mode="json") for e in evidence],
            service,
            history=history,
            repository_hint=repository_hint.model_dump(mode="json") if repository_hint else None,
        )
        try:
            data = await self.gateway.complete_json("investigation", messages)
        except Exception:  # noqa: BLE001 - never let a failing model produce a wrong answer
            logger.warning("root-cause analysis failed for %s; returning insufficient-evidence result", incident.id, exc_info=True)
            return self.insufficient(incident, reason="The reasoning model was unavailable.")
        try:
            cause = self._parse(data)
        except (ValueError, TypeError, ValidationError):  # noqa: PERF203
            logger.warning("root-cause analysis returned an invalid shape for %s", incident.id, exc_info=True)
            return self.insufficient(incident, reason="The model returned an invalid root cause.")
        if cause.confidence < self.min_confidence:
            logger.info(
                "root cause for %s has %.0f%% confidence, below the %.0f%% gate",
                incident.id,
                cause.confidence * 100,
                self.min_confidence * 100,
            )
            return self.insufficient(
                incident,
                reason=(
                    f"Root-cause confidence {cause.confidence:.0%} is below the "
                    f"required {self.min_confidence:.0%}."
                ),
            )
        return cause

    def insufficient(self, incident: Incident, reason: str) -> RootCause:
        return RootCause(
            location=CodeLocation(repository="unknown"),
            hypothesis=INSUFFICIENT_HYPOTHESIS,
            explanation=reason,
            confidence=0.0,
        )

    def _parse(self, data: dict[str, Any]) -> RootCause:
        confidence = float(data.get("confidence") or 0.0)
        confidence = max(0.0, min(1.0, confidence))
        hypothesis = data.get("hypothesis")
        if not isinstance(hypothesis, str) or not hypothesis.strip():
            raise ValueError("root cause needs a non-empty hypothesis")
        repository = _text(data.get("repository")) or "unknown"
        location = CodeLocation(
            repository=repository,
            branch=_text(data.get("branch")),
            commit=_text(data.get("commit")),
            file_path=_text(data.get("file_path")),
            function=_text(data.get("function")),
        )
        refs = data.get("evidence_refs")
        evidence_refs = [ref for ref in refs if isinstance(ref, str)] if isinstance(refs, list) else []
        return RootCause(
            location=location,
            explanation=_text(data.get("explanation")) or "",
            hypothesis=hypothesis.strip(),
            confidence=confidence,
            evidence_refs=evidence_refs,
        )


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None