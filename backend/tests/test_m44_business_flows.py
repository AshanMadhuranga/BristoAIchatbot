# ruff: noqa: F811
"""Permanent fictional business-flow regressions; guarded test database only."""

import importlib.util
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.orm import Session
from test_conversation_intelligence import (  # noqa: F401 -- imported PostgreSQL fixtures
    FactProvider,
    catalogue,
    conversation_mode,
    databases,
    engine,
    inbound,
    next_message,
    publish_fact,
    retrieve,
    state_for,
    understanding,
    unit_vector,
    webhook_database,
)

from app.integrations.ai import (
    AIProviderError,
    MockAIProvider,
    MockEmbeddingProvider,
    Source,
)
from app.integrations.conversation import (
    ApprovedFact,
    ConversationDraft,
    ConversationUnderstanding,
    FactualClaim,
)
from app.models.domain import AIProcessing, KnowledgeDocument, Message, ProductVariant
from app.services.ai_orchestration import process_message, set_staff_owned
from app.services.demo_catalogue import identifier
from app.services.fact_grounding import grounded_conversation_answer
from app.services.knowledge_lifecycle import create_revision, transition_revision
from app.services.knowledge_retrieval import EmptyRetriever, index_document
from app.services.product_catalog import approve_variant


def publish_fictional_revision(
    catalogue, quote, *, language="en", variant_id=None, kind="warranty", facts=None
):
    _, admin, _, actor = catalogue
    with Session(admin) as session, session.begin():
        doc = KnowledgeDocument(title="FICTIONAL review evidence", is_test_data=True)
        session.add(doc)
        session.flush()
        revision = create_revision(
            session,
            doc.id,
            actor,
            contents=[quote],
            kind=kind,
            market="LK",
            language=language,
            variant_id=variant_id,
            valid_from=datetime.now(UTC) - timedelta(days=1),
            provenance="FICTIONAL REVIEW ONLY",
            reason="FICTIONAL",
            facts=facts,
        )
        transition_revision(session, revision.id, actor, "in_review", "FICTIONAL")
        transition_revision(session, revision.id, actor, "approved", "FICTIONAL")
        document_id, revision_id = (doc.id, revision.id)
    index_document(admin, document_id, MockEmbeddingProvider({quote: unit_vector()}))
    with Session(admin) as session, session.begin():
        transition_revision(session, revision_id, actor, "published", "FICTIONAL")
    return revision_id


def test_comparison_followup_preserves_subjects(catalogue, conversation_mode):
    runtime = catalogue[0]
    first = inbound(runtime, "Compare TEST-NF-24 and TEST-NF-28")
    process_message(
        runtime,
        first,
        MockAIProvider(
            understanding(labels=["TEST-NF-24", "TEST-NF-28"], information="comparison")
        ),
        EmptyRetriever(),
    )
    previous = state_for(runtime, first)[0]
    second = next_message(runtime, first, "Please compare those again")
    result = process_message(
        runtime,
        second,
        MockAIProvider(understanding(action="follow_up", information="comparison")),
        EmptyRetriever(),
    )
    current = state_for(runtime, second)[0]
    assert result["status"] == "completed"
    assert current["comparison_variants"] == previous["comparison_variants"]


def test_adding_constraint_retains_existing(catalogue, conversation_mode):
    runtime = catalogue[0]
    first = inbound(runtime, "TEST-NF-24 must support induction")
    process_message(
        runtime,
        first,
        MockAIProvider(
            understanding(sku="TEST-NF-24", constraints=["induction_required"])
        ),
        EmptyRetriever(),
    )
    second = next_message(runtime, first, "It must also be dishwasher safe")
    process_message(
        runtime,
        second,
        MockAIProvider(
            understanding(action="refine", constraints=["dishwasher_required"])
        ),
        EmptyRetriever(),
    )
    current = state_for(runtime, second)[0]["preferences"]["constraints"]["value"]
    assert set(current) == {"induction_required", "dishwasher_required"}


def test_cooking_with_retained_compatibility(catalogue, conversation_mode):
    runtime = catalogue[0]
    first = inbound(runtime, "TEST-NF-24 must support induction")
    process_message(
        runtime,
        first,
        MockAIProvider(
            understanding(sku="TEST-NF-24", constraints=["induction_required"])
        ),
        EmptyRetriever(),
    )
    query = "What heat should I use when cooking?"
    second = next_message(runtime, first, query)
    result = process_message(
        runtime,
        second,
        MockAIProvider(understanding(action="follow_up", information="cooking")),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] != "provider_error"


