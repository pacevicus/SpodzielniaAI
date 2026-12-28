"""Hash-chain verifier behind ``spoldzielnia audit-verify``.

Postgres renders each row's canonical text with built-in functions only. The same expression is
in migration 0003. Linking and SHA-256 are checked here in Python, independent of the trigger
code. The chain detects edited, inserted or deleted rows anywhere *before* the head. Cutting off
the newest rows is detectable only against a head recorded elsewhere, so the report includes the
head id and hash for anchoring.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import AsyncIterable

    from sqlalchemy.ext.asyncio import AsyncEngine

GENESIS_HASH = bytes(32)

# Must match the expression in the BEFORE INSERT trigger (migration 0003).
CANONICAL_ROW_SQL = """
jsonb_build_object(
  'id', id,
  'occurred_at', to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
  'actor_id', actor_id,
  'event_type', event_type,
  'target_type', target_type,
  'target_id', target_id,
  'payload', payload
)::text
"""

_CHAIN_ROWS = text(
    f"SELECT id, prev_hash, hash, {CANONICAL_ROW_SQL} AS canonical "  # noqa: S608 # nosec B608 - constant SQL
    "FROM security_audit_log ORDER BY id"
)


@dataclass(frozen=True, slots=True)
class ChainRow:
    id: int
    prev_hash: bytes
    hash: bytes
    canonical: str


@dataclass(frozen=True, slots=True)
class ChainBreak:
    id: int
    # prev_link: `prev_hash` is not the previous row's hash (row deleted, inserted or reordered).
    # content: `hash` does not match the row's content (row edited).
    reason: Literal["prev_link", "content"]


@dataclass(slots=True)
class ChainReport:
    rows: int = 0
    head_id: int | None = None
    head_hash: bytes = GENESIS_HASH
    breaks: list[ChainBreak] = field(default_factory=list[ChainBreak])
    anchor_matched: bool | None = None
    anchor_reason: str | None = None

    @property
    def ok(self) -> bool:
        return not self.breaks and self.anchor_matched is not False


def row_hash(prev_hash: bytes, canonical: str) -> bytes:
    return hashlib.sha256(prev_hash + canonical.encode()).digest()


def checkpoint_mac(key: bytes, head_id: int | None, head_hash: bytes) -> str:
    """Out-of-database HMAC-SHA256 over the chain head (Stage 16, chunk 16.10)."""
    head = 0 if head_id is None else head_id
    return hmac.new(key, f"{head}:{head_hash.hex()}".encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class ParsedAnchor:
    head_id: int
    head_hash: bytes
    mac: str | None = None


def parse_anchor(raw: str) -> ParsedAnchor:
    """Parse ``<head_id>:<head_hash>`` or ``<head_id>:<head_hash>:<mac>``."""
    parts = raw.strip().split(":")
    if len(parts) not in (2, 3):
        raise ValueError("anchor must be '<head_id>:<head_hash>' or '<head_id>:<head_hash>:<mac>'")
    try:
        head_id = int(parts[0])
        head_hash = bytes.fromhex(parts[1])
    except ValueError as exc:
        raise ValueError("invalid anchor id or hash") from exc
    if head_id < 0 or len(head_hash) != 32:
        raise ValueError("anchor head_id must be >= 0 and head_hash must be 32 bytes hex")
    mac = parts[2].lower() if len(parts) == 3 and parts[2] else None
    if mac is not None and (len(mac) != 64 or any(c not in "0123456789abcdef" for c in mac)):
        raise ValueError("anchor mac must be 32 bytes hex")
    return ParsedAnchor(head_id, head_hash, mac)


async def check_chain(
    rows: AsyncIterable[ChainRow],
    *,
    anchor: ParsedAnchor | None = None,
    checkpoint_key: bytes | None = None,
) -> ChainReport:
    """Walk ``rows`` in id order and report every break.

    When ``anchor`` is given, also verify its MAC (if present) and assert that the live log still
    contains row ``anchor.head_id`` with exact hash ``anchor.head_hash`` (catching both truncation
    and post-compromise chain rewrites).
    """
    report = ChainReport()
    anchor_seen = False
    async for row in rows:
        if row.prev_hash != report.head_hash:
            report.breaks.append(ChainBreak(row.id, "prev_link"))
        if row.hash != row_hash(row.prev_hash, row.canonical):
            report.breaks.append(ChainBreak(row.id, "content"))
        if anchor is not None and row.id == anchor.head_id:
            anchor_seen = True
            if row.hash != anchor.head_hash:
                report.anchor_matched = False
                report.anchor_reason = "anchor_hash_mismatch"
        report.rows += 1
        report.head_id = row.id
        report.head_hash = row.hash

    if anchor is not None:
        if anchor.mac is not None:
            if checkpoint_key is None:
                report.anchor_matched = False
                report.anchor_reason = "checkpoint_key_missing"
            else:
                expected = checkpoint_mac(checkpoint_key, anchor.head_id, anchor.head_hash)
                if not hmac.compare_digest(expected, anchor.mac):
                    report.anchor_matched = False
                    report.anchor_reason = "anchor_mac_invalid"
        if report.anchor_matched is None:
            if anchor.head_id == 0:
                if anchor.head_hash != GENESIS_HASH:
                    report.anchor_matched = False
                    report.anchor_reason = "anchor_hash_mismatch"
                else:
                    report.anchor_matched = True
            elif not anchor_seen:
                report.anchor_matched = False
                report.anchor_reason = "anchor_missing_or_truncated"
            else:
                report.anchor_matched = True
    return report


async def verify_chain(
    engine: AsyncEngine,
    *,
    anchor: ParsedAnchor | None = None,
    checkpoint_key: bytes | None = None,
) -> ChainReport:
    """Verify the whole log, streamed with a server-side cursor in one snapshot."""
    async with engine.connect() as conn:

        async def rows() -> AsyncIterable[ChainRow]:
            result = await conn.stream(_CHAIN_ROWS)
            async for row in result:
                yield ChainRow(row.id, row.prev_hash, row.hash, row.canonical)

        report = await check_chain(rows(), anchor=anchor, checkpoint_key=checkpoint_key)
        await conn.rollback()
        return report
