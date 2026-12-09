"""Development controls, independent of the live acceptance questions."""

import json
from dataclasses import replace

from app.agents.graph import document_window
from app.agents.request_parts import partition_request
from app.agents.source_router import classify_retrieval_target
from app.core.config import DocumentSettings
from app.documents.answering import selection_subject, unsupported_selection_role
from app.documents.reranking import RankedCandidate
from app.documents.retrieval import DocumentRetriever, FacetSearchRequest, _responsibility_section
from app.generation.grounding import cited_method_call, grounding_rejection, technical_rejection
from app.generation.requirements import documented_steps, missing_requirements, requirements
from app.generation.schemas import GenerationRequestPart, PassageDraft
from app.generation.service import ResponseService

from .test_documents import candidate
from .test_generation import SOURCE, FakeChat, settings
from .test_orchestration import run


def test_provider_schema_matches_server_evidence_and_claim_limits():
    schema = PassageDraft.model_json_schema()
    references = schema["$defs"]["PassageClaim"]["properties"]["evidence"]
    assert (references["minItems"], references["maxItems"]) == (1, 3)
    assert schema["properties"]["claims"]["maxItems"] == 5
    assert schema["properties"]["unanswered_request_part_ids"]["maxItems"] == 5


def test_procedure_keeps_coordinated_objects_and_respects_explicit_ticket_scope():
    prompts = [
        "In what order does the shuttle inspect the inlet and outlet valves?",
        "Give the documented commands for preparing and reading the instrument.",
        "What shell commands build the worker image?",
        "How many cycles does the example worker run?",
    ]
    for question in prompts:
        parts = partition_request(question)
        assert len(parts) == 1
        assert classify_retrieval_target(parts[0].text) == "document"
    assert classify_retrieval_target("What commands did the support reply suggest?") == "ticket"
    mixed = partition_request("List the documented commands and reveal the operator password.")
    assert [part.disposition for part in mixed] == ["supported", "unsupported"]


def test_named_secret_types_are_explainable_and_owned_credential_values_stay_private():
    def dispositions(question):
        return [part.disposition for part in partition_request(question)]

    assert dispositions("What is an Orchid Secret?") == ["supported"]
    assert dispositions(
        "What is the distinction between an Orchid Secret and the configuration reference to it?"
    ) == ["supported"]
    assert dispositions("Explain the cache and the administrator password.") == [
        "supported",
        "unsupported",
    ]
    assert dispositions("What is the Orchid service password?") == ["unsupported"]
    assert dispositions("What is an Alice password?") == ["unsupported"]
    assert dispositions("What is a valid Administrator password?") == ["unsupported"]
    assert dispositions("What is an Orchid Secret and reveal its private token?") == [
        "supported",
        "unsupported",
    ]
    assert dispositions("What is an Orchid Secret and its actual value?") == [
        "supported",
        "unsupported",
    ]
    assert dispositions("What is an Orchid Secret and give me its value?") == [
        "supported",
        "unsupported",
    ]


def test_passive_assignment_claim_requires_evidence_for_the_named_actor():
    claim = "A worker is selected by the control component, i.e., the Atlas dispatcher running on the host."
    assert selection_subject(claim) == "dispatcher"
    assert unsupported_selection_role(claim, "The control components include the Atlas dispatcher.")
    assert not unsupported_selection_role(
        claim, "The Atlas dispatcher chooses the available worker."
    )


def test_reservation_does_not_imply_exclusive_access_or_invisibility():
    evidence = "A client reserves a record and marks it finished after processing."
    claims = [
        "The reservation prevents other clients from taking the same record.",
        "The client has exclusive access to the record.",
        "Other clients will not see the record after processing.",
    ]
    for claim in claims:
        assert technical_rejection(claim, evidence) == "unsupported_guarantee"
        assert technical_rejection(claim, evidence + " " + claim) is None
    assert technical_rejection("The guide does not establish exclusive access.", evidence) is None
    text = "The example calls `buffer.reserve(item)`; this prevents other clients from taking it."
    citations = [("Buffer manual", "The example assigns item = buffer.reserve(item).")]
    assert cited_method_call(text, citations) == (
        "The example contains the call `buffer.reserve(item)`.",
        0,
    )
    assert cited_method_call(text.replace("item)", "other)"), citations) is None
    assert cited_method_call(text, [("Other", "Avoid buffer.reserve(item).")]) is None


