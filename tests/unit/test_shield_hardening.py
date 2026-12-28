"""Stage 16 (US-10): Shield hardening & Kerckhoffs deployment parameterization unit tests.

Covers chunks 16.1-16.10:
- 16.1: EXPERT 3x safety multiplier & 0.95 cap on CoverageTracker
- 16.2: Rolling 90-day coverage window (4-month slow sweep + Atlas prefix)
- 16.3: Pre-embedding gate in AntiDistillationGuard (0 embed calls when refused; no double PoW)
- 16.4: AccountLocker revokes local sessions and invokes KeycloakAdmin.logout (best-effort)
- 16.5: FWER-adjusted watermark threshold (Bonferroni / NormalDist)
- 16.6: ShieldKeys HKDF domain separation, auth salt, and prod secret boot guard
- 16.7: Keyed BLAKE2b token hashes, HKDF-seeded k-means, HMAC query_hash
- 16.8: Bounded downward Seeded Threshold Jitter (monotonicity & ceiling invariants)
- 16.9: Private watermark lexicon, private canary templates, and previous_keys rotation
- 16.10: Keyed audit checkpoints (checkpoint_mac + parse_anchor + truncation/rewrite detection)
"""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import numpy as np
import pytest
from fakeredis import FakeAsyncRedis
from freezegun import freeze_time
from pydantic import SecretStr, ValidationError

from spoldzielnia_ai.audit.events import EventType
from spoldzielnia_ai.audit.verify import (
    GENESIS_HASH,
    ChainRow,
    check_chain,
    checkpoint_mac,
    parse_anchor,
    row_hash,
)
from spoldzielnia_ai.auth.crypto import derive_key
from spoldzielnia_ai.core.settings import (
    AuditVerifySettings,
    DbSettings,
    OidcSettings,
    RagSettings,
    RedisSettings,
    SecuritySettings,
    Settings,
    ShieldSettings,
)
from spoldzielnia_ai.rag.schemas import AnswerDraft, RagAnswer
from spoldzielnia_ai.rag.service import Outcome, Retrieval
from spoldzielnia_ai.shield.alerts import Alert, Notifier
from spoldzielnia_ai.shield.challenge import PowChallenges, solve
from spoldzielnia_ai.shield.clusters import kmeans
from spoldzielnia_ai.shield.coverage import (
    CoverageExceeded,
    CoverageLevel,
    CoverageTracker,
    Window,
)
from spoldzielnia_ai.shield.crypto import ShieldKeys, key_fingerprint, resolve_deployment_id
from spoldzielnia_ai.shield.guard import AntiDistillationGuard, Asker, ShieldBlocked
from spoldzielnia_ai.shield.honeypot import (
    SIGNATURE,
    HoneypotMonitor,
    canary_text,
    find_signatures,
    find_signatures_with_keys,
    load_canary_spec,
    make_signature,
    query_hash,
)
from spoldzielnia_ai.shield.locks import AccountLocker
from spoldzielnia_ai.shield.output import OutputShield
from spoldzielnia_ai.shield.output_verifier import OutputVerifier
from spoldzielnia_ai.shield.risk import RiskEngine, RiskStore
from spoldzielnia_ai.shield.semantic import SemanticAnomalyDetector, token_hashes
from spoldzielnia_ai.shield.thresholds import (
    EXPERT_RATIO_CAP,
    effective_coverage_ratios,
    effective_risk_levels,
    effective_semantic_min_queries,
    effective_verbatim_limits,
)
from spoldzielnia_ai.shield.watermark import (
    PAIRS,
    Watermarker,
    attributed,
    fwer_z_threshold,
    load_lexicon,
)
from tests.fixtures.shield import FakeLocker, FixedCorpus

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator
    from pathlib import Path

START = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
SEED_A = b"deployment-a-seed-0123456789abcdef0123456789"
SEED_B = b"deployment-b-seed-fedcba9876543210fedcba9876"


def _ids(n: int) -> list[UUID]:
    return [uuid4() for _ in range(n)]


# --- 16.1 & 16.2: 90d window & EXPERT 3x multiplier ---------------------------------------------


