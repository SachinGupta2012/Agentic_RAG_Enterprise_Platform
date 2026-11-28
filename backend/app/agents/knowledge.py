"""Optional knowledge proposals built after the live response graph has finished."""

from __future__ import annotations

import hashlib
import json

from app.agents.state import KnowledgeProposal
from app.generation.schemas import ResponseResult


def build_knowledge_proposal(response: ResponseResult) -> KnowledgeProposal:
    by_id = {source.source_id: source.ticket_id for source in response.sources}
    tickets = sorted(
        {
            by_id[evidence.source_id]
            for claim in response.claims
            for evidence in claim.evidence
            if evidence.source_id in by_id
        }
    )
    key = hashlib.sha256(
        json.dumps([tickets, response.prompt_version], sort_keys=True).encode()
    ).hexdigest()
    return KnowledgeProposal(proposal_id=key, ticket_ids=tickets)