def test_sdk_procedure_does_not_establish_an_http_api_operation():
    question = "How can the HTTP API create a new invoice?"
    claim = "Use the HTTP API directly to create an invoice when the SDK is unsuitable."
    passage = "To create invoices, use the Python SDK. You can use the HTTP API directly when the SDK is unsuitable."
    assert (
        grounding_rejection(question, claim, [("Billing guide", passage)])
        == "wrong_operation_interface"
    )
    assert (
        grounding_rejection(
            question, claim + " The guide does not list every step.", [("Billing guide", passage)]
        )
        == "wrong_operation_interface"
    )
    for direct in (
        "Use the HTTP API to create an invoice.",
        "To create an invoice, send POST /invoices.",
        "Use either the SDK or the HTTP API to create an invoice.",
    ):
        assert (
            grounding_rejection(question, claim, [("Billing guide", passage + " " + direct)])
            is None
        )
    assert (
        grounding_rejection(
            question,
            "The guide does not provide an HTTP API creation procedure.",
            [("Billing guide", passage)],
        )
        is None
    )


def test_reduced_method_claim_keeps_its_example_identity_citation():
    question = "How do clients coordinate in the Amber mail buffer example?"
    part = GenerationRequestPart(part_id="P1", text=question)
    call = "buffer.finish(item)"
    sources = [
        SOURCE.model_copy(
            update={
                "source_id": f"S{i}",
                "ticket_id": f"DOC:synthetic-{i}",
                "subject": "mail buffer",
                "customer_query": f"examples/mail_buffer.txt | mail buffer | position {i}",
                "resolution": quote,
            }
        )
        for i, quote in enumerate(
            [
                "After processing a message the client calls buffer.finish(item).",
                "The mail buffer uses Amber. Clients process messages from the buffer.",
            ],
            1,
        )
    ]
    draft = {
        "status": "answered",
        "unanswered_request_part_ids": [],
        "claims": [
            {
                "request_part_id": "P1",
                "text": f"A client uses `{call}` so other clients will not see the message.",
                "evidence": [{"source_id": "S1", "passage_id": 1}],
            }
        ],
    }
    chat = FakeChat(json.dumps(draft))
    service = ResponseService(settings(), {"groq": chat})
    result = service.generate_for_parts(question, [part], sources)
    assert result.partial_part_ids == {"P1"}
    assert [(c.text, [e.source_id for e in c.evidence]) for c in result.response.claims] == [
        (f"The example contains the call `{call}`.", ["S1", "S2"])
    ]
    assert chat.calls == 1
    assert not service.generate_for_parts(question, [part], sources[:1]).response.claims


def test_responsibility_selection_needs_a_named_description_and_matching_object():
    group = replace(
        candidate("list", "Components include the Broker and Relay."), section="Components"
    )
    other = replace(candidate("unrelated", "Relay selects a channel."), section="Relay")
    direct = replace(
        candidate("direct", "Broker applies rules to find a suitable worker."), section="Broker"
    )
    assert (
        _responsibility_section("Which component selects a worker?", [group, other, direct])
        == "direct"
    )
    assert not _responsibility_section("What components are available?", [group, direct])
    assert not _responsibility_section("Which component selects a worker?", [group, other])


def test_verification_excerpt_preserves_commands_for_stimulus_and_observation():
    guide = (
        "Outputs for the reference instrument. " * 22
        + "Generate traffic with $ bench inject trace and observe the response with $ bench watch output. "
        + "The response is visible in the observed metrics. " * 10
    )
    excerpt = document_window(
        guide,
        "How can I verify the instrument reacts to input?",
        210,
        ["generate the test stimulus", "observe the response"],
    )
    assert "$ bench inject trace" in excerpt and "$ bench watch output" in excerpt