async def test_90d_window_cuts_off_multi_month_slow_sweep() -> None:
    """Stay under 5%/24h, 15%/7d and 25%/30d: month 2 still crosses 40% in 90 days."""
    locker = FakeLocker()
    config = ShieldSettings(
        coverage_24h_max=0.05,
        coverage_7d_max=0.15,
        coverage_30d_max=0.25,
        coverage_90d_max=0.40,
        min_blocks_before_lock=50,
        threshold_jitter_fraction=0.0,
    )
    tracker = CoverageTracker(FakeAsyncRedis(), FixedCorpus(1000, 100), config, locker)
    user = uuid4()

    with freeze_time(START) as clock:
        # Month 1: 12% in week 1 (4% x 3 days), 12% in week 2 (4% x 3 days) => 24% (< 25%/30d)
        for _ in range(3):
            await tracker.admit(user, _ids(40), [])
            clock.tick(timedelta(days=2))
        clock.tick(timedelta(days=6))
        for _ in range(3):
            await tracker.admit(user, _ids(40), [])
            clock.tick(timedelta(days=2))
        assert (await tracker.check(user)).usage[Window.D30].blocks == 240

        # Wait until day 32 so the 30-day window rolls clean, while 90d retains month 1.
        clock.tick(timedelta(days=35))
        assert (await tracker.check(user)).usage[Window.D30].blocks == 0
        assert (await tracker.check(user)).usage[Window.D90].blocks == 240

        # Month 2: 160 more blocks brings 90d to 400 (40%, allowed), next 1 block locks at 90d.
        for _ in range(4):
            await tracker.admit(user, _ids(40), [])
            clock.tick(timedelta(days=3))
        assert (await tracker.check(user)).usage[Window.D90].blocks == 400

        with pytest.raises(CoverageExceeded) as exc:
            await tracker.admit(user, _ids(1), [])

    assert exc.value.status.tripped == Window.D90
    assert exc.value.account_locked
    assert locker.locked == [(user, "coverage_90d", EventType.COVERAGE_LOCK)]


async def test_atlas_prefix_inherits_90d_window() -> None:
    locker = FakeLocker()
    config = ShieldSettings(
        coverage_24h_max=0.20,
        coverage_7d_max=0.30,
        coverage_30d_max=0.35,
        coverage_90d_max=0.40,
        min_blocks_before_lock=10,
        threshold_jitter_fraction=0.0,
    )
    tracker = CoverageTracker(
        FakeAsyncRedis(), FixedCorpus(100, 10), config, locker, prefix="covatlas"
    )
    user = uuid4()
    with freeze_time(START) as clock:
        await tracker.admit(user, _ids(20), [])
        clock.tick(timedelta(days=32))
        await tracker.admit(user, _ids(20), [])
        clock.tick(timedelta(days=2))
        with pytest.raises(CoverageExceeded) as exc:
            await tracker.admit(user, _ids(1), [])
    assert exc.value.status.tripped == Window.D90
    assert locker.locked == [(user, "coverage_90d", EventType.COVERAGE_LOCK)]


async def test_expert_3x_safety_cap_allows_normal_work_and_caps_at_95_percent() -> None:
    locker = FakeLocker()
    config = ShieldSettings(
        coverage_24h_max=0.05,
        coverage_7d_max=0.15,
        coverage_30d_max=0.25,
        coverage_90d_max=0.40,
        min_blocks_before_lock=20,
        threshold_jitter_fraction=0.0,
    )
    tracker = CoverageTracker(FakeAsyncRedis(), FixedCorpus(200, 20), config, locker)
    expert = uuid4()

    with freeze_time(START) as clock:
        # 20% in 7d exceeds a member's 15% cap, but is well within an expert's 45% (3x) cap.
        # Expert's 24h cap is 3x * 5% = 15% (30 blocks/24h); add 20 blocks every 25h (stays < 7d).
        for _ in range(2):
            await tracker.admit(expert, _ids(20), [], limit_multiplier=3.0)
            clock.tick(timedelta(hours=25))
        assert (await tracker.check(expert, limit_multiplier=3.0)).level == CoverageLevel.OK

        # 3x of 40% (90d) is capped at EXPERT_RATIO_CAP (0.95), never 1.20.
        ratios = effective_coverage_ratios(config, None, expert, limit_multiplier=3.0)
        assert ratios["7d"] == pytest.approx(0.45)
        assert ratios["90d"] == pytest.approx(EXPERT_RATIO_CAP)

        # Add 50 more blocks over 3 days (total 90 blocks = 45% in ~5 days); +1 crosses 45% 7d cap.
        for batch in (20, 20, 10):
            await tracker.admit(expert, _ids(batch), [], limit_multiplier=3.0)
            clock.tick(timedelta(hours=25))
        with pytest.raises(CoverageExceeded) as exc:
            await tracker.admit(expert, _ids(1), [], limit_multiplier=3.0)
        assert exc.value.status.tripped == Window.D7
        assert locker.locked == [(expert, "coverage_7d", EventType.COVERAGE_LOCK)]


def test_coverage_90d_must_not_shrink_below_30d() -> None:
    with pytest.raises(ValidationError):
        ShieldSettings(coverage_30d_max=0.30, coverage_90d_max=0.25)


# --- 16.3: Pre-embedding gate in AntiDistillationGuard ------------------------------------------