def test_price_requires_price_fact(catalogue, conversation_mode):
    runtime, admin, _, actor = catalogue
    sku = "TEST-REVIEW-COMP-24"
    with Session(admin) as session, session.begin():
        parent = session.get(ProductVariant, identifier("TEST-NF-24")).product_id
        variant = ProductVariant(
            product_id=parent,
            sku=sku,
            market="LK",
            size_cm=24,
            coating="Nonstick",
            attributes={"induction_compatible": True},
            is_test_data=True,
        )
        session.add(variant)
        session.flush()
        approve_variant(session, variant.id, actor)
        variant_id = variant.id
    quote = "FICTIONAL induction compatible"
    fact = ApprovedFact(
        id="reviewcompat",
        predicate="induction_compatible",
        subject=sku,
        value="true",
        unit="boolean",
        conditions=[],
        chunk_position=0,
        quote=quote,
    )
    publish_fictional_revision(
        catalogue, quote, variant_id=variant_id, kind="product", facts=[fact]
    )
    query = f"What is the price of {sku}? Induction compatibility is required."
    result = process_message(
        runtime,
        inbound(runtime, query),
        FactProvider(
            understanding(
                sku=sku,
                information="price",
                intent="price",
                constraints=["induction_required"],
            )
        ),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] != "answer"


def test_english_fact_fallback_when_local_source_has_no_facts(
    catalogue, conversation_mode
):
    runtime = catalogue[0]
    publish_fact(catalogue)
    publish_fictional_revision(
        catalogue,
        "FICTIONAL legacy Sinhala source without canonical facts",
        language="si",
        variant_id=identifier("TEST-NF-24"),
    )
    query = "FICTIONAL TEST-NF-24 warranty in Sinhala"
    result = process_message(
        runtime,
        inbound(runtime, query),
        FactProvider(understanding(language="si", sku="TEST-NF-24")),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] == "answer"


def test_followup_selection_control(catalogue, conversation_mode):
    runtime = catalogue[0]
    first = inbound(runtime, "TEST-NF-24 warranty")
    process_message(
        runtime,
        first,
        MockAIProvider(understanding(sku="TEST-NF-24")),
        EmptyRetriever(),
    )
    second = next_message(runtime, first, "What about delivery?")
    result = process_message(
        runtime,
        second,
        MockAIProvider(understanding(action="follow_up", information="delivery")),
        EmptyRetriever(),
    )
    assert result["status"] == "completed"
    assert state_for(runtime, second)[0]["selected_variant_id"] == str(
        identifier("TEST-NF-24")
    )


def test_size_correction_after_selecting_comparison_candidate(
    catalogue, conversation_mode
):
    runtime = catalogue[0]
    first = inbound(runtime, "Compare TEST-NF-24 and TEST-NF-28")
    process_message(
        runtime,
        first,
        MockAIProvider(
            understanding(labels=["TEST-NF-24", "TEST-NF-28"], information="comparison")
        ),
        EmptyRetriever(),
    )
    second = next_message(runtime, first, "I want the 24cm one")
    selected = process_message(
        runtime,
        second,
        MockAIProvider(understanding(action="refine", size=24)),
        EmptyRetriever(),
    )
    assert state_for(runtime, second)[0]["selected_variant_id"] == str(
        identifier("TEST-NF-24")
    ), selected
    third = next_message(runtime, second, "Actually I want 28cm instead")
    result = process_message(
        runtime,
        third,
        MockAIProvider(understanding(action="refine", size=28)),
        EmptyRetriever(),
    )
    assert result["status"] == "completed", result
    assert state_for(runtime, third)[0]["selected_variant_id"] == str(
        identifier("TEST-NF-28")
    )


def test_refund_action_requires_handoff(catalogue, conversation_mode):
    runtime = catalogue[0]
    publish_fact(catalogue, predicate="returns_days", value="7")
    query = "Please refund my purchase of TEST-NF-24"
    result = process_message(
        runtime,
        inbound(runtime, query),
        FactProvider(
            understanding(sku="TEST-NF-24", intent="refund", information="returns")
        ),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] == "human_handoff"


