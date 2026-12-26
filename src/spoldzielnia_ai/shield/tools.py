"""Operator tooling for the shield, run from the CLI (``spoldzielnia honeypot …``).

Uses the API's settings (the honeypot key is mounted in the ``api`` service) and indexes
injected canaries inline: no worker is needed for them to become retrievable.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from redis.asyncio import Redis
from sqlalchemy import select

from spoldzielnia_ai.core.crypto import EnvelopeCipher, StaticKeyProvider
from spoldzielnia_ai.db.engine import create_app_engine
from spoldzielnia_ai.db.models import User
from spoldzielnia_ai.db.session import create_session_factory
from spoldzielnia_ai.llm.config_store import LlmConfigStore
from spoldzielnia_ai.llm.gateway import LiteLLMGateway
from spoldzielnia_ai.shield.honeypot import HoneypotInjector, list_canaries, trace
from spoldzielnia_ai.shield.watermark import Watermarker, fwer_z_threshold
from spoldzielnia_ai.vector.client import make_qdrant
from spoldzielnia_ai.vector.embedding import Embedder
from spoldzielnia_ai.vector.generations import GenerationStore
from spoldzielnia_ai.vector.indexing import Indexer
from spoldzielnia_ai.vector.repositories import CanonicalFanout
from spoldzielnia_ai.vector.sync import VectorSync
from spoldzielnia_ai.workers.jobs import ArticleJob

if TYPE_CHECKING:
    from uuid import UUID

    from spoldzielnia_ai.core.settings import Settings


async def honeypot_command(
    settings: Settings, action: str, count: int, text: str | None
) -> dict[str, Any] | list[dict[str, Any]]:
    engine = create_app_engine(settings.db)
    factory = create_session_factory(engine)
    redis: Redis = Redis.from_url(settings.redis.url())  # pyright: ignore[reportUnknownMemberType]
    qdrant = make_qdrant(settings.qdrant)
    try:
        if action == "list":
            return [
                {
                    "block_id": str(c.block_id),
                    "signatures": c.signatures,
                    "created_at": c.created_at.isoformat(),
                }
                for c in await list_canaries(factory, settings.shield)
            ]
        if action == "scan":
            signatures, blocks = await trace(factory, settings.shield, text or "")
            return {"signatures": signatures, "honeypot_ids": [str(b) for b in blocks]}
        cipher = EnvelopeCipher(StaticKeyProvider(settings.security.kek.get_secret_value()))
        source = LlmConfigStore(factory, cipher, settings.llm, redis)
        generations = GenerationStore(factory, cipher, settings.llm, ttl_seconds=0)
        embedder = Embedder(LiteLLMGateway(settings.llm, source=source), generations)
        indexer = Indexer(factory, cipher, embedder, qdrant)

        async def index(article_id: UUID) -> None:
            await indexer.index_canonical_article(ArticleJob(article_id=article_id), True)

        sync = VectorSync(
            factory, CanonicalFanout(qdrant, generations), index, settings.qdrant.timeout_seconds
        )
        injector = HoneypotInjector(factory, embedder, sync, settings.shield, redis)
        result = await injector.inject(count, None)
        return {
            "article_id": str(result.article_id),
            "honeypots": [
                {"block_id": str(c.block_id), "signature": c.signature} for c in result.canaries
            ],
            "index_synced": result.index_synced,
        }
    finally:
        await qdrant.close()
        await redis.aclose()
        await engine.dispose()


class WatermarkKeyMissing(RuntimeError):
    """``shield.watermark_key`` is not configured (Docker secret ``shield__watermark_key``)."""


async def watermark_detect_command(
    settings: Settings, text: str, *, alpha: float = 0.001, top: int = 10
) -> dict[str, Any]:
    """Forensics: rank accounts by lexical watermark z-score with FWER threshold (16.5, 16.9)."""
    marker = Watermarker.from_settings(settings.shield)
    if marker is None:
        raise WatermarkKeyMissing("shield.watermark_key is not set")
    engine = create_app_engine(settings.db)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            users = list(await session.scalars(select(User).order_by(User.created_at)))
    finally:
        await engine.dispose()
    by_id = {u.id: u for u in users}
    ranking = marker.detect(text, by_id.keys())
    threshold = fwer_z_threshold(len(by_id), alpha, floor=settings.shield.watermark_z_threshold)
    matches = [a for a in ranking if a.z > threshold]

    def _row(a: Any) -> dict[str, Any]:
        u = by_id[a.user_id]
        return {
            "user_id": str(a.user_id),
            "display_name": u.display_name,
            "email": u.email,
            "z": round(a.z, 4),
            "agree": a.agree,
            "slots": a.slots,
            "key_id": a.key_id,
        }

    return {
        "candidates": len(by_id),
        "alpha": alpha,
        "fwer_z_threshold": round(threshold, 4),
        "slots_observed": ranking[0].slots if ranking else 0,
        "attributed": [_row(a) for a in matches],
        "top": [_row(a) for a in ranking[: max(top, 1)]],
    }