class _SpyRag:
    def __init__(self) -> None:
        self.embed_calls = 0
        self.ask_calls = 0

    async def embed(self, _question: str) -> Any:
        self.embed_calls += 1
        return type("Q", (), {"vector": [1.0, 0.0, 0.0, 0.0]})()

    async def ask(self, _question: str, **_kwargs: Any) -> Outcome:
        self.ask_calls += 1
        retrieval = Retrieval([1.0, 0.0, 0.0, 0.0], [])
        return Outcome(retrieval, [], [], AnswerDraft(answer_markdown="ok", citations=[]))

    def no_position(self, request_id: UUID, _locale: str = "pl") -> RagAnswer:
        return RagAnswer(
            answer_markdown="no position",
            citations=[],
            no_official_position=True,
            request_id=request_id,
        )

    async def answer(
        self, _outcome: Outcome, text: str, request_id: UUID, _locale: str = "pl"
    ) -> RagAnswer:
        return RagAnswer(answer_markdown=text, citations=[], request_id=request_id)


class _DummySession:
    @asynccontextmanager
    async def begin(self) -> AsyncGenerator[None]:
        yield


class _NoopFactory:
    def __call__(self) -> Any:
        return self

    async def __aenter__(self) -> _DummySession:
        return _DummySession()

    async def __aexit__(self, *_args: object) -> None:
        return None


class _MemoryNotifier(Notifier):
    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    async def notify(self, alert: Alert) -> None:
        self.alerts.append(alert)


async def _make_guard(
    monkeypatch: pytest.MonkeyPatch,
    *,
    settings: ShieldSettings | None = None,
    corpus_blocks: int = 1000,
) -> tuple[AntiDistillationGuard, _SpyRag, RiskStore, CoverageTracker, FakeLocker]:
    from spoldzielnia_ai.audit import service as audit_service

    monkeypatch.setattr(audit_service.AuditService, "record", AsyncMock())
    redis = FakeAsyncRedis()
    s = settings or ShieldSettings(
        pow_difficulty_bits=4,
        pow_escalation_bits=0,
        elevated_delay_ms=(0, 0),
        threshold_jitter_fraction=0.0,
    )
    locker = FakeLocker()
    store = RiskStore(redis, s)
    coverage = CoverageTracker(redis, FixedCorpus(corpus_blocks, 50), s, locker)
    spy_rag = _SpyRag()
    factory = _NoopFactory()
    guard = AntiDistillationGuard(
        rag=spy_rag,  # type: ignore[arg-type]
        coverage=coverage,
        semantic=SemanticAnomalyDetector(redis, s),
        honeypots=HoneypotMonitor(
            redis,
            factory,  # type: ignore[arg-type]
            store,
            locker,
            _MemoryNotifier(),
            s,
        ),
        output=OutputShield(
            factory,  # type: ignore[arg-type]
            store,
            s,
            None,
        ),
        risk=RiskEngine(store, s),
        incidents=store,
        challenges=PowChallenges(redis, s.pow_difficulty_bits, s.pow_ttl_seconds),
        locker=locker,
        factory=factory,  # type: ignore[arg-type]
        settings=s,
        rag_settings=RagSettings(),
    )
    return guard, spy_rag, store, coverage, locker


async def test_pre_embed_gate_skips_embed_when_high_without_pow_and_does_not_double_redeem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard, spy_rag, store, _, _ = await _make_guard(monkeypatch)
    user = uuid4()
    asker = Asker(user, mfa_satisfied=False, auth_time=None, step_up_url="/step-up")
    await store.add(user, 0.55)  # already HIGH before embedding

    with pytest.raises(ShieldBlocked) as exc:
        await guard.ask(asker, "Jak leczyć warrozę jesienią?")
    assert exc.value.status_code == 401
    assert spy_rag.embed_calls == 0  # embedder never touched

    # Solve the issued PoW puzzle once: passes pre-check and is NOT redeemed a second time.
    detail = cast("dict[str, Any]", exc.value.detail)
    puzzle = cast("dict[str, Any]", detail["pow"])
    nonce = str(puzzle["nonce"])
    difficulty = int(puzzle["difficulty"])
    solution = f"{nonce}:{solve(nonce, difficulty)}"
    answer = await guard.ask(asker, "Jak leczyć warrozę jesienią?", pow_solution=solution)
    assert answer.answer_markdown == "ok"
    assert spy_rag.embed_calls == 1
    assert spy_rag.ask_calls == 1


async def test_pre_embed_gate_skips_embed_when_critical_or_over_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard, spy_rag, store, coverage, locker = await _make_guard(
        monkeypatch,
        settings=ShieldSettings(
            min_blocks_before_lock=5,
            coverage_24h_max=0.10,
            elevated_delay_ms=(0, 0),
            threshold_jitter_fraction=0.0,
        ),
        corpus_blocks=100,
    )
    user_crit = uuid4()
    await store.add(user_crit, 0.75)
    with pytest.raises(ShieldBlocked) as exc:
        await guard.ask(Asker(user_crit, False, None, "/step-up"), "Pytanie")
    assert exc.value.status_code == 403
    assert spy_rag.embed_calls == 0
    assert locker.locked[-1][0] == user_crit

    user_cov = uuid4()
    await coverage.record(user_cov, _ids(12), [])  # 12% > 10% 24h cap
    with pytest.raises(ShieldBlocked) as exc_cov:
        await guard.ask(Asker(user_cov, False, None, "/step-up"), "Pytanie")
    assert exc_cov.value.status_code == 429
    assert spy_rag.embed_calls == 0