def test_provider_failure_respects_recorded_language(catalogue, conversation_mode):
    runtime = catalogue[0]
    first = inbound(runtime, "Please reply in Tamil. TEST-NF-24")
    process_message(
        runtime,
        first,
        MockAIProvider(understanding(sku="TEST-NF-24", explicit="ta")),
        EmptyRetriever(),
    )
    second = next_message(runtime, first, "Warranty?")
    result = process_message(
        runtime,
        second,
        MockAIProvider(error=AIProviderError("timeout")),
        EmptyRetriever(),
    )
    assert result["result"]["language"] == "ta"


def analysis(**kwargs):
    changes = {
        key: kwargs.pop(key)
        for key in ("constraints_action", "requested_predicates")
        if key in kwargs
    }
    value = understanding(**kwargs).model_dump()
    value["discovery"].update(changes)
    return ConversationUnderstanding.model_validate(value)


@pytest.mark.parametrize(
    "operation,values,expected",
    [
        (
            "add",
            ["dishwasher_required"],
            ["induction_required", "budget_sensitive", "dishwasher_required"],
        ),
        ("remove", ["induction_required"], ["budget_sensitive"]),
        ("replace", ["dishwasher_required"], ["dishwasher_required"]),
        ("replace", [], []),
        ("add", [], ["induction_required", "budget_sensitive"]),
    ],
)
def test_requirement_operations(
    catalogue, conversation_mode, operation, values, expected
):
    runtime = catalogue[0]
    first = inbound(
        runtime, "FICTIONAL TEST-NF-24 induction required and budget matters"
    )
    process_message(
        runtime,
        first,
        MockAIProvider(
            analysis(
                sku="TEST-NF-24", constraints=["induction_required", "budget_sensitive"]
            )
        ),
        EmptyRetriever(),
    )
    origin = state_for(runtime, first)[0]["preferences"]["constraints"]
    second = next_message(runtime, first, "FICTIONAL explicit requirement change")
    process_message(
        runtime,
        second,
        MockAIProvider(
            analysis(action="refine", constraints=values, constraints_action=operation)
        ),
        EmptyRetriever(),
    )
    preference = state_for(runtime, second)[0]["preferences"]["constraints"]
    assert preference["value"] == expected
    assert preference["source_message_id"] == (
        origin["source_message_id"]
        if preference["value"] == origin["value"]
        else str(second)
    )
    assert preference["status"] == "inferred"


@pytest.mark.parametrize(
    "change,expected_sku,comparison",
    [
        (
            {"action": "follow_up", "information": "warranty"},
            None,
            ["TEST-NF-24", "TEST-NF-28"],
        ),
        ({"action": "refine", "sku": "TEST-NF-24"}, "TEST-NF-24", []),
        ({"action": "switch", "sku": "TEST-CF-26"}, "TEST-CF-26", []),
        ({"action": "new_topic", "information": "general"}, None, []),
        ({"action": "closing", "information": "general"}, None, []),
        (
            {
                "action": "refine",
                "information": "comparison",
                "constraints": ["budget_sensitive"],
            },
            None,
            ["TEST-NF-24", "TEST-NF-28"],
        ),
        (
            {
                "action": "refine",
                "information": "comparison",
                "constraints": ["induction_required"],
            },
            None,
            ["TEST-NF-24", "TEST-NF-28"],
        ),
        (
            {
                "action": "switch",
                "labels": ["TEST-NF-24", "TEST-CF-26"],
                "information": "comparison",
            },
            None,
            ["TEST-NF-24", "TEST-CF-26"],
        ),
    ],
)
def test_comparison_transitions(
    catalogue, conversation_mode, change, expected_sku, comparison
):
    runtime = catalogue[0]
    first = inbound(runtime, "Compare TEST-NF-24 and TEST-NF-28")
    process_message(
        runtime,
        first,
        MockAIProvider(
            analysis(labels=["TEST-NF-24", "TEST-NF-28"], information="comparison")
        ),
        EmptyRetriever(),
    )
    second = next_message(runtime, first, "FICTIONAL comparison transition")
    result = process_message(
        runtime, second, MockAIProvider(analysis(**change)), EmptyRetriever()
    )
    state, version = state_for(runtime, second)
    assert result["status"] == "completed" and version == 2
    assert state["comparison_variants"] == [str(identifier(sku)) for sku in comparison]
    assert state["selected_variant_id"] == (
        str(identifier(expected_sku)) if expected_sku else None
    )