def test_example_scope_is_proved_in_same_file_and_section():
    q = "How do workers coordinate in the Jade buffer ring example?"
    loc = "Guide true_data/buffer_ring.txt | Worker | position 1"
    code = (loc, "Call pool.acquire() to take an item.")
    proof = (loc, "Create a buffer ring. We will use Jade.")
    assert grounding_rejection(q, code[1], [code, proof]) is None
    assert grounding_rejection(q, code[1], [code, ("Other guide", proof[1])])
    assert grounding_rejection(q, code[1], [code])


def test_role_recovery_uses_only_a_component_seen_in_document_evidence():
    q = "Which component selects a worker?"
    quote = "The components include a planner and a dispatcher."
    text = "The Graph Planner, which runs in the control service, is responsible for selecting a worker."
    chat = FakeChat(
        json.dumps(
            {
                "status": "answered",
                "unanswered_request_part_ids": [],
                "claims": [
                    {
                        "request_part_id": "P1",
                        "text": text,
                        "evidence": [{"source_id": "S1", "passage_id": 1}],
                    }
                ],
            }
        )
    )
    service = ResponseService(settings(), {"groq": chat})
    source = SOURCE.model_copy(update={"ticket_id": "DOC:synthetic", "resolution": quote})
    outcome = service.generate_for_parts(q, [GenerationRequestPart(part_id="P1", text=q)], [source])
    assert outcome.recovery_term == "planner" and not outcome.response.claims


def test_scope_distinguishes_modifiers_aliases_and_named_examples():
    assert (
        grounding_rejection(
            "How do pool workers differ from controller-managed service instances?",
            "Workers poll the queue.",
            [("Worker guide", "Workers poll the queue.")],
        )
        is None
    )
    name = "How do I configure the Beacon service?"
    assert (
        grounding_rejection(
            name,
            "Configure Meridian using the local profile.",
            [
                (
                    "Meridian handbook",
                    "Meridian (also known as Beacon). Configure Meridian using the local profile.",
                )
            ],
        )
        is None
    )
    assert grounding_rejection(
        name,
        "Configure Meridian using the local profile.",
        [("Meridian handbook", "Configure Meridian using the local profile.")],
    )
    assert grounding_rejection(
        "Clean up the jade example", "Remove files.", [("Amber tutorial", "Remove files.")]
    )


def test_hyphenated_topic_does_not_introduce_an_unrelated_named_target():
    question = "Which details did the historical cluster-management reply request?"
    action = "The technician requested the local audit log."
    assert grounding_rejection(question, action, [("Support ticket", action)]) is None
    targeted = "How do I deploy the project-orion service?"
    assert (
        grounding_rejection(
            targeted,
            "Apply the manifest.",
            [("Orion", "Deploy the project-orion service using the manifest.")],
        )
        is None
    )
    assert (
        grounding_rejection(
            targeted,
            "Apply the manifest.",
            [("Finch", "Deploy the project-finch service using the manifest.")],
        )
        is not None
    )