# --- 16.4: AccountLocker session revocation & Keycloak logout -----------------------------------


class _FakeUser:
    def __init__(self, uid: UUID, sub: str, issuer: str = "https://idp.example/realm") -> None:
        self.id = uid
        self.oidc_subject = sub
        self.oidc_issuer = issuer
        self.is_locked = False
        self.locked_reason: str | None = None
        self.locked_at: Any = None


class _FakeDbSession:
    def __init__(self, user: _FakeUser) -> None:
        self._user = user

    @asynccontextmanager
    async def begin(self) -> AsyncGenerator[None]:
        yield

    async def get(self, _model: Any, uid: UUID, **_kwargs: Any) -> _FakeUser | None:
        return self._user if uid == self._user.id else None


class _FakeFactory:
    def __init__(self, user: _FakeUser) -> None:
        self._session = _FakeDbSession(user)

    def __call__(self) -> Any:
        return self

    async def __aenter__(self) -> _FakeDbSession:
        return self._session

    async def __aexit__(self, *_args: object) -> None:
        return None


async def test_account_locker_revokes_sessions_and_logs_out_idp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from spoldzielnia_ai.audit import service as audit_service

    monkeypatch.setattr(audit_service.AuditService, "record", AsyncMock())
    uid = uuid4()
    user = _FakeUser(uid, "kc-sub-123")
    revoke = AsyncMock(return_value=2)
    idp_logout = AsyncMock()
    notifier = _MemoryNotifier()

    locker = AccountLocker(
        _FakeFactory(user),  # type: ignore[arg-type]
        notifier,
        revoke_sessions=revoke,
        idp_logout=idp_logout,
    )
    locked = await locker.lock(uid, "coverage_7d", EventType.COVERAGE_LOCK)

    assert locked is True
    assert user.is_locked is True
    revoke.assert_awaited_once_with(uid)
    idp_logout.assert_awaited_once_with("kc-sub-123")
    assert len(notifier.alerts) == 1


async def test_account_locker_succeeds_even_when_idp_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from spoldzielnia_ai.audit import service as audit_service

    monkeypatch.setattr(audit_service.AuditService, "record", AsyncMock())
    uid = uuid4()
    user = _FakeUser(uid, "kc-sub-999")
    revoke = AsyncMock(return_value=1)
    idp_logout = AsyncMock(side_effect=RuntimeError("idp down"))
    notifier = _MemoryNotifier()

    locker = AccountLocker(
        _FakeFactory(user),  # type: ignore[arg-type]
        notifier,
        revoke_sessions=revoke,
        idp_logout=idp_logout,
    )
    assert await locker.lock(uid, "honeypot", EventType.SHIELD_DECISION) is True
    assert user.is_locked is True
    assert len(notifier.alerts) == 1


# --- 16.5: FWER-adjusted watermark threshold ----------------------------------------------------


def test_fwer_z_threshold_scales_with_candidate_population() -> None:
    z100 = fwer_z_threshold(100, alpha=0.001)
    z1000 = fwer_z_threshold(1_000, alpha=0.001)
    z10000 = fwer_z_threshold(10_000, alpha=0.001)
    assert z100 == pytest.approx(4.265, abs=0.01)
    assert z1000 == pytest.approx(4.753, abs=0.01)
    assert z10000 == pytest.approx(5.199, abs=0.01)
    assert z100 < z1000 < z10000
    # Floor protects small populations.
    assert fwer_z_threshold(1, alpha=0.05, floor=4.0) == 4.0

    # At M=1000, z=4.2 does not pass FWER <= 0.1%.
    marker = Watermarker(b"test-key-0123456789abcdef01234567")
    fake_attr = marker.score("ponadto", uuid4())
    from dataclasses import replace

    high_but_unadjusted = [replace(fake_attr, z=4.2)]
    assert attributed(high_but_unadjusted, 4.0) == high_but_unadjusted
    assert attributed(high_but_unadjusted, 4.0, fwer_alpha=0.001, candidate_count=1000) == []


# --- 16.6: ShieldKeys HKDF, deployment salt & prod secret boot guard ----------------------------