@pytest.mark.parametrize(
    "size,coating,sku", [(28, None, "TEST-NF-28"), (26, "Ceramic", "TEST-CF-26")]
)
def test_candidate_selection_correction_provenance(
    catalogue, conversation_mode, size, coating, sku
):
    runtime = catalogue[0]
    first = inbound(runtime, "Compare TEST-NF-24 and TEST-NF-28")
    process_message(
        runtime,
        first,
        MockAIProvider(
            analysis(labels=["TEST-NF-24", "TEST-NF-28"], information="comparison")
        ),
        EmptyRetriever(),
    )
    selected = next_message(runtime, first, "I choose 24cm")
    process_message(
        runtime,
        selected,
        MockAIProvider(analysis(action="refine", size=24)),
        EmptyRetriever(),
    )
    assert "product" not in state_for(runtime, selected)[0]["preferences"]
    corrected = next_message(runtime, selected, "FICTIONAL size or coating correction")
    provider = MockAIProvider(analysis(action="refine", size=size, coating=coating))
    result = process_message(runtime, corrected, provider, EmptyRetriever())
    state, _ = state_for(runtime, corrected)
    assert result["status"] == "completed"
    assert state["selected_variant_id"] == str(identifier(sku))
    preference = state["preferences"]["product"]
    assert preference["derived_from_source_message_id"] == str(selected)
    assert preference["derived_from_variant"] == str(identifier("TEST-NF-24"))
    assert preference["source_message_id"] == str(corrected)
    assert preference["status"] == "inferred"
    process_message(runtime, corrected, provider, EmptyRetriever())
    assert len([call for call in provider.calls if call[0] == "analyze"]) == 1
    with Session(runtime) as session:
        assert session.get(AIProcessing, UUID(result["id"])).status == "completed"


@pytest.mark.parametrize("language", ["en", "si", "ta", "si-Latn", "si-en", "ta-en"])
def test_failure_language_continuity(catalogue, conversation_mode, language):
    runtime = catalogue[0]
    first = inbound(runtime, "FICTIONAL explicit response language and TEST-NF-24")
    process_message(
        runtime,
        first,
        MockAIProvider(analysis(sku="TEST-NF-24", explicit=language)),
        EmptyRetriever(),
    )
    before = state_for(runtime, first)
    second = next_message(runtime, first, "FICTIONAL followup")
    provider = MockAIProvider(error=AIProviderError("rate_limited"))
    result = process_message(runtime, second, provider, EmptyRetriever())
    assert result["result"]["language"] == language
    assert result["error_code"] == "rate_limited"
    assert state_for(runtime, second) == before


def test_new_language_used_for_composition_failure_without_committing_state(
    catalogue, conversation_mode
):
    runtime = catalogue[0]
    publish_fact(catalogue)
    first = inbound(runtime, "TEST-NF-24 reply in Tamil")
    process_message(
        runtime,
        first,
        MockAIProvider(analysis(sku="TEST-NF-24", explicit="ta")),
        EmptyRetriever(),
    )
    before = state_for(runtime, first)

    class Interrupted(FactProvider):
        def compose(self, *args, **kwargs):
            raise AIProviderError("timeout")

    query = "Now reply in Sinhala about the warranty"
    second = next_message(runtime, first, query)
    result = process_message(
        runtime,
        second,
        Interrupted(analysis(action="follow_up", explicit="si")),
        retrieve(catalogue, [query]),
    )
    assert result["error_code"] == "timeout" and result["result"]["language"] == "si"
    assert state_for(runtime, second) == before


@pytest.mark.parametrize("language", ["ta", "si-Latn", "ta-en"])
def test_local_legacy_sources_do_not_block_english_facts(
    catalogue, conversation_mode, language
):
    runtime = catalogue[0]
    publish_fact(catalogue)
    publish_fictional_revision(
        catalogue,
        "FICTIONAL legacy source",
        language=language,
        variant_id=identifier("TEST-NF-24"),
    )
    query = "FICTIONAL TEST-NF-24 warranty"
    result = process_message(
        runtime,
        inbound(runtime, query),
        FactProvider(analysis(language=language, sku="TEST-NF-24")),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] == "answer" and result["eligible_for_review"]
    assert result["result"]["language"] == language


