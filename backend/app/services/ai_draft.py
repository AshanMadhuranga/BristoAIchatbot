"""Local explicit draft command; never invoked by webhooks or outbound workers."""

import argparse
from uuid import UUID

from app.core.config import get_settings
from app.core.database import get_engine
from app.integrations.ai import MockAIProvider
from app.integrations.openai_ai import OpenAIEmbeddingProvider, OpenAIProvider
from app.services.ai_orchestration import process_message
from app.services.knowledge_retrieval import EmptyRetriever, ProductAwareRetriever
from app.services.openai_trial import run_trial


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("message_id", type=UUID)
    args = parser.parse_args()
    settings, engine = get_settings(), get_engine()
    if settings.ai_openai_synthetic_trial:
        result = run_trial(engine, args.message_id, settings)
        print("AI draft record:", result["id"], "status:", result["status"])
        return
    if settings.ai_provider == "mock":
        provider, retriever = MockAIProvider(), EmptyRetriever()
    elif settings.ai_provider == "openai" and settings.ai_openai_enabled:
        provider = OpenAIProvider(settings)
        retriever = ProductAwareRetriever(
            engine,
            OpenAIEmbeddingProvider(settings),
            market=settings.ai_knowledge_market,
        )
    else:
        raise ValueError("AI provider disabled or unknown")
    result = process_message(engine, args.message_id, provider, retriever)
    print("AI draft record:", result["id"], "status:", result["status"])


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 -- CLI must not print customer/provider/SQL input
        raise SystemExit(
            "AI draft processing failed; inspect configuration and durable status privately."
        ) from None
