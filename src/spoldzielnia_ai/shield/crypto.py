"""Deployment-parameterized cryptography for the anti-distillation shield (Stage 16, R6).

An MIT open-source repository cannot rely on hidden algorithms or static defaults. Every
production deployment supplies a 256-bit master ``shield.seed`` (Docker secret ``shield__seed``);
this module derives domain-separated subkeys via HKDF-SHA256 salted with the deployment's
identity (``security.deployment_id``) so two installations running the same code have independent
token hashes, k-means seeds, audit query HMACs, operating thresholds and checkpoint MACs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from spoldzielnia_ai.core.crypto import (
    derive_deployment_key,
    key_fingerprint,
    resolve_deployment_id,
)

if TYPE_CHECKING:
    from spoldzielnia_ai.core.settings import ShieldSettings

MIN_SECRET_LENGTH = 32

__all__ = [
    "MIN_SECRET_LENGTH",
    "ShieldKeys",
    "derive_subkey",
    "key_fingerprint",
    "resolve_deployment_id",
]


def derive_subkey(seed: bytes, deployment_id: str, purpose: str, length: int = 32) -> bytes:
    return derive_deployment_key(seed, deployment_id, purpose, length=length)


@dataclass(frozen=True, slots=True)
class ShieldKeys:
    """Domain-separated keys derived from ``shield.seed`` and ``deployment_id``."""

    deployment_id: str
    semantic_token_key: bytes
    cluster_seed: int
    query_hash_key: bytes
    threshold_key: bytes
    audit_checkpoint_key: bytes

    @classmethod
    def from_seed(cls, seed: bytes, deployment_id: str = "default") -> ShieldKeys:
        dep = resolve_deployment_id(deployment_id)
        cluster_bytes = derive_subkey(seed, dep, "clusters/v1", length=8)
        return cls(
            deployment_id=dep,
            semantic_token_key=derive_subkey(seed, dep, "semantic-tokens/v1"),
            cluster_seed=int.from_bytes(cluster_bytes, "big") & ((1 << 63) - 1),
            query_hash_key=derive_subkey(seed, dep, "query-hash/v1"),
            threshold_key=derive_subkey(seed, dep, "thresholds/v1"),
            audit_checkpoint_key=derive_subkey(seed, dep, "audit-checkpoint/v1"),
        )

    @classmethod
    def from_settings(
        cls, shield: ShieldSettings, deployment_id: str = "default"
    ) -> ShieldKeys | None:
        if shield.seed is None or not shield.seed.get_secret_value().strip():
            return None
        return cls.from_seed(shield.seed.get_secret_value().strip().encode(), deployment_id)