def test_retired_english_facts_cannot_satisfy_language_fallback(
    catalogue, conversation_mode
):
    runtime, admin, _, actor = catalogue
    revision, _ = publish_fact(catalogue)
    publish_fictional_revision(
        catalogue,
        "FICTIONAL legacy Sinhala source",
        language="si",
        variant_id=identifier("TEST-NF-24"),
    )
    with Session(admin) as session, session.begin():
        transition_revision(session, revision, actor, "retired", "FICTIONAL retirement")
    query = "FICTIONAL TEST-NF-24 warranty"
    result = process_message(
        runtime,
        inbound(runtime, query),
        FactProvider(analysis(language="si", sku="TEST-NF-24")),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] == "insufficient_knowledge"
    assert not result["result"]["citations"]


def test_refund_policy_information_is_not_a_refund_action(catalogue, conversation_mode):
    publish_fact(catalogue, predicate="returns_days", value="7")
    query = "What is the return-review policy for TEST-NF-24?"
    result = process_message(
        catalogue[0],
        inbound(catalogue[0], query),
        FactProvider(
            analysis(sku="TEST-NF-24", intent="policy", information="returns")
        ),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] == "answer" and result["eligible_for_review"]
    assert "7 days" in result["result"]["response"]


def coverage_revision():
    spec = importlib.util.spec_from_file_location(
        "coverage_roundtrip",
        "migrations/versions/a31d8e20c647_requested_fact_coverage.py",
    )
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    return revision


def test_coverage_migration_preserves_legacy_rows(catalogue):
    runtime, admin, _, _ = catalogue
    source = inbound(runtime, "FICTIONAL legacy source")
    provider = MockAIProvider()
    original = process_message(runtime, source, provider, EmptyRetriever())
    revision = coverage_revision()
    for direction in ("downgrade", "upgrade", "downgrade", "upgrade"):
        with (
            admin.begin() as connection,
            Operations.context(MigrationContext.configure(connection)),
        ):
            getattr(revision, direction)()
        with Session(runtime) as session:
            assert session.get(Message, source).body == "FICTIONAL legacy source"
            job = session.get(AIProcessing, UUID(original["id"]))
            assert job.format_version == 1 and job.status == original["status"]
        assert (
            process_message(runtime, source, provider, EmptyRetriever())["id"]
            == original["id"]
        )
    assert len([call for call in provider.calls if call[0] == "analyze"]) == 1


def test_coverage_migration_refuses_active_requested_fact_audit(
    catalogue, conversation_mode
):
    runtime, admin, _, _ = catalogue
    source = inbound(runtime, "FICTIONAL TEST-NF-24 size")
    process_message(
        runtime,
        source,
        MockAIProvider(
            analysis(
                sku="TEST-NF-24",
                information="specifications",
                requested_predicates=["size_cm"],
            )
        ),
        EmptyRetriever(),
    )
    before = state_for(runtime, source)
    with (
        pytest.raises(RuntimeError, match="retention and rollback"),
        admin.begin() as connection,
        Operations.context(MigrationContext.configure(connection)),
    ):
        coverage_revision().downgrade()
    assert state_for(runtime, source) == before


@pytest.mark.parametrize(
    "information,predicate,value,unit,requested",
    [
        ("price", "price", "4500", "LKR", None),
        ("warranty", "warranty_months", "12", "months", None),
        ("returns", "returns_days", "7", "days", None),
        ("delivery", "delivery_available", "true", "boolean", None),
        ("care", "care", "soft_sponge", "text", None),
        ("specifications", "size_cm", "24", "cm", ["size_cm"]),
    ],
)
def test_compatibility_cannot_replace_requested_fact(
    information, predicate, value, unit, requested
):
    quote = f"FICTIONAL {value} and verified induction compatibility"
    compatibility = ApprovedFact(
        id="compat",
        predicate="induction_compatible",
        subject="TEST-COMP-24",
        value="true",
        unit="boolean",
        conditions=[],
        chunk_position=0,
        quote=quote,
    )
    primary = ApprovedFact(
        id="primary",
        predicate=predicate,
        subject="TEST-COMP-24",
        value=value,
        unit=unit,
        conditions=[],
        chunk_position=0,
        quote=quote,
    )
    source = Source(
        str(uuid4()),
        str(uuid4()),
        "FICTIONAL",
        quote,
        "hash",
        1,
        facts=(compatibility.model_dump(), primary.model_dump()),
    )

    def claim(fact):
        return FactualClaim(
            document_id=source.document_id, chunk_id=source.chunk_id, fact=fact
        )

    draft = ConversationDraft(
        outcome="answer",
        language="en",
        answer_text="",
        citations=[],
        claims=[claim(compatibility)],
    )
    with pytest.raises(AIProviderError, match="ungrounded_response"):
        grounded_conversation_answer(
            draft,
            "en",
            [source],
            information,
            requirements={"induction_required"},
            subjects={"TEST-COMP-24"},
            requested_predicates=requested,
        )
    draft.claims.append(claim(primary))
    result = grounded_conversation_answer(
        draft,
        "en",
        [source],
        information,
        requirements={"induction_required"},
        subjects={"TEST-COMP-24"},
        requested_predicates=requested,
    )
    assert result["outcome"] == "answer" and result["requires_review"] is True


