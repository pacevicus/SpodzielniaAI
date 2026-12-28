"""Locking an account for the shield (coverage, honeypots, risk).

The lock is a database flag: ``current_user`` reads it on every request, answers 423 and drops
the account's sessions. Locking, its audit entry and the reason commit together. Only an
admin unlocks (Stage 6 panel).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from sqlalchemy import func

from spoldzielnia_ai.audit.service import AuditService, AuditTarget
from spoldzielnia_ai.core.logging import get_logger
from spoldzielnia_ai.db.models import User
from spoldzielnia_ai.shield.alerts import Alert

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from uuid import UUID

    from pydantic import JsonValue

    from spoldzielnia_ai.audit.events import EventType
    from spoldzielnia_ai.db.session import SessionFactory
    from spoldzielnia_ai.shield.alerts import Notifier

log = get_logger(__name__)
_SYSTEM_ISSUER = "urn:spoldzielnia:system"


class Locker(Protocol):
    async def lock(
        self,
        user_id: UUID,
        reason: str,
        event: EventType,
        payload: dict[str, JsonValue] | None = None,
    ) -> bool: ...

    async def audit(
        self, user_id: UUID, event: EventType, payload: dict[str, JsonValue] | None = None
    ) -> None: ...


class AccountLocker:
    def __init__(
        self,
        factory: SessionFactory,
        notifier: Notifier,
        *,
        revoke_sessions: Callable[[UUID], Awaitable[int]] | None = None,
        idp_logout: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._factory = factory
        self._notifier = notifier
        self._revoke_sessions = revoke_sessions
        self._idp_logout = idp_logout

    async def lock(
        self,
        user_id: UUID,
        reason: str,
        event: EventType,
        payload: dict[str, JsonValue] | None = None,
    ) -> bool:
        """Lock ``user_id`` and record ``event``. False if it was locked already (no new audit
        entry or alert: one incident, one record). Revokes local sessions and logs the account
        out of Keycloak (best-effort) after committing the Postgres lock (Stage 16, chunk 16.4)."""
        detail: dict[str, JsonValue] = {"reason": reason, **(payload or {})}
        oidc_issuer = ""
        oidc_subject = ""
        async with self._factory() as session, session.begin():
            user = await session.get(User, user_id, with_for_update=True)
            if user is None or user.is_locked:
                return False
            oidc_issuer = user.oidc_issuer
            oidc_subject = user.oidc_subject
            user.is_locked = True
            user.locked_reason = reason
            user.locked_at = func.now()
            await AuditService(session).record(
                event, user_id, AuditTarget("app_user", str(user_id)), detail
            )
        if self._revoke_sessions is not None:
            try:
                await self._revoke_sessions(user_id)
            except Exception as exc:
                log.warning(
                    "shield.session_revoke_failed", user_id=str(user_id), error=type(exc).__name__
                )
        if self._idp_logout is not None and oidc_subject and oidc_issuer != _SYSTEM_ISSUER:
            try:
                await self._idp_logout(oidc_subject)
            except Exception as exc:
                log.warning(
                    "shield.idp_logout_failed", user_id=str(user_id), error=type(exc).__name__
                )
        await self._notifier.notify(Alert(event.value, user_id, detail))
        return True

    async def audit(
        self, user_id: UUID, event: EventType, payload: dict[str, JsonValue] | None = None
    ) -> None:
        """Record ``event`` about ``user_id`` without locking (e.g. a 24h throttle)."""
        async with self._factory() as session, session.begin():
            await AuditService(session).record(
                event, user_id, AuditTarget("app_user", str(user_id)), payload or {}
            )
