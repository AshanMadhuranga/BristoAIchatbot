"""Offline trial boundary tests: fictional fixtures and HTTP MockTransport only."""

import json
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from test_ai_postgres import databases, engine, webhook_database  # noqa: F401
from test_ai_provider import config, response

from app.core.config import Settings
from app.integrations.ai import AIProviderError, ContextMessage
from app.integrations.openai_ai import OpenAIEmbeddingProvider, OpenAIProvider
from app.models.domain import (
    AIProcessing,
    Conversation,
    Customer,
    CustomerChannelIdentity,
    Message,
    WhatsAppOutbound,
)
from app.services.openai_trial import (
    FIXTURE_ACCOUNT,
    FIXTURE_NAME,
    FIXTURE_TEXT,
    run_trial,
    validate_fixture,
    validate_settings,
)


@pytest.mark.parametrize("source", [None, Message(direction="outbound")])
def test_offline_fixture_validator_rejects_invalid_source(source):
    session = Mock()
    with pytest.raises(AIProviderError, match="^trial_data_rejected$"):
        validate_fixture(session, source)
    assert session.mock_calls == []


@pytest.mark.parametrize("defect", ["body", "customer", "history"])
def test_trial_revalidates_fixture_after_analysis(databases, defect):  # noqa: F811
    runtime, _ = databases
    message_id = fixture_message(runtime)

    def handler(request):
        with Session(runtime) as session, session.begin():
            message = session.get(Message, message_id)
            if defect == "body":
                message.body = "Changed fictional input"
            elif defect == "customer":
                message.conversation.identity.customer.display_name = "Changed fixture"
            else:
                session.add(
                    Message(
                        conversation_id=message.conversation_id,
                        direction="inbound",
                        body=FIXTURE_TEXT,
                        is_test_data=True,
                    )
                )
        return httpx.Response(200, json=response())

    requests = Mock(side_effect=handler)
    with pytest.raises(AIProviderError, match="^trial_data_rejected$"):
        run_trial(
            runtime, message_id, trial_settings(),
            transport=httpx.MockTransport(requests),
        )
    assert requests.call_count == 1
    with Session(runtime) as session:
        job = session.scalars(select(AIProcessing)).one()
        assert job.status == "running"
        assert job.result is None
        assert session.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 0
    with pytest.raises(AIProviderError, match="^trial_data_rejected$"):
        run_trial(
            runtime, message_id, trial_settings(),
            transport=httpx.MockTransport(requests),
        )
    assert requests.call_count == 1


def test_trial_finalization_requires_exact_existing_claim(databases):  # noqa: F811
    runtime, _ = databases
    message_id = fixture_message(runtime)
    with Session(runtime) as session, session.begin():
        source = session.get(Message, message_id, with_for_update=True)
        with pytest.raises(AIProviderError, match="^trial_data_rejected$"):
            validate_fixture(session, source, expected_claim_id=uuid4())
    run_trial(
        runtime, message_id, trial_settings(),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response())),
    )
    with Session(runtime) as session, session.begin():
        source = session.get(Message, message_id, with_for_update=True)
        with pytest.raises(AIProviderError, match="^trial_data_rejected$"):
            validate_fixture(session, source, expected_claim_id=uuid4())
        with pytest.raises(AIProviderError, match="^trial_data_rejected$"):
            validate_fixture(session, source)


def test_trial_default_is_disabled():
    assert Settings.model_fields["ai_openai_synthetic_trial"].default is False


def test_cli_dispatches_trial_without_normal_retrieval(monkeypatch):
    from uuid import uuid4

    from app.services import ai_draft

    message_id = uuid4()
    settings = trial_settings()
    database = object()
    trial = Mock(return_value={"id": "fictional", "status": "completed"})
    normal = Mock(side_effect=AssertionError("Normal pipeline must not run"))
    monkeypatch.setattr("sys.argv", ["ai_draft", str(message_id)])
    monkeypatch.setattr(ai_draft, "get_settings", lambda: settings)
    monkeypatch.setattr(ai_draft, "get_engine", lambda: database)
    monkeypatch.setattr(ai_draft, "run_trial", trial)
    monkeypatch.setattr(ai_draft, "ProductAwareRetriever", normal)
    monkeypatch.setattr(ai_draft, "process_message", normal)
    ai_draft.main()
    trial.assert_called_once_with(database, message_id, settings)
    normal.assert_not_called()


@pytest.mark.parametrize("operation", ["changed_context", "compose", "second_analysis"])
def test_authorized_http_boundary_cannot_expand_trial(operation):
    handler = Mock(return_value=httpx.Response(200, json=response()))
    provider = OpenAIProvider(trial_settings(), httpx.MockTransport(handler))
    context = [ContextMessage("user", FIXTURE_TEXT)]
    provider.http._trial_input = [
        {
            "role": "user",
            "content": json.dumps(
                {
                    "messages": [{"role": "user", "text": FIXTURE_TEXT}],
                    "preferred_language": "en",
                },
                ensure_ascii=False,
            ),
        }
    ]
    if operation == "second_analysis":
        provider.analyze(context, "en")
    with pytest.raises(AIProviderError, match="^configuration$"):
        if operation == "compose":
            provider.compose(context, "en", [])
        else:
            provider.analyze(
                [ContextMessage("user", "unreviewed text")]
                if operation == "changed_context"
                else context,
                "en",
            )
    assert handler.call_count == (1 if operation == "second_analysis" else 0)


def trial_settings():
    return config().model_copy(
        update={
            "ai_provider": "openai",
            "ai_openai_synthetic_trial": True,
            "ai_max_attempts": 1,
            "app_env": "development",
            "whatsapp_outbound_enabled": False,
        }
    )


