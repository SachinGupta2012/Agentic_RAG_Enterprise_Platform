"""Opt-in lexical probes for locating a reviewed coverage gap without saving source text."""

from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class CoverageProbe:
    evidence: str
    answer: str
    part: str = ""
    stages: set[str] = field(default_factory=set)
    repair_limited: bool = False
    source: str = ""

    def observe(self, stage: str, text: str) -> None:
        needle = (
            self.part
            if stage == "part"
            else self.answer
            if stage in {"draft", "verified"}
            else self.evidence
        )
        if not needle:
            return
        haystack = " ".join(text.casefold().split())
        phrase = " ".join(needle.casefold().split())
        if haystack == phrase if stage == "part" else phrase in haystack:
            self.stages.add(stage)

    def finding(self) -> str:
        if "verified" in self.stages:
            return "answer_anchor_verified"
        if self.part and "part" not in self.stages:
            return "check_request_decomposition"
        if "candidate" not in self.stages:
            if "mmr" in self.stages:
                return "check_reranking"
            if "fused" in self.stages:
                return "check_diversification"
            return "evidence_anchor_not_retrieved"
        if "delivered" not in self.stages:
            return "check_context_selection"
        if "draft" in self.stages:
            return "check_claim_validation"
        return "check_generation_coverage"


coverage_probes: ContextVar[tuple[CoverageProbe, ...]] = ContextVar("coverage_probes", default=())


def observe_coverage(stage: str, text: str, source: str = "") -> None:
    for probe in coverage_probes.get():
        if not probe.source or probe.source == source:
            probe.observe(stage, text)


def record_limited_repair() -> None:
    for probe in coverage_probes.get():
        probe.repair_limited = True