def test_requested_specification_is_committed_and_rendered(
    catalogue, conversation_mode
):
    publish_fact(catalogue, predicate="size_cm", value="24")
    query = "What size is TEST-NF-24?"
    result = process_message(
        catalogue[0],
        inbound(catalogue[0], query),
        FactProvider(
            analysis(
                sku="TEST-NF-24",
                information="specifications",
                requested_predicates=["size_cm"],
            )
        ),
        retrieve(catalogue, [query]),
    )
    assert result["eligible_for_review"] and result["result"]["outcome"] == "answer"
    assert result["result"]["requested_predicates"] == ["size_cm"]
    assert "24 cm" in result["result"]["response"]


def test_all_requested_specifications_are_required(catalogue, conversation_mode):
    publish_fact(catalogue, predicate="size_cm", value="24")
    query = "What size and coating is TEST-NF-24?"
    provider = FactProvider(
        analysis(
            sku="TEST-NF-24",
            information="specifications",
            requested_predicates=["size_cm", "coating"],
        )
    )
    first = inbound(catalogue[0], query)
    result = process_message(
        catalogue[0], first, provider, retrieve(catalogue, [query])
    )
    assert result["result"]["outcome"] == "insufficient_knowledge"
    publish_fact(catalogue, predicate="coating", value="Nonstick")
    second = next_message(catalogue[0], first, query)
    result = process_message(
        catalogue[0], second, provider, retrieve(catalogue, [query])
    )
    assert result["result"]["outcome"] == "answer" and result["eligible_for_review"]
    assert (
        "24 cm" in result["result"]["response"]
        and "Nonstick" in result["result"]["response"]
    )


def test_comparison_warranty_followup_covers_both_subjects(
    catalogue, conversation_mode
):
    runtime = catalogue[0]
    publish_fact(catalogue, "TEST-NF-24", value="12")
    publish_fact(catalogue, "TEST-NF-28", value="24")
    first = inbound(runtime, "Compare TEST-NF-24 and TEST-NF-28")
    process_message(
        runtime,
        first,
        MockAIProvider(
            analysis(labels=["TEST-NF-24", "TEST-NF-28"], information="comparison")
        ),
        EmptyRetriever(),
    )
    query = "What are the warranties for both?"
    second = next_message(runtime, first, query)
    result = process_message(
        runtime,
        second,
        FactProvider(analysis(action="follow_up", information="warranty")),
        retrieve(catalogue, [query]),
    )
    assert result["result"]["outcome"] == "answer" and result["eligible_for_review"]
    response = result["result"]["response"]
    assert "TEST-NF-24" in response and "12 months" in response
    assert "TEST-NF-28" in response and "24 months" in response


def test_failure_language_ignores_obsolete_ownership_generation(
    catalogue, conversation_mode
):
    runtime = catalogue[0]
    first = inbound(runtime, "TEST-NF-24 reply in Tamil", preferred="si")
    process_message(
        runtime,
        first,
        MockAIProvider(analysis(sku="TEST-NF-24", explicit="ta")),
        EmptyRetriever(),
    )
    with Session(runtime) as session, session.begin():
        conversation = session.get(Message, first).conversation_id
        set_staff_owned(session, conversation, True)
        set_staff_owned(session, conversation, False)
    second = next_message(runtime, first, "FICTIONAL followup after release")
    result = process_message(
        runtime,
        second,
        MockAIProvider(error=AIProviderError("timeout")),
        EmptyRetriever(),
    )
    assert result["error_code"] == "timeout" and result["result"]["language"] == "si"