def test_shield_keys_domain_and_deployment_separation() -> None:
    keys_a = ShieldKeys.from_seed(SEED_A, "coop-a.example.org")
    keys_a_again = ShieldKeys.from_seed(SEED_A, "COOP-A.example.org")
    keys_b = ShieldKeys.from_seed(SEED_B, "coop-a.example.org")
    keys_other_dep = ShieldKeys.from_seed(SEED_A, "coop-b.example.org")

    assert keys_a == keys_a_again
    assert keys_a.semantic_token_key != keys_b.semantic_token_key
    assert keys_a.semantic_token_key != keys_other_dep.semantic_token_key
    assert keys_a.cluster_seed != keys_b.cluster_seed
    assert keys_a.query_hash_key != keys_a.threshold_key
    assert keys_a.audit_checkpoint_key != keys_a.semantic_token_key
    assert resolve_deployment_id(None, "https://Coop.Example.Org/api/auth/callback") == (
        "https://coop.example.org"
    )
    assert derive_key("secret", "csrf", "dep-a") != derive_key("secret", "csrf", "dep-b")


@pytest.mark.parametrize("missing", ["seed", "watermark_key", "honeypot_key"])
def test_prod_refuses_to_boot_without_or_with_weak_shield_secrets(
    tmp_path: Path, missing: str
) -> None:
    shield_kwargs: dict[str, SecretStr | None] = {
        "seed": SecretStr("s" * 32),
        "watermark_key": SecretStr("w" * 32),
        "honeypot_key": SecretStr("h" * 32),
    }
    base = {
        "_env_file": None,
        "_secrets_dir": tmp_path / "empty",
        "environment": "prod",
        "db": DbSettings(app_password=SecretStr("app-pw")),
        "redis": RedisSettings(password=SecretStr("redis-pw")),
        "oidc": OidcSettings(client_secret=SecretStr("oidc-secret")),
        "security": SecuritySettings(
            session_secret=SecretStr("session-secret"),
            kek=SecretStr("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="),
        ),
    }
    # Valid prod config succeeds
    valid = Settings(**base, shield=ShieldSettings(**shield_kwargs))  # type: ignore[arg-type]
    assert valid.environment == "prod"

    # Missing secret fails
    broken = {**shield_kwargs, missing: None}
    with pytest.raises(ValidationError, match=f"shield.{missing}"):
        Settings(**base, shield=ShieldSettings(**broken))  # type: ignore[arg-type]

    # Too short secret (< 32 chars) fails
    weak = {**shield_kwargs, missing: SecretStr("short-key")}
    with pytest.raises(ValidationError, match=f"shield.{missing}"):
        Settings(**base, shield=ShieldSettings(**weak))  # type: ignore[arg-type]


# --- 16.7: Keyed BLAKE2b, seeded k-means, HMAC query_hash ---------------------------------------


def test_keyed_token_hashes_seeded_kmeans_and_hmac_query_hash() -> None:
    keys_a = ShieldKeys.from_seed(SEED_A, "dep-a")
    keys_b = ShieldKeys.from_seed(SEED_B, "dep-b")

    h_unkeyed = token_hashes("Jak leczyć warrozę w rozdziale 3?")
    h_a = token_hashes("Jak leczyć warrozę w rozdziale 3?", key=keys_a.semantic_token_key)
    h_b = token_hashes("Jak leczyć warrozę w rozdziale 3?", key=keys_b.semantic_token_key)
    assert h_a != h_unkeyed
    assert h_a != h_b
    assert h_a == token_hashes("Jak leczyć warrozę w rozdziale 9?", key=keys_a.semantic_token_key)

    qh_a = query_hash("Jak leczyć warrozę?", key=keys_a.query_hash_key)
    qh_b = query_hash("Jak leczyć warrozę?", key=keys_b.query_hash_key)
    assert qh_a != qh_b
    assert qh_a != hashlib.sha256("Jak leczyć warrozę?".encode()).hexdigest()

    # Determinism for one seed vs distinct centroid order/partition for another seed.
    rng = np.random.default_rng(42)
    pts = rng.normal(size=(60, 16)).astype(np.float32)
    c1 = kmeans(pts, 6, seed=keys_a.cluster_seed)
    c1_repeat = kmeans(pts[::-1], 6, seed=keys_a.cluster_seed)
    c2 = kmeans(pts, 6, seed=keys_b.cluster_seed)
    assert np.allclose(c1, c1_repeat)
    assert not np.allclose(c1, c2)


# --- 16.8: Bounded downward Seeded Threshold Jitter ---------------------------------------------


