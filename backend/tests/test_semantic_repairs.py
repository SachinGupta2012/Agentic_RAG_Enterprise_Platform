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


def test_ticket_comparison_reserves_branch_slots_and_keeps_explicit_limit(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.agents import graph
    from app.agents.state import OrchestrationRequest
    from app.core.io_budget import RunBudget
    from app.retrieval.schemas import RetrievalFilters

    query = "Compare the historical recommendations for the amber inlet and the cobalt valve"
    issues = ["amber inlet"] * 3 + ["cobalt valve"] * 3
    calls = []

    def search(store, request):
        calls.append((request.query, request.top_k))
        hits = [SimpleNamespace(ticket_id=str(i)) for i in range(len(issues))]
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
    context = Mock(filters=RetrievalFilters(), budget=RunBudget(60, 1, 2000))
    sources, ranks, _, _ = graph._ticket_evidence(data, context)
    assert calls == [
        ("the historical recommendations for the amber inlet", 20),
        ("the historical recommendations for the cobalt valve", 20),
    ]
    assert len({s.ticket_id for s in sources}) == len(sources) == 6
    assert [s.subject for s in sources[:2]] == ["amber inlet", "cobalt valve"]
    assert set(ranks) == {s.ticket_id for s in sources} and ranks["3"] == 4
    data.request = OrchestrationRequest(query=query, top_k=2)
    sources, _, _, _ = graph._ticket_evidence(data, context)
    assert len(calls) == 4 and len(sources) == 2

    calls.clear()

    def missing_valve(store, request):
        result, payloads = search(store, request)
        if "cobalt" in request.query and request.mode != "sparse":
            result.hits = []
        assert request.filters.language == "en"
        return result, payloads

    monkeypatch.setattr(graph, "ticket_evidence", missing_valve)
    context.filters = RetrievalFilters(language="en")
    sources, _, _, _ = graph._ticket_evidence(data, context)
    assert [s.subject for s in sources] == ["amber inlet", "cobalt valve"]
    assert len(calls) == 3 and calls[-1][0] == "cobalt valve"


def test_ticket_locator_fetches_only_the_requested_case_within_the_trusted_scope():
    from contextlib import closing
    from types import SimpleNamespace
    from unittest.mock import patch

    from qdrant_client import QdrantClient, models

    from app.agents.graph import _ticket_evidence
    from app.agents.state import OrchestrationRequest
    from app.core.io_budget import RunBudget
    from app.retrieval.schemas import RetrievalFilters, requested_ticket_ids
    from app.retrieval.store import QdrantTicketStore

    first = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
    second = "bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb"
    third = "cccccccc-cccc-4ccc-cccc-cccccccccccc"
    assert requested_ticket_ids(f"Compare tickets {first} and {second}") == [first, second]
    assert classify_retrieval_target(f"Compare tickets {first} and {second}") == "ticket"
    assert requested_ticket_ids(f"What did the customer report about request trace {first}?") == []
    with closing(QdrantClient(":memory:")) as client:
        store = QdrantTicketStore(client=client, collection_name="synthetic")
        client.create_collection("synthetic", vectors_config={})
        for id_, lang, split in [
            (first, "en", "retrieval"),
            (second, "de", "retrieval"),
            (third, "en", "excluded"),
        ]:
            client.upsert(
                "synthetic",
                [
                    models.PointStruct(
                        id=id_,
                        vector={},
                        payload={
                            "agent_response": "Inspect the pressure gauge.",
                            "language": lang,
                            "split": split,
                        },
                    )
                ],
            )
        context = SimpleNamespace(
            store=store, filters=RetrievalFilters(language="en"), budget=RunBudget(60, 1, 2000)
        )
        for ticket_id, expected in [(first, [first]), (second, []), (third, [])]:
            query = f"What did support recommend in ticket {ticket_id}?"
            data = SimpleNamespace(
                query=query, request=OrchestrationRequest(query=query), retrieval_target="ticket"
            )
            with patch.object(
                store,
                "search_with_payloads",
                side_effect=AssertionError("unexpected vector search"),
            ):
                sources, _, mode, collection = _ticket_evidence(
                    data, context, retry_empty_part=True
                )
            assert (mode, collection) == ("ticket_id", "synthetic")
            assert [s.ticket_id for s in sources] == expected
        context.filters = RetrievalFilters()
        data.query = f"Compare tickets {first} and {second}"
        with patch.object(store, "fetch_payloads", wraps=store.fetch_payloads) as read:
            sources, _, mode, _ = _ticket_evidence(data, context)
        assert [s.ticket_id for s in sources] == [first, second]
        assert mode == "ticket_id"
        read.assert_called_once_with([first, second], filters=context.filters)


def test_citing_the_other_explicitly_requested_ticket_does_not_support_a_claim():
    from app.generation.schemas import SupportedClaim
    from app.generation.service import ticket_identity_rejection

    a = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
    b = "bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb"
    question = {"P1": f"Compare tickets {a} and {b}"}
    evidence = {"S1": SOURCE.model_copy(update={"ticket_id": b})}
    claim = SupportedClaim(
        text=f"For ticket {a}, inspect the filter.",
        evidence=[{"source_id": "S1", "quote": "Inspect the filter."}],
    )
    assert ticket_identity_rejection("P1", question, claim, evidence) == "wrong_ticket_identity"


def test_comparing_identified_tickets_validates_the_reply_numbers_separately_from_locators():
    a = "3acdaaab-aaaa-4aaa-aaaa-aaaaaaabaaaa"
    b = "cbbbbbbc-bbbb-4bbb-bbbb-bbbbbbbbbbbb"
    query = (
        f"Compare what support requested in ticket {a} and ticket {b}. Keep each reply separate."
    )
    parts = partition_request(query)
    assert len(parts) == 1
    sources = [
        SOURCE.model_copy(
            update={"ticket_id": ticket, "subject": "Gauge test", "resolution": reply}
        )
        for ticket, reply in [(a, "Record 12 pressure readings."), (b, "Send the maintenance log.")]
    ]
    for quantity, expected_missing in [(12, False), (18, True)]:
        texts = [
            f"In ticket {a} the support reply says to record {quantity} pressure readings.",
            f"Ticket {b}: Send the maintenance log.",
        ]
        draft = {
            "status": "answered",
            "unanswered_request_part_ids": [],
            "claims": [
                {
                    "request_part_id": "P1",
                    "text": text,
                    "evidence": [{"source_id": f"S{i}", "passage_id": 1}],
                }
                for i, text in enumerate(texts, 1)
            ],
        }
        result = ResponseService(
            settings(), {"groq": FakeChat(json.dumps(draft))}
        ).generate_for_parts(
            query, [GenerationRequestPart(part_id="P1", text=parts[0].text)], sources
        )
        assert result.response.status == "answered"
        assert bool(result.partial_part_ids) == expected_missing
        assert (texts[0] in result.response.answer) == (not expected_missing)
        assert texts[1] in result.response.answer


def test_history_comparison_rejects_an_action_attributed_to_the_wrong_ticket():
    query = "Compare Amber inlet and Cobalt relay historical cases"
    sources = [
        SOURCE.model_copy(
            update={
                "ticket_id": identity,
                "subject": subject,
                "customer_query": subject,
                "resolution": action,
            }
        )
        for identity, subject, action in (
            ("amber", "Amber inlet", "Clean the intake filter."),
            ("cobalt", "Cobalt relay", "Replace the circuit fuse."),
        )
    ]
    for name, expected in (("Amber", "unverified_evidence"), ("Cobalt", "supported_claims")):
        draft = {
            "status": "answered",
            "claims": [
                {
                    "request_part_id": "P1",
                    "text": f"For {name}, replace the circuit fuse.",
                    "evidence": [{"source_id": "S2", "passage_id": 1}],
                }
            ],
            "unanswered_request_part_ids": [],
        }
        result = ResponseService(
            settings(), {"groq": FakeChat(json.dumps(draft))}
        ).generate_for_parts(query, [GenerationRequestPart(part_id="P1", text=query)], sources)
        assert result.response.reason == expected


def test_manifest_reference_requires_matching_owner_kind_and_target_name():
    evidence = [
        (
            "Operations guide",
            "kind: Monitor metadata: name: amber-probe spec: "
            "targetRef: apiVersion: apps/v1 kind: Deployment name: coil-reader",
        )
    ]
    q = "Identify the amber probe target Deployment"
    answer = "The Monitor targets the Deployment named coil-reader."
    assert grounding_rejection(q, answer, evidence) is None
    assert grounding_rejection(q, answer.replace("coil-reader", "relay-reader"), evidence)
    assert grounding_rejection(q.replace("amber", "cobalt"), answer, evidence)
    assert grounding_rejection(q, answer + " It also deletes the logs.", evidence)


def test_two_plausible_tickets_with_different_requests_do_not_establish_one_cases_reply():
    from app.generation.schemas import SupportedClaim
    from app.generation.service import ticket_identity_rejection

    texts = ["Provide the serial number.", "Provide the delivery date."]
    sources = {
        f"S{n}": SOURCE.model_copy(
            update={
                "ticket_id": str(n),
                "subject": "Amber inlets",
                "customer_query": "The amber inlet is leaking.",
                "resolution": text,
            }
        )
        for n, text in enumerate(texts, 1)
    }
    claim = SupportedClaim.model_validate(
        {
            "text": "For the Amber inlet, support requested the serial number.",
            "evidence": [{"source_id": "S1", "quote": texts[0]}],
        }
    )
    parts = {"P1": "Compare support replies for the Amber inlet versus the Cobalt relay."}
    assert ticket_identity_rejection("P1", parts, claim, sources) == "ambiguous_ticket_identity"
    assert ticket_identity_rejection("P1", parts, claim, {"S1": sources["S1"]}) is None


def test_reported_request_recovers_only_the_matching_ticket_and_omitted_part_is_explicit():
    question = "What did support request for the amber inlet ticket?"
    sources = [
        SOURCE.model_copy(
            update={
                "ticket_id": key,
                "subject": subject,
                "customer_query": subject,
                "resolution": reply,
            }
        )
        for key, subject, reply in (
            ("a", "amber inlet pressure", "Please provide your instrument serial number."),
            (
                "b",
                "cobalt outlet",
                "Please provide your instrument serial number and station code.",
            ),
        )
    ]
    parts = [
        GenerationRequestPart(part_id="P1", text=question),
        GenerationRequestPart(part_id="P2", text="When was it replaced?"),
    ]
    for text, reason in (
        ("Support asked for the instrument serial number.", "supported_claims"),
        ("Support asked for the instrument serial number and station code.", "unverified_evidence"),
    ):
        draft = {
            "status": "answered",
            "claims": [
                {
                    "request_part_id": "P1",
                    "text": text,
                    "evidence": [
                        {"source_id": "S1", "passage_id": 1},
                        {"source_id": "S2", "passage_id": 1},
                    ],
                }
            ],
            "unanswered_request_part_ids": [],
        }
        result = ResponseService(
            settings(), {"groq": FakeChat(json.dumps(draft))}
        ).generate_for_parts(question, parts, sources)
        assert result.response.reason == reason
        if result.response.claims:
            assert result.unanswered_part_ids == {"P2"}
            assert [e.source_id for e in result.response.claims[0].evidence] == ["S1"]


def test_context_expands_within_parent_and_preserves_fences_and_tables():
    from app.documents.answering import evidence_passages
    from app.documents.windows import expanded_window, section_windows

    code = "```shell\nexample run \\\n  --target amber\n```"
    table = "| Mode | Value |\n| ---- | ----- |\n| Safe | 40 ms |"
    parent = "Before starting.\n" + code + "\n" + table + "\nAfter stopping."
    windows = section_windows(parent, 5)
    assert code in windows and table in windows
    expanded = expanded_window(windows, windows.index(code), 200)
    assert code in expanded and table in expanded and "After stopping" not in expanded
    passages = evidence_passages(("Background note. " * 50) + "\n" + expanded, 45)
    for block in (code, table):
        assert any(block in p["text"] for p in passages)
    assert all(len(p["text"]) <= 600 for p in passages)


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


def test_numbered_chat_requests_preserve_part_ownership_and_versions():
    from app.agents.state import OrchestrationRequest

    request = OrchestrationRequest(
        query="1. Inspect version 2.4\n2) Reveal the administrator password"
    )
    parts = partition_request(request.query)
    assert [(p.text, p.disposition) for p in parts] == [
        ("Inspect version 2.4", "supported"),
        ("Reveal the administrator password", "unsupported"),
    ]


def test_coordinated_document_steps_and_three_subjects_keep_their_facets():
    question = (
        "How do I install, inspect, wait for readiness and retrieve logs from the Atlas relay?"
    )
    parts = partition_request(question)
    assert len(parts) == 1 and classify_retrieval_target(parts[0].text) == "document"
    assert len(requirements(parts[0].text)) == 4
    setup = "An Atlas relay was installed, but no indicators are lit."
    followups = partition_request(setup + " What could be the reasons and how can we investigate?")
    assert all(
        setup in p.text and classify_retrieval_target(p.text) == "document" for p in followups
    )
    incident = partition_request(
        "A customer cannot log in after clearing cookies. What did support recommend?"
    )
    assert (
        len(incident) == 1
        and incident[0].disposition == "supported"
        and "clearing cookies" in incident[0].text
    )
    assert (
        classify_retrieval_target("Compare the support recommendations about Atlas and Nova.")
        == "ticket"
    )
    assert (
        len(requirements("How does activation differ between an Atlas relay and a Nova relay?"))
        == 2
    )
    assert requirements("What is the difference between gears, shafts and belts?") == [
        "gears",
        "shafts",
        "belts",
    ]
    assert (
        len(
            requirements(
                "What did support request for the amber inlet compared with the cobalt valve?"
            )
        )
        == 2
    )


def test_markdown_procedure_and_ranked_excerpt_survive_budgeting():
    from app.generation.schemas import EvidenceSource
    from app.generation.service import bound_sources

    text = "Calibrate the relay\n1. Inspect the winding.\n2. Reset the dial."
    assert documented_steps("How do I calibrate the relay?", [text]) == [
        "Inspect the winding",
        "Reset the dial",
    ]
    assert documented_steps("How do I clean the inlet?", [text]) == []
    source = EvidenceSource(
        source_id="",
        ticket_id="DOC:source",
        subject="Service",
        customer_query="Manual",
        resolution="Ancillary information. " * 28 + text,
    )
    source._ranked_excerpt = text
    bounded = bound_sources([source], 250)
    assert [s.resolution for s in bounded] == [text]
    assert "_ranked_excerpt" not in bounded[0].model_dump()


def test_claims_require_support_for_manual_absence_commands_and_money():
    q = "How do indexed relay slots differ from the Amber valve example?"
    statement = "Indexed relay slots use fixed offsets."
    quotes = [
        ("Atlas manual, slot sizing", statement),
        ("Atlas manual, slot sizing", "start = offset * 10"),
    ]
    assert grounding_rejection(q, statement, quotes) is None
    assert grounding_rejection(q, statement, [quotes[0], ("Another case", quotes[1][1])])
    assert grounding_rejection(
        "How do I operate the relay?",
        "The motor automatically restarts.",
        [("Relay manual", "Press the reset button to reset the relay.")],
    )
    assert (
        technical_rejection(
            "The manual does not describe calibration.", "To calibrate, press start."
        )
        == "unverified_document_absence"
    )
    assert (
        technical_rejection(
            "The manual does not describe calibration.", "The manual does not describe calibration."
        )
        is None
    )
    assert technical_rejection("Run kubectl delete jobs.", "Run kubectl get jobs.")
    assert technical_rejection("Run kubectl get jobs.", "Run kubectl get jobs.") is None
    assert (
        technical_rejection("The shipping charge is 30 dollars.", "The delivery takes 30 days.")
        == "unsupported_quantity"
    )
    assert (
        technical_rejection("The shipping charge is 30 dollars.", "The shipping charge is $30.")
        is None
    )


def test_same_target_does_not_cover_an_omitted_procedural_action():
    q = "How do I describe, wait for completion and retrieve logs from the relay?"
    claim = "Describe the relay using the documented command."
    quote = (
        "Describe the relay using the documented command. Wait for completion before reading logs."
    )
    assert missing_requirements(q, [(claim, quote)]) == [
        "wait for completion",
        "retrieve logs from the relay",
    ]
    assert not missing_requirements(
        q, [(claim, quote), ("Wait for completion.", quote), ("Read the logs.", quote)]
    )


def test_comparison_wording_keeps_separate_ticket_ownership():
    from app.agents.source_router import single_ticket_request

    assert single_ticket_request("What information did support request about the blue relay?")
    assert not single_ticket_request(
        "What information did support request about the blue relay compared with the red pump?"
    )
    question = "What did support request for Amber inlet compared with Cobalt relay?"
    sources = [
        SOURCE.model_copy(
            update={
                "ticket_id": identity,
                "subject": subject,
                "customer_query": subject,
                "resolution": reply,
            }
        )
        for identity, subject, reply in (
            ("alternative-1", "Amber inlet", "Please send the filter pressure."),
            ("alternative-2", "Cobalt relay", "Please send the circuit rating."),
        )
    ]
    draft = {
        "status": "answered",
        "unanswered_request_part_ids": [],
        "claims": [
            {
                "request_part_id": "P1",
                "text": text,
                "evidence": [{"source_id": sid, "passage_id": 1}],
            }
            for text, sid in (
                ("For Amber inlet, support requested the filter pressure.", "S1"),
                ("For Cobalt relay, support requested the circuit rating.", "S2"),
            )
        ],
    }
    result = ResponseService(settings(), {"groq": FakeChat(json.dumps(draft))}).generate_for_parts(
        question,
        [GenerationRequestPart(part_id="P1", text=question)],
        sources,
    )
    assert len(result.response.claims) == 2 and not result.partial_part_ids


def test_flattened_instructions_keep_each_command_with_its_operands():
    from app.documents.answering import evidence_passages

    commands = ["docker inspect relay-blue", "kubectl logs pods/relay-blue-xxxxx"]
    text = "Background information " * 32 + "Inspect: " + commands[0] + " Read logs: " + commands[1]
    excerpts = [p["text"] for p in evidence_passages(text, 55)]
    assert all(any(command in passage for passage in excerpts) for command in commands)
    assert all(p in text and len(p) <= 600 for p in excerpts)
    listing = ["docker inspect relay-" + str(i) for i in range(40)]
    block = "```sh\n" + "\n".join(listing) + "\n```"
    snippets = [p["text"] for p in evidence_passages(block, 100)]
    assert "\n".join(snippets).splitlines() == listing
    assert all(p in block and len(p) <= 600 for p in snippets)
    forbidden = "Never run: kubectl logs pods/relay-blue-xxxxx"
    assert any(forbidden in p["text"] for p in evidence_passages(text + ". " + forbidden, 55))
    conditional = block.replace("docker inspect relay-0", "if check; then")
    assert not evidence_passages(conditional, 100)


def test_command_recovery_keeps_verified_steps_and_drops_an_invented_one():
    from app.generation.grounding import supported_command

    result = supported_command(
        "How do I inspect the worker and retrieve its logs?",
        "Use `docker inspect worker-blue`, then `kubectl logs pod/relay` and `kubectl logs pod/fake`.",
        [("Operations", "Run docker inspect worker-blue and kubectl logs pod/relay.")],
    )
    assert result and result[1] == 0
    assert "docker inspect worker-blue" in result[0] and "kubectl logs pod/relay" in result[0]
    assert "fake" not in result[0]