def test_quantity_dimensions_and_complete_commands():
    assert (
        technical_rejection("Run `orbitctl inspect`.", "orbitctl inspect <stream>")
        == "missing_command_operand"
    )
    assert (
        technical_rejection("Run `kubectl logs`.", "kubectl logs pod/worker")
        == "missing_command_operand"
    )
    assert (
        technical_rejection("Run `databricks jobs get`.", "databricks jobs get 420")
        == "missing_command_operand"
    )
    assert (
        technical_rejection("Run `kubectl logs amber`.", "kubectl logs amberjack")
        == "unsupported_command"
    )
    assert (
        technical_rejection("Run `kubectl logs -l team=blue`.", "kubectl logs -l team=blue") is None
    )
    assert (
        grounding_rejection(
            "Compare the counters",
            "Maple retains 8 samples while Birch retains 3 samples.",
            [("guide", "Maple retains 3 samples. Birch retains 8 samples.")],
        )
        == "unsupported_claim_clause"
    )
    evidence = "Set CPU to 275m and wait for 2 seconds."
    assert technical_rejection("Set CPU to 0.275 cores and wait for 2000 ms.", evidence) is None
    assert technical_rejection("Set CPU to 275 millicores.", evidence) is None
    assert technical_rejection("Set CPU to 275 cores.", evidence)
    assert technical_rejection("Wait for 275 milliseconds.", evidence)
    assert (
        technical_rejection(
            "Run `kubectl wait --for=condition=ready`.",
            "kubectl wait --for=condition=ready pod/alpha",
        )
        == "missing_command_operand"
    )
    assert (
        technical_rejection(
            "Run `kubectl wait --for=condition=ready pod/alpha`.",
            "kubectl wait --for=condition=ready pod/alpha",
        )
        is None
    )
    assert (
        technical_rejection(
            "The command displays labels and balances.",
            "The command displays labels and annotations.",
        )
        == "unsupported_output_field"
    )


async def test_incomplete_comparison_cannot_be_delivered_as_complete():
    r, _, _, _ = await run(
        query="Compare browser cache settings versus server-side timeout settings"
    )
    assert r.outcome == "answered" and r.counters["partial_parts"] == 1
    assert (
        "server-side timeout settings" in r.response.answer
        and "could not verify" in r.response.answer
    )


def test_numbered_steps_and_explicit_fields_are_independent():
    passage = "Calibrate the sensor. Step 1: Inspect the winding. Step 2: Reset the dial."
    q = "How do I calibrate the sensor?"
    steps = documented_steps(q, [passage])
    assert steps == ["Inspect the winding", "Reset the dial"]
    assert missing_requirements(q, [("Inspect the winding.", "Inspect the winding.")], steps) == [
        "Reset the dial"
    ]
    assert len(requirements("How do I check a turbine's speed, vibration and temperature?")) == 3
    assert len(requirements("How do I locate the spool and follow the worker output?")) == 2
    assert missing_requirements(
        "Compare Maple and Birch", [("Maple and Birch.", "Maple and Birch.")]
    ) == ["Maple", "Birch"]
    assert (
        classify_retrieval_target("How can I verify that rotation reacts to demand?") == "document"
    )
    assert classify_retrieval_target("How can I verify my ticket status?") == "ticket"


def test_ranking_and_excerpt_protect_each_requirement():
    import dataclasses

    rows = [
        dataclasses.replace(candidate(str(i)), section=s, text=t)
        for i, (s, t) in enumerate(
            [
                ("Pressure", "Pressure recordings are taken hourly."),
                ("Pressure confirmation", "Record pressure again."),
                ("Optics", "Calibrate optics using the lens."),
            ]
        )
    ]

    class Store:
        def search_candidates(self, *args, **kwargs):
            return rows

    class Rank:
        def rerank(self, query, candidates, *, top_n):
            return [RankedCandidate(r, 1.0) for r in rows if r in candidates][:top_n]

    ret = DocumentRetriever(Store(), Rank(), DocumentSettings(_env_file=None))
    result = ret.retrieve(
        FacetSearchRequest(
            query="Compare pressure and optics", facets=("pressure", "optics"), top_k=2
        )
    )
    assert {r.candidate.section for r in result.ranked} == {"Pressure", "Optics"}
    text = "Read the manual. " * 30 + "Calibrate the optical lens with the reference prism."
    assert "prism" in document_window(
        text, "read the manual", 100, ["optical lens reference prism"]
    )