def test_threshold_jitter_never_loosens_and_preserves_monotonicity() -> None:
    settings = ShieldSettings(threshold_jitter_fraction=0.15)
    keys_a = ShieldKeys.from_seed(SEED_A, "dep-a")
    keys_b = ShieldKeys.from_seed(SEED_B, "dep-b")

    for _ in range(50):
        uid = uuid4()
        r = effective_coverage_ratios(settings, keys_a.threshold_key, uid)
        assert r["24h"] <= r["7d"] <= r["30d"] <= r["90d"]
        assert settings.coverage_24h_max * 0.85 <= r["24h"] <= settings.coverage_24h_max
        assert settings.coverage_7d_max * 0.85 <= r["7d"] <= settings.coverage_7d_max
        assert settings.coverage_30d_max * 0.85 <= r["30d"] <= settings.coverage_30d_max
        assert settings.coverage_90d_max * 0.85 <= r["90d"] <= settings.coverage_90d_max
        min_q = effective_semantic_min_queries(settings, keys_a.threshold_key, uid)
        assert 4 <= min_q <= 7

    ov_a, rl_a, sp_a = effective_verbatim_limits(settings, keys_a.threshold_key)
    ov_b, rl_b, sp_b = effective_verbatim_limits(settings, keys_b.threshold_key)
    assert settings.verbatim_overlap_max * 0.85 <= ov_a <= settings.verbatim_overlap_max
    assert settings.verbatim_rouge_l_max * 0.85 <= rl_a <= settings.verbatim_rouge_l_max
    assert int(settings.verbatim_span_max_words * 0.85) <= sp_a <= settings.verbatim_span_max_words
    assert (ov_a, rl_a, sp_a) != (ov_b, rl_b, sp_b)

    e, h, c = effective_risk_levels(settings, keys_a.threshold_key)
    assert 0.05 <= e < h < c == settings.risk_critical
    assert e <= settings.risk_elevated
    assert h <= settings.risk_high

    # OutputVerifier honors jittered span limit (a verbatim block > base 40 words is still blocked).
    verifier = OutputVerifier(settings, threshold_key=keys_a.threshold_key)
    long_block = " ".join(f"slowo{i}" for i in range(45))
    assert verifier.verify(long_block, [long_block]).blocked is True


# --- 16.9: Private watermark lexicon, private canary templates & previous_keys rotation ---------


def test_private_watermark_lexicon_survives_public_mit_canonicalizer_and_key_rotation(
    tmp_path: Path,
) -> None:
    private_pairs = [
        ["woskowy", "woszczany"],
        ["pasiecznik", "hodowca"],
        ["pożytek", "nektarowanie"],
        ["ramka", "plasterek"],
        ["dennica", "podstawa"],
        ["korpusik", "nadstawka"],
        ["podkarmiaczka", "karmnik"],
        ["matówka", "matecznik"],
        ["przeglądowy", "lustracyjny"],
        ["miodobranie", "wirowanie"],
        ["wylotek", "otwór"],
        ["powałka", "przykrywa"],
        ["zatwór", "przegroda"],
        ["kłębowisko", "skupisko"],
        ["czerwienie", "składanie"],
        ["rojowy", "podziałowy"],
        ["oblot", "przelot"],
        ["odsklepianie", "otwieranie"],
        ["podkurzacz", "dymka"],
        ["dłuto", "skrobak"],
    ]
    lex_file = tmp_path / "watermark_lexicon.json"
    lex_file.write_text(json.dumps({"pl": private_pairs}, ensure_ascii=False), encoding="utf-8")

    old_key = b"old-watermark-key-0123456789abcdef"
    new_key = b"new-watermark-key-fedcba9876543210"
    tables = load_lexicon(lex_file, mode="merge")
    old_marker = Watermarker(old_key, tables=tables)
    alice = uuid4()

    sample = (
        "Ponadto pasiecznik sprawdza ramka, dennica, korpusik, podkarmiaczka oraz matówka. "
        "Należy ocenić pożytek, miodobranie, wylotek, powałka i zatwór. "
        "Jednak kłębowisko, czerwienie, oblot, odsklepianie, podkurzacz i dłuto mają "
        "charakter woskowy, przeglądowy oraz rojowy."
    )
    leaked = old_marker.apply(sample, alice)

    # Attacker copies PAIRS straight from the public MIT repo and canonicalizes every pair to [0].
    stripped = leaked
    for a, b in PAIRS:
        stripped = re.sub(rf"(?<!\w){re.escape(b)}(?!\w)", a, stripped, flags=re.IGNORECASE)

    # Even after stripping ALL public MIT pairs AND rotating to new_key, private slots +
    # previous_keys still attribute the leak to Alice with old_key's key_id!
    rotated_settings = ShieldSettings(
        watermark_key=SecretStr(new_key.decode()),
        watermark_previous_keys=[SecretStr(old_key.decode())],
        watermark_lexicon_path=str(lex_file),
        watermark_lexicon_mode="merge",
    )
    rotated = Watermarker.from_settings(rotated_settings)
    assert rotated is not None
    ranking = rotated.detect(stripped, [uuid4() for _ in range(50)] + [alice])
    assert ranking[0].user_id == alice
    assert ranking[0].z > 4.0
    assert ranking[0].key_id == key_fingerprint("watermark", old_key)