def fixture_message(runtime):
    with Session(runtime) as session, session.begin():
        customer = Customer(
            display_name=FIXTURE_NAME, preferred_language="en", is_test_data=True
        )
        session.add(customer)
        session.flush()
        identity = CustomerChannelIdentity(
            customer_id=customer.id,
            channel="website",
            account_id=FIXTURE_ACCOUNT,
            external_id=FIXTURE_ACCOUNT,
            is_test_data=True,
        )
        session.add(identity)
        session.flush()
        conversation = Conversation(identity_id=identity.id, is_test_data=True)
        session.add(conversation)
        session.flush()
        message = Message(
            conversation_id=conversation.id,
            direction="inbound",
            body=FIXTURE_TEXT,
            is_test_data=True,
        )
        session.add(message)
        session.flush()
        return message.id


@pytest.mark.parametrize(
    "field,value",
    [
        ("app_env", "production"),
        ("ai_provider", "mock"),
        ("ai_openai_synthetic_trial", False),
        ("ai_openai_enabled", False),
        ("whatsapp_outbound_enabled", True),
        ("ai_max_attempts", 2),
        ("ai_max_attempts", 3),
        ("openai_model", None),
    ],
)
def test_trial_configuration_fails_closed(field, value):
    settings = trial_settings().model_copy(update={field: value})
    with pytest.raises(AIProviderError, match="^configuration$"):
        validate_settings(settings)


@pytest.mark.parametrize("operation", ["analyze", "compose", "embed"])
def test_trial_adapter_rejects_calls_without_database_authorization(operation):
    handler = Mock()
    transport = httpx.MockTransport(handler)
    provider = OpenAIProvider(trial_settings(), transport)
    with pytest.raises(AIProviderError, match="^configuration$"):
        if operation == "analyze":
            provider.analyze([ContextMessage("user", FIXTURE_TEXT)], "en")
        elif operation == "compose":
            provider.compose([], "en", [])
        else:
            OpenAIEmbeddingProvider(trial_settings(), transport).embed(FIXTURE_TEXT)
    handler.assert_not_called()


@pytest.mark.parametrize(
    "defect",
    [
        "source_flag",
        "conversation_flag",
        "identity_flag",
        "customer_flag",
        "body",
        "name",
        "preference",
        "channel",
        "account",
        "external",
        "real_history",
        "test_history",
        "internal_history",
        "other_conversation",
    ],
)
def test_trial_rejects_untrusted_data_before_http(databases, defect):  # noqa: F811
    runtime, _ = databases
    message_id = fixture_message(runtime)
    with Session(runtime) as session, session.begin():
        message = session.get(Message, message_id)
        conversation = message.conversation
        identity = conversation.identity
        customer = identity.customer
        if defect.endswith("_flag"):
            {
                "source_flag": message,
                "conversation_flag": conversation,
                "identity_flag": identity,
                "customer_flag": customer,
            }[defect].is_test_data = False
        elif defect == "body":
            message.body = "Unreviewed text even though the test flag is true"
        elif defect == "name":
            customer.display_name = "Unreviewed identity"
        elif defect == "preference":
            customer.preferred_language = "unreviewed text"
        elif defect == "channel":
            identity.channel = "whatsapp"
        elif defect == "account":
            identity.account_id = "unreviewed-account"
        elif defect == "external":
            message.provider_scope, message.external_id = "whatsapp:fixture", "fixture"
        elif defect == "other_conversation":
            session.add(Conversation(identity_id=identity.id, is_test_data=True))
        else:
            session.add(
                Message(
                    conversation_id=conversation.id,
                    direction="internal" if defect == "internal_history" else "inbound",
                    body=FIXTURE_TEXT,
                    is_test_data=defect != "real_history",
                )
            )
    handler = Mock()
    with pytest.raises(AIProviderError, match="^trial_data_rejected$"):
        run_trial(
            runtime,
            message_id,
            trial_settings(),
            transport=httpx.MockTransport(handler),
        )
    handler.assert_not_called()
    with Session(runtime) as session:
        assert session.scalar(select(func.count()).select_from(AIProcessing)) == 0


@pytest.mark.parametrize("failure", [None, "timeout", "rate_limit"])
def test_trial_one_analysis_only_and_no_reprocessing(databases, failure):  # noqa: F811
    runtime, _ = databases
    message_id = fixture_message(runtime)

    def handler(request):
        assert str(request.url) == "https://api.openai.com/v1/responses"
        payload = json.loads(request.content)
        assert json.loads(payload["input"][0]["content"]) == {
            "messages": [{"role": "user", "text": FIXTURE_TEXT}],
            "preferred_language": "en",
        }
        if failure == "timeout":
            raise httpx.ReadTimeout("must never appear in persisted errors")
        if failure == "rate_limit":
            return httpx.Response(429, json={"error": "private provider error"})
        return httpx.Response(200, json=response())

    requests = Mock(side_effect=handler)
    transport = httpx.MockTransport(requests)
    result = run_trial(runtime, message_id, trial_settings(), transport=transport)
    assert requests.call_count == 1
    assert result["result"]["requires_review"] is True
    assert result["status"] == ("failed" if failure else "completed")
    assert result["result"]["outcome"] == (
        "provider_error" if failure else "insufficient_knowledge"
    )
    assert (
        result["error_code"]
        == {None: None, "timeout": "timeout", "rate_limit": "rate_limited"}[failure]
    )
    with pytest.raises(AIProviderError, match="^trial_data_rejected$"):
        run_trial(runtime, message_id, trial_settings(), transport=transport)
    assert requests.call_count == 1
    with Session(runtime) as session:
        job = session.scalars(select(AIProcessing)).one()
        assert job.is_test_data is True
        assert job.status == result["status"]
        assert session.scalar(select(func.count()).select_from(WhatsAppOutbound)) == 0
