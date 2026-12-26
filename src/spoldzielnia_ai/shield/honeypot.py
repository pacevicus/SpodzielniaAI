"""Honeypot (canary) blocks (5.4, SECURITY.md layer 4).

**Canaries.** Plausible but fictitious internal procedures ("Procedura wewnętrzna
PSZ-7QK2M4XA/2026 dotycząca …"), generated from templates. Each carries a signature token
``{prefix}-{nonce}{mac}/{year}``: ``mac`` is an HMAC (``honeypot_key``) over the nonce, so a
token found anywhere can be verified without a database (``find_signatures``).

**Placement.** The text mixes three unrelated topics, and of several candidates the one whose
embedding sits most *between* two topic clusters (5.3) is kept: narrow member questions land
near one cluster and rarely reach it, broad sweeps do.

**Storage.** Blocks with ``is_honeypot=true``, authored by a system account, in one hidden
CANONICAL article (``is_hidden``): indexed and retrievable like real knowledge (Qdrant payload
``is_honeypot=true``), but never listed, served, reviewed, counted in coverage or clustered.

**Retrieval hook** (``HoneypotMonitor``, called by the guard): a hit is removed before
synthesis (gap G15, enforced in ``RAGService`` as well), adds ``honeypot_penalty`` to the
account's risk, is audited (``HONEYPOT_TRIGGERED``: honeypot ids and a hash of the query) and
alerts an admin. ``honeypot_lock_after`` hits within 30 days lock the account.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from spoldzielnia_ai.audit.events import EventType
from spoldzielnia_ai.audit.service import AuditService, AuditTarget
from spoldzielnia_ai.core.ids import uuid7
from spoldzielnia_ai.core.logging import get_logger
from spoldzielnia_ai.db.enums import ArticleStatus, ConsentStatus
from spoldzielnia_ai.db.models import ArticleBlock, User, WikiArticle
from spoldzielnia_ai.shield.alerts import Alert
from spoldzielnia_ai.shield.clusters import load_clusters, normalize
from spoldzielnia_ai.shield.crypto import key_fingerprint
from spoldzielnia_ai.vector.sync import reindex_articles

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from pydantic import JsonValue
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession

    from spoldzielnia_ai.core.settings import ShieldSettings
    from spoldzielnia_ai.db.session import SessionFactory
    from spoldzielnia_ai.shield.alerts import Notifier
    from spoldzielnia_ai.shield.locks import Locker
    from spoldzielnia_ai.shield.risk import RiskStore
    from spoldzielnia_ai.vector.embedding import Embedder
    from spoldzielnia_ai.vector.revalidate import LiveBlock
    from spoldzielnia_ai.vector.sync import VectorSync

log = get_logger(__name__)

SYSTEM_ISSUER = "urn:spoldzielnia:system"
SYSTEM_SUBJECT = "honeypot"
HIDDEN_TITLE = "Archiwum procedur wewnętrznych"
HITS_TTL_SECONDS = 30 * 86400
MAX_PER_INJECTION = 20
CANDIDATES = 5

_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
SIGNATURE = re.compile(r"\b([A-Z]{2,5})-([A-Z2-7]{4})([A-Z2-7]{4})/(\d{4})\b")

TOPICS = (
    "leczenia warrozy",
    "zimowli rodzin pszczelich",
    "wymiany matek pszczelich",
    "dokarmiania jesiennego",
    "pozyskiwania pyłku kwiatowego",
    "rejestracji pasiek w inspektoracie weterynarii",
    "rozliczania sprzedaży bezpośredniej miodu",
    "transportu uli na pożytki",
    "kontroli zgnilca amerykańskiego",
    "pozyskiwania propolisu",
    "ubezpieczenia pasiek",
    "znakowania słoików z miodem",
    "odkładów i podziału rodzin",
    "dezynfekcji sprzętu pasiecznego",
)
MEASURES = (
    "dwuetapową kartę kontroli ula",
    "protokół obserwacji osypu",
    "rejestr zabiegów weterynaryjnych",
    "tygodniowy arkusz przeglądu",
    "procedurę zgłoszeń do koordynatora rejonu",
    "kwartalne sprawozdanie pasieczne",
)
MONTHS = (
    "stycznia",
    "lutego",
    "marca",
    "kwietnia",
    "maja",
    "czerwca",
    "lipca",
    "sierpnia",
    "września",
    "października",
    "listopada",
    "grudnia",
)
TEMPLATE = (
    "Procedura wewnętrzna {signature} dotycząca {a}, {b} oraz {c}. Zgodnie z ustaleniami Rady "
    "Ekspertów z {month} {year} r. pasieki członkowskie prowadzą {measure} i przekazują wyniki "
    "do rejestru {register} w terminie {days} dni od zakończenia sezonu."
)
DEFAULT_SIGNATURE_FORMAT = "{prefix}-{nonce}{mac}/{year}"


@dataclass(frozen=True, slots=True)
class CanarySpec:
    """Domain vocabulary, text templates and signature format for synthetic canaries (16.9)."""

    topics: tuple[str, ...] = TOPICS
    measures: tuple[str, ...] = MEASURES
    templates: tuple[str, ...] = (TEMPLATE,)
    signature_format: str = DEFAULT_SIGNATURE_FORMAT
    signature_regex: re.Pattern[str] = SIGNATURE
    prefix: str | None = None


DEFAULT_CANARY_SPEC = CanarySpec()


def load_canary_spec(path: str | Path) -> CanarySpec:
    """Load and validate deployment-private canary templates JSON (Stage 16, chunk 16.9)."""
    loaded: object = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError("honeypot templates JSON must be an object")
    raw = cast("dict[str, object]", loaded)

    def _str_tuple(key: str, default: tuple[str, ...], min_len: int) -> tuple[str, ...]:
        val = raw.get(key)
        if val is None:
            return default
        if not isinstance(val, list):
            raise ValueError(f"honeypot templates '{key}' must be a list of >= {min_len} strings")
        items = cast("list[object]", val)
        if len(items) < min_len:
            raise ValueError(f"honeypot templates '{key}' must be a list of >= {min_len} strings")
        out = tuple(str(x).strip() for x in items if str(x).strip())
        if len(out) < min_len:
            raise ValueError(f"honeypot templates '{key}' has fewer than {min_len} non-empty items")
        return out

    topics = _str_tuple("topics", TOPICS, 3)
    measures = _str_tuple("measures", MEASURES, 1)
    templates = _str_tuple("templates", (TEMPLATE,), 1)
    for tpl in templates:
        if "{signature}" not in tpl:
            raise ValueError("every honeypot template must contain '{signature}'")

    sig_fmt = str(raw.get("signature_format") or DEFAULT_SIGNATURE_FORMAT)
    for placeholder in ("{prefix}", "{nonce}", "{mac}", "{year}"):
        if placeholder not in sig_fmt:
            raise ValueError(f"honeypot signature_format must contain {placeholder}")
    sig_re_raw = raw.get("signature_regex")
    sig_re = re.compile(str(sig_re_raw)) if sig_re_raw else SIGNATURE
    prefix_raw = raw.get("prefix")
    prefix = str(prefix_raw).strip().upper() if prefix_raw is not None else None
    spec = CanarySpec(topics, measures, templates, sig_fmt, sig_re, prefix)
    # Round-trip sanity check so misconfigured regexes or wrong capture-group order fail on load.
    check_key = b"roundtrip-check-key"
    sample = make_signature(check_key, prefix or "TST", 2026, spec=spec)
    match = spec.signature_regex.search(sample.upper())
    if (
        match is None
        or len(match.groups()) != 4
        or not find_signatures(sample, check_key, spec=spec)
    ):
        raise ValueError(
            "honeypot signature_regex must match generated signatures with 4 capture groups "
            "in order (prefix, nonce, mac, year)"
        )
    return spec


def canary_spec_from_settings(settings: ShieldSettings) -> CanarySpec:
    if settings.honeypot_templates_path:
        return load_canary_spec(settings.honeypot_templates_path)
    return DEFAULT_CANARY_SPEC


class HoneypotKeyMissing(RuntimeError):
    """``shield.honeypot_key`` is not configured (Docker secret ``shield__honeypot_key``)."""


def signing_key(settings: ShieldSettings) -> bytes:
    if settings.honeypot_key is None or not settings.honeypot_key.get_secret_value().strip():
        raise HoneypotKeyMissing("shield.honeypot_key is not set")
    return settings.honeypot_key.get_secret_value().strip().encode()


def signing_keys(settings: ShieldSettings) -> tuple[bytes, list[bytes]]:
    """Current signing key plus any rotated previous keys (Stage 16, chunk 16.9)."""
    current = signing_key(settings)
    previous = [
        k.get_secret_value().strip().encode()
        for k in settings.honeypot_previous_keys
        if k.get_secret_value().strip() and k.get_secret_value().strip().encode() != current
    ]
    return current, previous


def _mac(key: bytes, prefix: str, nonce: str, year: str) -> str:
    digest = hmac.new(key, f"{prefix}:{nonce}:{year}".encode(), hashlib.sha256).digest()
    return base64.b32encode(digest).decode()[:4]


def make_signature(
    key: bytes, prefix: str, year: int, *, spec: CanarySpec = DEFAULT_CANARY_SPEC
) -> str:
    nonce = "".join(secrets.choice(_B32) for _ in range(4))
    mac = _mac(key, prefix, nonce, str(year))
    return spec.signature_format.format(prefix=prefix, nonce=nonce, mac=mac, year=year)


def find_signatures_with_keys(
    text: str,
    key: bytes,
    *,
    previous_keys: Sequence[bytes] = (),
    spec: CanarySpec = DEFAULT_CANARY_SPEC,
) -> list[tuple[str, str]]:
    """Valid ``(signature, key_id)`` pairs in ``text``, checking current and previous keys."""
    all_keys = (key, *(k for k in previous_keys if k and k != key))
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in spec.signature_regex.finditer(text.upper()):
        prefix, nonce, mac, year = m.groups()
        token = m.group(0)
        if token in seen:
            continue
        for candidate_key in all_keys:
            if hmac.compare_digest(_mac(candidate_key, prefix, nonce, year), mac):
                seen.add(token)
                found.append((token, key_fingerprint("honeypot", candidate_key)))
                break
    return found


def find_signatures(
    text: str,
    key: bytes,
    *,
    previous_keys: Sequence[bytes] = (),
    spec: CanarySpec = DEFAULT_CANARY_SPEC,
) -> list[str]:
    """Valid canary tokens in ``text`` (case-insensitive, in order, without repeats)."""
    return [
        sig
        for sig, _ in find_signatures_with_keys(text, key, previous_keys=previous_keys, spec=spec)
    ]


def canary_text(signature: str, now: datetime, *, spec: CanarySpec = DEFAULT_CANARY_SPEC) -> str:
    rng = secrets.SystemRandom()
    a, b, c = rng.sample(spec.topics, 3)
    template = rng.choice(spec.templates)
    return template.format(
        signature=signature,
        a=a,
        b=b,
        c=c,
        month=rng.choice(MONTHS),
        year=now.year - rng.randint(0, 2),
        measure=rng.choice(spec.measures),
        register=f"{rng.choice('RKA')}{rng.choice('PZR')}-{rng.randint(10, 99)}",
        days=rng.choice((7, 14, 21, 30)),
    )


def betweenness(vector: np.ndarray, centroids: np.ndarray) -> float:
    """1.0 when equally similar to its two closest clusters, near 0 inside one cluster."""
    sims = np.sort(centroids @ normalize(vector[None, :])[0])[::-1]
    if len(sims) < 2 or sims[0] <= 0:
        return 0.0
    return float(max(sims[1], 0.0) / sims[0])


@dataclass(frozen=True, slots=True)
class Canary:
    block_id: UUID
    signature: str


@dataclass(frozen=True, slots=True)
class Injection:
    article_id: UUID
    canaries: list[Canary]
    index_synced: bool


class HoneypotInjector:
    def __init__(
        self,
        factory: SessionFactory,
        embedder: Embedder,
        sync: VectorSync,
        settings: ShieldSettings,
        redis: Redis | None = None,
    ) -> None:
        self._factory = factory
        self._embedder = embedder
        self._sync = sync
        self._settings = settings
        self._redis = redis

    async def _texts(self, count: int) -> list[tuple[str, str]]:
        """(signature, text) per canary, each the most "between clusters" of its candidates."""
        key = signing_key(self._settings)
        spec = canary_spec_from_settings(self._settings)
        now = datetime.now(UTC)
        prefix = spec.prefix or self._settings.honeypot_prefix
        slots = [make_signature(key, prefix, now.year, spec=spec) for _ in range(count)]
        candidates = [
            [canary_text(sig, now, spec=spec) for _ in range(CANDIDATES)] for sig in slots
        ]
        centroids = await load_clusters(self._redis) if self._redis is not None else None
        if centroids is None:
            return [(sig, texts[0]) for sig, texts in zip(slots, candidates, strict=True)]
        flat = [t for texts in candidates for t in texts]
        vectors = np.asarray(await self._embedder.embed(flat), dtype=np.float32)
        if vectors.shape[1] != centroids.shape[1]:
            return [(sig, texts[0]) for sig, texts in zip(slots, candidates, strict=True)]
        chosen: list[tuple[str, str]] = []
        for i, (sig, texts) in enumerate(zip(slots, candidates, strict=True)):
            own = vectors[i * CANDIDATES : (i + 1) * CANDIDATES]
            scores = [betweenness(v, centroids) for v in own]
            chosen.append((sig, texts[int(np.argmax(scores))]))
        return chosen

    async def inject(self, count: int, actor_id: UUID | None) -> Injection:
        if not 1 <= count <= MAX_PER_INJECTION:
            raise ValueError(f"count must be 1..{MAX_PER_INJECTION}")
        texts = await self._texts(count)
        async with self._factory() as session, session.begin():
            author = await _system_author(session)
            article = await _hidden_article(session)
            position = await session.scalar(
                select(func.coalesce(func.max(ArticleBlock.position) + 1, 0)).where(
                    ArticleBlock.article_id == article.id
                )
            )
            canaries: list[Canary] = []
            for offset, (signature, text) in enumerate(texts):
                block = ArticleBlock(
                    id=uuid7(),
                    article_id=article.id,
                    position=int(position or 0) + offset,
                    author_id=author,
                    consent_status=ConsentStatus.ACTIVE,
                    content=text,
                    content_hash=hashlib.sha256(text.encode()).hexdigest(),
                    is_honeypot=True,
                )
                session.add(block)
                canaries.append(Canary(block.id, signature))
            await session.flush()
            await AuditService(session).record(
                EventType.HONEYPOT_INJECTED,
                actor_id,
                AuditTarget("wiki_article", str(article.id)),
                {"count": count, "block_ids": [str(c.block_id) for c in canaries]},
            )
            outbox = await self._sync.record(session, [reindex_articles((article.id,))])
        synced = await self._sync.flush(outbox)
        log.info("shield.honeypots_injected", count=count, index_synced=synced)
        return Injection(article.id, canaries, synced)


async def _system_author(session: AsyncSession) -> UUID:
    await session.execute(
        insert(User)
        .values(
            id=uuid7(),
            oidc_issuer=SYSTEM_ISSUER,
            oidc_subject=SYSTEM_SUBJECT,
            display_name="System",
            roles=[],
        )
        .on_conflict_do_nothing(index_elements=["oidc_issuer", "oidc_subject"])
    )
    user_id = await session.scalar(
        select(User.id).where(
            User.oidc_issuer == SYSTEM_ISSUER, User.oidc_subject == SYSTEM_SUBJECT
        )
    )
    assert user_id is not None  # noqa: S101 - inserted above
    return user_id


async def _hidden_article(session: AsyncSession) -> WikiArticle:
    article = await session.scalar(
        select(WikiArticle).where(WikiArticle.is_hidden.is_(True)).with_for_update()
    )
    if article is None:
        article = WikiArticle(
            id=uuid7(),
            title=HIDDEN_TITLE,
            status=ArticleStatus.CANONICAL,
            is_hidden=True,
            last_verified_at=datetime.now(UTC),
        )
        session.add(article)
        await session.flush()
    return article


@dataclass(frozen=True, slots=True)
class StoredCanary:
    block_id: UUID
    signatures: list[str]
    consent_status: ConsentStatus
    created_at: datetime


async def list_canaries(factory: SessionFactory, settings: ShieldSettings) -> list[StoredCanary]:
    key, previous = signing_keys(settings)
    spec = canary_spec_from_settings(settings)
    async with factory() as session:
        blocks = await session.scalars(
            select(ArticleBlock)
            .where(ArticleBlock.is_honeypot.is_(True))
            .order_by(ArticleBlock.created_at, ArticleBlock.id)
        )
        return [
            StoredCanary(
                b.id,
                find_signatures(b.content or "", key, previous_keys=previous, spec=spec),
                b.consent_status,
                b.created_at,
            )
            for b in blocks
        ]


async def trace(
    factory: SessionFactory, settings: ShieldSettings, text: str
) -> tuple[list[str], list[UUID]]:
    """Forensics: the valid canary tokens in ``text`` and the honeypot blocks carrying them."""
    key, previous = signing_keys(settings)
    spec = canary_spec_from_settings(settings)
    signatures = find_signatures(text, key, previous_keys=previous, spec=spec)
    if not signatures:
        return [], []
    async with factory() as session:
        blocks = list(
            await session.scalars(
                select(ArticleBlock.id).where(
                    ArticleBlock.is_honeypot.is_(True),
                    ArticleBlock.content.regexp_match("|".join(re.escape(s) for s in signatures)),
                )
            )
        )
    return signatures, blocks


# --- Retrieval hook -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HoneypotHit:
    honeypot_ids: list[UUID]
    triggers: int  # within the last 30 days
    risk: float
    locked: bool


def query_hash(question: str, key: bytes | None = None) -> str:
    """Digest of a question for audit logs: HMAC-SHA256 when keyed (Stage 16, chunk 16.7)."""
    payload = question.strip().encode()
    if key:
        return hmac.new(key, payload, hashlib.sha256).hexdigest()
    return hashlib.sha256(payload).hexdigest()


class HoneypotMonitor:
    def __init__(
        self,
        redis: Redis,
        factory: SessionFactory,
        risk: RiskStore,
        locker: Locker,
        notifier: Notifier,
        settings: ShieldSettings,
        *,
        query_hash_key: bytes | None = None,
    ) -> None:
        self._redis = redis
        self._factory = factory
        self._risk = risk
        self._locker = locker
        self._notifier = notifier
        self._settings = settings
        self._query_hash_key = query_hash_key

    async def inspect(
        self, user_id: UUID, question: str, blocks: Sequence[LiveBlock]
    ) -> HoneypotHit | None:
        """None if no honeypot was retrieved. Otherwise the incident is recorded."""
        ids = [b.block_id for b in blocks if b.is_honeypot]
        if not ids:
            return None
        key = f"hp:{user_id}:hits"
        pipe = self._redis.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, HITS_TTL_SECONDS, nx=True)
        triggers, _ = await pipe.execute()
        risk = await self._risk.add(user_id, self._settings.honeypot_penalty)
        detail: dict[str, JsonValue] = {
            "honeypot_ids": [str(i) for i in ids],
            "query_sha256": query_hash(question, key=self._query_hash_key),
            "triggers": int(triggers),
            "risk": round(risk, 4),
        }
        async with self._factory() as session, session.begin():
            await AuditService(session).record(
                EventType.HONEYPOT_TRIGGERED,
                user_id,
                AuditTarget("article_block", str(ids[0])),
                detail,
            )
        await self._notifier.notify(Alert(EventType.HONEYPOT_TRIGGERED.value, user_id, detail))
        log.warning("shield.honeypot_triggered", user_id=str(user_id), triggers=int(triggers))
        locked = int(triggers) >= self._settings.honeypot_lock_after
        if locked:  # an account locked already stays locked: no second record
            await self._locker.lock(
                user_id,
                "honeypot",
                EventType.SHIELD_DECISION,
                {"level": "CRITICAL", "triggers": int(triggers)},
            )
        return HoneypotHit(ids, int(triggers), risk, locked)