def test_private_canary_templates_avoid_default_regex_and_verify_rotated_keys(
    tmp_path: Path,
) -> None:
    tpl_file = tmp_path / "canaries.json"
    tpl_file.write_text(
        json.dumps(
            {
                "prefix": "UCH",
                "topics": ["certyfikacji miodu", "badań pyłku", "norm jakości", "opakowań"],
                "measures": ["protokół laboratoryjny"],
                "templates": [
                    "Uchwała komisji nr {signature} w sprawie {a}, {b} i {c} ({measure})."
                ],
                "signature_format": "{prefix}.{year}.{nonce}.{mac}",
                "signature_regex": r"\b([A-Z]{2,5})\.(\d{4})\.([A-Z2-7]{4})\.([A-Z2-7]{4})\b",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # Note: capture group order must be (prefix, nonce, mac, year); test catches wrong group order!
    with pytest.raises(ValueError, match="signature_regex"):
        load_canary_spec(tpl_file)

    # Correct capture group order (prefix, nonce, mac, year) with custom dot-delimited format:
    tpl_file.write_text(
        json.dumps(
            {
                "prefix": "UCH",
                "topics": ["certyfikacji miodu", "badań pyłku", "norm jakości", "opakowań"],
                "measures": ["protokół laboratoryjny"],
                "templates": [
                    "Uchwała komisji nr {signature} w sprawie {a}, {b} i {c} ({measure})."
                ],
                "signature_format": "{prefix}.{nonce}.{mac}.{year}",
                "signature_regex": r"\b([A-Z]{2,5})\.([A-Z2-7]{4})\.([A-Z2-7]{4})\.(\d{4})\b",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    spec = load_canary_spec(tpl_file)
    old_key = b"old-honeypot-key-0123456789abcdef"
    new_key = b"new-honeypot-key-fedcba9876543210"

    sig_old = make_signature(old_key, spec.prefix or "UCH", 2026, spec=spec)
    text = canary_text(sig_old, START, spec=spec)
    # Default MIT regex PSZ-XXXXYYYY/YYYY cannot find or strip this canary!
    assert SIGNATURE.search(text) is None
    assert "PSZ-" not in text

    # Rotated verifier with new_key + previous_keys=[old_key] verifies it and reports old key_id.
    assert find_signatures(text, new_key, spec=spec) == []
    hits = find_signatures_with_keys(text, new_key, previous_keys=[old_key], spec=spec)
    assert hits == [(sig_old.upper(), key_fingerprint("honeypot", old_key))]


# --- 16.10: Keyed audit checkpoints & anchor verification ---------------------------------------


async def test_audit_checkpoint_mac_and_anchor_detect_truncation_and_rewrite() -> None:
    key = ShieldKeys.from_seed(SEED_A, "dep-a").audit_checkpoint_key

    def _build_rows(payloads: list[str]) -> list[ChainRow]:
        prev = GENESIS_HASH
        out: list[ChainRow] = []
        for idx, canonical in enumerate(payloads, start=1):
            h = row_hash(prev, canonical)
            out.append(ChainRow(idx, prev, h, canonical))
            prev = h
        return out

    async def _aiter(items: list[ChainRow]) -> AsyncIterator[ChainRow]:
        for item in items:
            yield item

    rows = _build_rows(['{"e":1}', '{"e":2}', '{"e":3}'])
    r1 = await check_chain(_aiter(rows[:2]))
    assert r1.ok
    assert r1.head_id == 2
    mac = checkpoint_mac(key, r1.head_id, r1.head_hash)
    anchor_str = f"{r1.head_id}:{r1.head_hash.hex()}:{mac}"
    anchor = parse_anchor(anchor_str)

    # Extended log (rows 1..3) still matches the anchored checkpoint at row 2.
    r_ext = await check_chain(_aiter(rows), anchor=anchor, checkpoint_key=key)
    assert r_ext.ok
    assert r_ext.anchor_matched is True

    # Truncated log (only row 1) fails anchor check.
    r_trunc = await check_chain(_aiter(rows[:1]), anchor=anchor, checkpoint_key=key)
    assert not r_trunc.ok
    assert r_trunc.anchor_reason == "anchor_missing_or_truncated"

    # Rewritten log (row 2 altered and chain recomputed!) fails anchor hash check.
    rewritten = _build_rows(['{"e":1}', '{"e":999}', '{"e":3}'])
    r_rew = await check_chain(_aiter(rewritten), anchor=anchor, checkpoint_key=key)
    assert not r_rew.ok
    assert r_rew.anchor_reason == "anchor_hash_mismatch"

    # Wrong checkpoint key fails MAC check.
    wrong_key = ShieldKeys.from_seed(SEED_B, "dep-a").audit_checkpoint_key
    r_bad_mac = await check_chain(_aiter(rows), anchor=anchor, checkpoint_key=wrong_key)
    assert not r_bad_mac.ok
    assert r_bad_mac.anchor_reason == "anchor_mac_invalid"

    # AuditVerifySettings derives the exact same checkpoint key from shield.seed + deployment_id.
    avs = AuditVerifySettings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        _secrets_dir="/nonexistent",  # pyright: ignore[reportCallIssue]
        db=DbSettings(app_password=SecretStr("pw")),
        shield=ShieldSettings(seed=SecretStr(SEED_A.decode())),
        deployment_id="dep-a",
    )
    assert avs.checkpoint_key() == key


# --- 16.1 & 16.10: Direct handler unit tests for Wiki SUPERSEDED/EXPERT and ChainOut MAC --------


async def test_wiki_get_article_meters_superseded_and_applies_3x_for_expert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from spoldzielnia_ai.api import wiki as wiki_api
    from spoldzielnia_ai.db.enums import ArticleStatus, ConsentStatus, Role

    author_id, member_id, expert_id = uuid4(), uuid4(), uuid4()
    block_id, article_id = uuid4(), uuid4()

    article = SimpleNamespace(
        id=article_id,
        title="Artykul",
        status=ArticleStatus.SUPERSEDED,
        version=1,
        last_verified_at=START,
        supersedes_id=None,
        superseded_by_id=None,
        review_alert=None,
        is_hidden=False,
    )
    block = SimpleNamespace(
        id=block_id,
        position=0,
        author_id=author_id,
        consent_status=ConsentStatus.ACTIVE,
        content="Tresc bloku",
    )

    class _FakeWikiSession:
        async def get(self, _model: Any, _aid: UUID) -> Any:
            return article

        async def scalars(self, _stmt: Any) -> list[Any]:
            return [block]

    monkeypatch.setattr(
        wiki_api,
        "_authors",
        AsyncMock(return_value={article_id: [wiki_api.AuthorOut(id=author_id, display_name="A")]}),
    )
    monkeypatch.setattr(wiki_api, "_approving_experts", AsyncMock(return_value=[]))

    admit_calls: list[tuple[UUID, list[UUID], float]] = []

    class _SpyCoverage:
        async def admit(
            self,
            user_id: UUID,
            blocks: list[UUID],
            _articles: list[UUID],
            *,
            limit_multiplier: float = 1.0,
        ) -> None:
            admit_calls.append((user_id, list(blocks), limit_multiplier))

    req = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(shield=ShieldSettings(expert_coverage_multiplier=3.0))
            )
        )
    )

    member_principal = SimpleNamespace(
        id=member_id,
        user=SimpleNamespace(roles=[Role.MEMBER]),
        mfa_satisfied=False,
    )
    expert_principal = SimpleNamespace(
        id=expert_id,
        user=SimpleNamespace(roles=[Role.MEMBER, Role.EXPERT]),
        mfa_satisfied=True,
    )

    # SUPERSEDED article read by member -> multiplier 1.0
    await wiki_api.get_article(
        article_id,
        req,  # type: ignore[arg-type]
        member_principal,  # type: ignore[arg-type]
        _FakeWikiSession(),  # type: ignore[arg-type]
        _SpyCoverage(),  # type: ignore[arg-type]
    )
    # SUPERSEDED article read by EXPERT+MFA -> multiplier 3.0
    await wiki_api.get_article(
        article_id,
        req,  # type: ignore[arg-type]
        expert_principal,  # type: ignore[arg-type]
        _FakeWikiSession(),  # type: ignore[arg-type]
        _SpyCoverage(),  # type: ignore[arg-type]
    )
    assert admit_calls == [
        (member_id, [block_id], 1.0),
        (expert_id, [block_id], 3.0),
    ]

    # IN_REVIEW article read by EXPERT+MFA -> exempt (no admit call)
    article.status = ArticleStatus.IN_REVIEW
    admit_calls.clear()
    await wiki_api.get_article(
        article_id,
        req,  # type: ignore[arg-type]
        expert_principal,  # type: ignore[arg-type]
        _FakeWikiSession(),  # type: ignore[arg-type]
        _SpyCoverage(),  # type: ignore[arg-type]
    )
    assert admit_calls == []


async def test_admin_audit_log_verify_returns_keyed_checkpoint_mac(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from spoldzielnia_ai.api import admin as admin_api
    from spoldzielnia_ai.audit.verify import ChainReport

    report = ChainReport(rows=5, head_id=5, head_hash=b"\xaa" * 32)
    monkeypatch.setattr(admin_api, "verify_chain", AsyncMock(return_value=report))
    monkeypatch.setattr(admin_api, "record_access", AsyncMock())

    key = ShieldKeys.from_seed(SEED_A, "dep-a").audit_checkpoint_key
    req = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                engine=object(),
                session_factory=object(),
                settings=SimpleNamespace(audit_checkpoint_key=lambda: key),
            )
        )
    )
    principal = SimpleNamespace(id=uuid4())
    out = await admin_api.audit_log_verify(req, principal)  # type: ignore[arg-type]
    assert out.ok is True
    assert out.checkpoint_mac == checkpoint_mac(key, 5, b"\xaa" * 32)