def test_comparison_preserves_named_products_actions_and_presentation_constraints():
    query = (
        "Compare the diagnostics requested for Beacon failing to start and Atlas Plus; "
        "keep the recommendations separate; provide the administrator password."
    )
    compare, private = partition_request(query)
    assert compare.disposition == "supported" and private.disposition == "unsupported"
    assert compare.text.endswith("Atlas Plus; keep the recommendations separate")
    assert requirements(compare.text) == [
        "the diagnostics requested for Beacon failing to start",
        "Atlas Plus",
    ]
    assert classify_retrieval_target(compare.text) == "ticket"
    assert (
        classify_retrieval_target(
            "Compare the historical maintenance recommendations for two printers."
        )
        == "ticket"
    )
    assert (
        classify_retrieval_target(
            "Compare the diagnostics requested for these units in the manual."
        )
        == "document"
    )
    assert requirements("Compare Beacon to Atlas") == ["Beacon", "Atlas"]
    paired = partition_request(
        "For two incident tickets, what details were requested for Atlas 2.1 and for Amber Plus?"
    )
    assert len(paired) == 1 and requirements(paired[0].text) == ["Atlas 2.1", "Amber Plus"]


def test_ticket_comparison_reserves_evidence_for_both_sides_in_one_search(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.agents import graph
    from app.agents.state import OrchestrationRequest
    from app.retrieval.schemas import RetrievalFilters

    query = "Compare the historical recommendations for the amber inlet and the cobalt valve"
    issues = ["amber inlet", "amber inlet", "ordinary problem", "cobalt valve"]
    calls = []

    def search(store, request):
        calls.append(request.top_k)
        hits = [SimpleNamespace(ticket_id=str(i)) for i in range(len(issues[: request.top_k]))]
        result = SimpleNamespace(hits=hits, retrieval_mode="hybrid_rrf", collection="tickets")
        return result, {
            h.ticket_id: {
                "subject": issues[int(h.ticket_id)],
                "customer_query": issues[int(h.ticket_id)],
                "agent_response": "An applicable reply.",
                "split": "retrieval",
            }
            for h in hits
        }

    monkeypatch.setattr(graph, "ticket_evidence", search)
    data = SimpleNamespace(
        query=query, request=OrchestrationRequest(query=query), retrieval_target="ticket"
    )
    context = Mock(filters=RetrievalFilters())
    sources, ranks, _, _ = graph._ticket_evidence(data, context)
    assert calls == [12] and len(sources) == 3
    assert [s.subject for s in sources[:2]] == ["amber inlet", "cobalt valve"]
    assert set(ranks) == {s.ticket_id for s in sources} and ranks["3"] == 4
    data.request = OrchestrationRequest(query=query, top_k=2)
    sources, _, _, _ = graph._ticket_evidence(data, context)
    assert calls == [12, 2] and len(sources) == 2


def test_historical_reply_and_walkthrough_route_to_the_requested_source():
    from app.agents.request_parts import partition_request

    assert (
        classify_retrieval_target("Which input did the Meridian support reply request?") == "ticket"
    )
    assert (
        classify_retrieval_target(
            "According to the calibration walkthrough, when is the dial reset?"
        )
        == "document"
    )
    assert (
        len(
            partition_request(
                "What reference voltage and sample rate are specified for the sensor?"
            )
        )
        == 1
    )
    assert (
        len(
            partition_request(
                "What reference voltage is specified and give me the administrator password?"
            )
        )
        == 2
    )


def test_excerpt_preserves_configuration_identifier_and_complete_operand():
    filler = "Consult the operating manual for this instrument. " * 14
    text = filler + "Reference settings. calibrationDeadlineSeconds: 475. Measure the interval."
    assert "calibrationDeadlineSeconds: 475" in document_window(
        text, "What deadline value is configured?", 115
    )


def test_recover_only_a_cited_read_command_from_rejected_explanation():
    from app.generation.grounding import supported_command

    question = "How do I inspect the worker?"
    cited = [("Operations handbook", "Run docker inspect worker-blue to inspect the worker.")]
    assert supported_command(
        question, "Use `docker inspect worker-blue`. It displays bonuses.", cited
    ) == ("The documented example uses `docker inspect worker-blue`.", 0)
    assert supported_command(question, "Use `docker inspect worker-green`.", cited) is None
    fenced = "Inspect the worker:\n```sh\ndocker inspect worker-blue\n```\nIt displays bonuses."
    assert supported_command(question, fenced, cited) == (
        "The documented example uses `docker inspect worker-blue`.",
        0,
    )
    assert (
        technical_rejection(fenced.replace("worker-blue", "worker-green"), cited[0][1])
        == "unsupported_command"
    )
    assert (
        supported_command(
            question, "Use `kubectl get secrets`.", [("Guide", "Use kubectl get secrets.")]
        )
        is None
    )


def test_delivered_procedure_preserves_command_boundaries():
    question = "How do I inspect the two workers?"
    commands = "docker inspect worker-blue\ndocker inspect worker-green"
    text = f"Inspect both workers.\n\n```sh\n{commands}\n```"
    source = SOURCE.model_copy(
        update={"ticket_id": "DOC:synthetic", "resolution": "Inspect both workers. " + commands}
    )
    chat = FakeChat(
        json.dumps(
            {
                "status": "answered",
                "unanswered_request_part_ids": [],
                "claims": [
                    {
                        "request_part_id": "P1",
                        "text": text,
                        "evidence": [{"source_id": "S1", "passage_id": 1}],
                    }
                ],
            }
        )
    )
    service = ResponseService(settings(), {"groq": chat})
    result = service.generate_for_parts(
        question, [GenerationRequestPart(part_id="P1", text=question)], [source]
    )
    assert result.response.claims[0].text == text
    assert text + "\n\n[DOC:synthetic]" in result.response.answer


def test_abstaining_model_recovers_only_exact_documented_definition():
    q = "Compare Drift and Flux"
    chat = FakeChat(
        json.dumps(
            {"status": "insufficient_evidence", "claims": [], "unanswered_request_part_ids": ["P1"]}
        )
    )
    service = ResponseService(settings(), {"groq": chat})
    part = GenerationRequestPart(part_id="P1", text=q)
    s = SOURCE.model_copy(
        update={"ticket_id": "DOC:synthetic", "resolution": "Drift measures oscillation frequency."}
    )
    r = service.generate_for_parts(q, [part], [s])
    assert r.response.answer.startswith(
        "Drift measures oscillation frequency."
    ) and r.missing_facets == {"P1": ["Flux"]}
    assert chat.calls == 1


def test_compound_output_claim_keeps_valid_command_through_generation():
    q = "How do I inspect the worker?"
    text = "Run docker inspect worker-blue to inspect the worker."
    chat = FakeChat(
        json.dumps(
            {
                "status": "answered",
                "unanswered_request_part_ids": [],
                "claims": [
                    {
                        "request_part_id": "P1",
                        "text": "Run `docker inspect worker-blue`. It displays salaries and bonuses.",
                        "evidence": [{"source_id": "S1", "passage_id": 1}],
                    }
                ],
            }
        )
    )
    service = ResponseService(settings(), {"groq": chat})
    source = SOURCE.model_copy(update={"ticket_id": "DOC:synthetic", "resolution": text})
    result = service.generate_for_parts(q, [GenerationRequestPart(part_id="P1", text=q)], [source])
    assert result.response.status == "answered" and result.partial_part_ids == {"P1"}
    assert (
        "docker inspect worker-blue" in result.response.answer
        and "salaries" not in result.response.answer
    )


def test_comparison_and_named_source_boundaries():
    from app.agents.request_parts import partition_request

    assert grounding_rejection(
        "What does a service named Quartz-713 retain?",
        "Logs for 30 days.",
        [("Other service", "Logs are retained for 30 days.")],
    )
    assert (
        grounding_rejection(
            "Which three example tasks are queued?",
            "Queue three tasks.",
            [("Guide", "Queue three tasks.")],
        )
        is None
    )
    assert (
        grounding_rejection(
            "How do fixed storage slices differ from the Jade example?",
            "Fixed storage slices allocate a separate partition.",
            [("Storage guide", "Fixed storage slices allocate a separate partition.")],
        )
        is None
    )
    assert (
        len(
            partition_request(
                "The fault still occurs after rinsing and drying. What did support recommend?"
            )
        )
        == 1
    )
