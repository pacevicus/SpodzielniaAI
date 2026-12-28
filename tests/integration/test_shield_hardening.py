"""Stage 16 (US-10) integration tests: Wiki SUPERSEDED & EXPERT 3x coverage, 90d admin
coverage limits, keyed audit checkpoint_mac, and Keycloak logout on shield lock."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from spoldzielnia_ai.db.enums import ArticleStatus, Role
from spoldzielnia_ai.db.models import User, WikiArticle
from spoldzielnia_ai.db.session import SessionFactory, create_session_factory
from spoldzielnia_ai.shield.coverage import CorpusCounter, CoverageTracker, Window
from tests.fixtures.corpus import ARTICLES, BLOCKS, shield_settings
from tests.fixtures.governance import governance_harness
from tests.fixtures.wiki import make_article, make_user

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from qdrant_client import AsyncQdrantClient

    from spoldzielnia_ai.core.settings import Settings
    from tests.fixtures.app import Harness
    from tests.integration.conftest import QdrantInstance

pytestmark = pytest.mark.integration


@pytest.fixture
async def factory(fresh_db: str) -> AsyncIterator[SessionFactory]:
    engine = create_async_engine(fresh_db)
    yield create_session_factory(engine)
    await engine.dispose()


@pytest.fixture
async def h(
    settings: Settings,
    factory: SessionFactory,
    qdrant: AsyncQdrantClient,
    qdrant_server: QdrantInstance,
) -> AsyncIterator[Harness]:
    base = shield_settings(settings)
    tuned = base.model_copy(
        update={
            "shield": base.shield.model_copy(
                update={
                    "seed": SecretStr("integration-seed-0123456789abcdef0123456789"),
                    "threshold_jitter_fraction": 0.0,
                    "coverage_24h_max": 0.05,
                    "coverage_7d_max": 0.15,
                    "coverage_30d_max": 0.25,
                    "coverage_90d_max": 0.40,
                    "min_blocks_before_lock": 10,
                    "expert_coverage_multiplier": 3.0,
                }
            ),
            "keycloak_admin": base.keycloak_admin.model_copy(
                update={"client_secret": SecretStr("kc-admin-test-secret")}
            ),
        }
    )
    async with governance_harness(tuned, factory, qdrant, qdrant_server.url) as h:
        yield h


async def test_superseded_and_expert_wiki_reads_spend_coverage_and_logout_idp(
    h: Harness, factory: SessionFactory
) -> None:
    author = await make_user(factory)
    for i in range(ARTICLES):
        await make_article(
            factory,
            [(author, f"Treść artykułu {i}, blok {b}") for b in range(BLOCKS)],
            title=f"Artykuł {i}",
        )
    h.app.state.engine = factory.kw["bind"]
    logout_spy = AsyncMock()
    h.app.state.keycloak_admin.logout = logout_spy

    async with factory() as session:
        articles = list(
            await session.scalars(
                select(WikiArticle)
                .where(WikiArticle.status == ArticleStatus.CANONICAL)
                .order_by(WikiArticle.id)
            )
        )
        assert len(articles) >= 15
        # Mark one article SUPERSEDED and one IN_REVIEW to verify both rules.
        superseded_id = articles[0].id
        in_review_id = articles[1].id
        articles[0].status = ArticleStatus.SUPERSEDED
        articles[1].status = ArticleStatus.IN_REVIEW
        await session.commit()

    # 1. Member reading a SUPERSEDED article spends coverage just like CANONICAL.
    member = await h.login()
    resp = await member.client.get(f"/wiki/articles/{superseded_id}")
    assert resp.status_code == 200
    tracker = CoverageTracker(
        h.app.state.redis,
        CorpusCounter(h.app.state.redis, factory, 60),
        h.app.state.settings.shield,
    )
    assert (await tracker.check(UUID(member.user_id))).usage[Window.D7].blocks == 5

    # 2. Expert (with MFA) reading IN_REVIEW spends 0 coverage, while public Wiki reads spend
    # coverage up to 3x the member limit (15% 24h cap for expert vs 5% for member).
    expert = await h.login(roles=[Role.MEMBER.value, Role.EXPERT.value], amr=["otp"])
    assert (await expert.client.get(f"/wiki/articles/{in_review_id}")).status_code == 200
    assert (await tracker.check(UUID(expert.user_id))).usage[Window.D7].blocks == 0

    # Expert reads 4 canonical articles (20 blocks > member 5% 24h cap, allowed at 3x).
    for art in articles[2:6]:
        r = await expert.client.get(f"/wiki/articles/{art.id}")
        assert r.status_code == 200
    assert (await tracker.check(UUID(expert.user_id))).usage[Window.D7].blocks == 20

    # 3. Admin console exposes 90d limit and keyed audit checkpoint_mac.
    admin = await h.login(roles=[Role.MEMBER.value, Role.ADMIN.value], amr=["otp"])
    cov_resp = await admin.client.get("/admin/coverage")
    assert cov_resp.status_code == 200
    assert cov_resp.json()["limits"]["90d"] == pytest.approx(0.40)

    verify_resp = await admin.client.get("/admin/audit-log/verify")
    assert verify_resp.status_code == 200
    body = verify_resp.json()
    assert body["ok"] is True
    assert isinstance(body["checkpoint_mac"], str)
    assert len(body["checkpoint_mac"]) == 64

    # 4. Triggering a shield lock invokes KeycloakAdmin.logout for the locked user.
    from spoldzielnia_ai.audit.events import EventType
    from spoldzielnia_ai.shield.locks import AccountLocker

    async with factory() as session:
        user_row = await session.get(User, UUID(member.user_id))
        assert user_row is not None
        expected_sub = user_row.oidc_subject

    locker = AccountLocker(
        factory, h.app.state.notifier, idp_logout=h.app.state.keycloak_admin.logout
    )
    assert await locker.lock(UUID(member.user_id), "coverage_90d", EventType.COVERAGE_LOCK) is True
    logout_spy.assert_awaited_once_with(expected_sub)
