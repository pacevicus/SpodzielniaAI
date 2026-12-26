# Stage 16 — Anti-Distillation Shield Hardening & Kerckhoffs Deployment Parameterization (US-10)

> **Story ([US-10](../USER_STORIES_LOG.md#us-10)):** as a security officer (CISO) and platform
> operator running an MIT-licensed open-source deployment, I want to close the residual
> anti-distillation and session-containment gaps (`SUPERSEDED` and `EXPERT` coverage on Wiki,
> 90-day slow-sweep budget, pre-embedding guard check, Keycloak IdP logout on shield lock, FWER
> watermark attribution) **and** make the shield's cryptography and detection operating points
> deployment-parameterized (`shield_seed` + HKDF, keyed `BLAKE2b`, seeded `k-means`, bounded
> threshold jitter, private watermark lexicon & canary templates, `previous_keys` rotation,
> keyed `query_hash`, keyed audit checkpoints, and fail-closed `prod` secret enforcement), so
> that complete knowledge of the public MIT source code does not allow breaking or evading the
> shield.

## Refined requirement

Refinement decisions (accepted 2026-12-22 and extended 2026-12-26 for MIT open-source Kerckhoffs compliance):

| Topic | Decision |
|---|---|
| `SUPERSEDED` Wiki articles | Counted against the reader's coverage budget in `GET /wiki/articles/{article_id}` under the same rules as `CANONICAL` articles (when the viewer is not an author of the article). `SUPERSEDED` articles remain readable to members with their successor link, but can no longer be scraped unmetered. |
| `EXPERT` role on Wiki | Experts with MFA keep full unrestricted access to articles they are reviewing (`IN_REVIEW`, `REVISION_REQUIRED`) and to articles they authored, but reading public `CANONICAL`/`SUPERSEDED` articles is bounded by a **3× safety multiplier** (`expert_coverage_multiplier = 3.0`, applied to both ratio limits — capped at `0.95` — and the absolute lock floor). |
| Long-horizon scraping | Add a rolling **90-day coverage window** (`Window.D90`, `coverage_90d_max = 0.40`, daily HLL buckets with TTL 91 days) alongside 24h / 7d / 30d. Crossing the 90-day limit (at or above `min_blocks_before_lock`) locks the account (`403 security_lock`, `COVERAGE_LOCK`, admin alert). |
| Pre-embedding gate in `AntiDistillationGuard` | Check already-exceeded coverage limits and pre-existing `CRITICAL`/`HIGH` risk (from prior incidents and coverage pressure, including unresolved PoW challenges) **before** calling `rag.embed(question)`. A blocked or unchallenged bot cannot burn embedding compute for free. |
| Keycloak IdP session logout on shield lock | When `AccountLocker.lock(...)` commits `User.is_locked = True`, revoke local Redis session families and invoke `KeycloakAdmin.logout(user.oidc_subject)` (best-effort when Keycloak admin client is configured). |
| Watermark multiple-testing (FWER) | Add a Bonferroni / FWER threshold helper `fwer_z_threshold(candidates, alpha=0.001)` in `shield/watermark.py` and add a new CLI command `spoldzielnia watermark detect` (`shield/tools.py`, `cli.py`) reporting raw `z`, candidate count and FWER-adjusted threshold. |
| Master deployment seed (`shield_seed`) + HKDF | Add a mandatory-in-`prod` 256-bit deployment secret `/run/secrets/shield__seed` (`shield.seed`). Derive domain-separated 256-bit subkeys via **HKDF-SHA256** salted with `security.deployment_id` (defaults to site origin/host) so every open-source installation has independent cryptographic keys and operating points. |
| Keyed Redis token hashes, seeded k-means & keyed `query_hash` | Key `shield/semantic.py` `BLAKE2b` token hashes with an HKDF subkey (prevents offline dictionary reversal of `sem:{user}` in Redis); derive `shield/clusters.py` `k-means` RNG seed from HKDF instead of hardcoded `seed=0`; replace unkeyed `SHA-256` in `honeypot.query_hash` with `HMAC-SHA256` using an HKDF subkey. |
| Secret operating point (*Seeded Threshold Jitter*) | Derive bounded, deterministic per-deployment / per-account threshold shifts from `HMAC(threshold_key, ...)` strictly within `[1 - jitter, 1.0]` of operator caps (default `threshold_jitter_fraction = 0.15`, `0.0` in deterministic tests). An attacker reading MIT defaults cannot hug exact static boundaries (`39` words, `4.9%`, `14.9%`). |
| Private watermark lexicon & canary templates | Support deployment-private mounted JSON files (`shield.watermark_lexicon_path`, `shield.honeypot_templates_path`) outside git so public MIT `PAIRS`/`PAIRS_EN` canonicalizers and fixed `PSZ-...` regex strippers cannot neutralize Layer 4. |
| Key rotation (`previous_keys`) | Support `shield.watermark_previous_keys` and `shield.honeypot_previous_keys` (analogous to `StaticKeyProvider.previous_b64` in `core/crypto.py`). Active operations use the current key; forensic `detect()` and `find_signatures()` check `[current, *previous]` with key fingerprints (`key_id`). |
| Keyed audit checkpoints | Keep Postgres's existing SHA-256 chain (no schema migration), and add an out-of-database HMAC checkpoint signature over `(head_id, head_hash)` using a key derived from `shield_seed` (or dedicated `audit_signing_key`) verified by `spoldzielnia audit-verify`. |
| Fail-closed `prod` secret guard | In `environment == "prod"`, `Settings` refuses to start if `shield.seed`, `shield.watermark_key`, or `shield.honeypot_key` is missing or below minimum entropy length (≥ 32 chars/bytes), preventing silent Layer 4 disablement in production. |
| Out of scope | Replacing `StaticKeyProvider` with Vault Transit / HSM (deployment-level infra follow-up); per-worker MinIO IAM policy split (separate infra follow-up); updating `docs/WHITE_PAPER_DATA_SECURITY*.md` (deferred until explicit owner request). |

## Acceptance criteria

```gherkin
Background: a canonical corpus of 400 active blocks exists; member1 (MEMBER) and expert1 (EXPERT+MFA) exist

Scenario: reading SUPERSEDED articles spends coverage budget
  Given an article has status SUPERSEDED and 10 active blocks authored by someone else
  When member1 fetches GET /wiki/articles/{id}
  Then member1's 24h, 7d, 30d and 90d coverage counters include those 10 blocks
  And exceeding a window limit returns 429 (24h) or 403 security_lock (7d/30d/90d)

Scenario: an expert has a 3x safety cap on public Wiki articles
  Given expert1 (with MFA) reads canonical and superseded articles authored by others
  Then expert1 is not locked at the standard 15% 7-day member threshold
  And expert1 is locked when exceeding 45% (3x) of the corpus in 7 days (above 3x floor)
  And reading an article in IN_REVIEW or authored by expert1 does not spend coverage

Scenario: a 90-day slow sweep is cut off at 40%
  Given member1 reads 14% of distinct blocks in week 1, 10% in week 2 (24% in month 1)
  And member1 reads another 20% of distinct blocks in month 2 (44% cumulative within 90 days)
  Then the request that would cross 40% in the 90-day window is refused with 403 security_lock
  And SecurityAuditLog records COVERAGE_LOCK with window "90d"

Scenario: a bot already over coverage or ignoring PoW does not trigger embedding compute
  Given member1 is already at HIGH risk with 3 open PoW challenges and sends POST /rag/ask without X-Shield-PoW
  When AntiDistillationGuard handles the request
  Then the guard refuses with 401 (or 403 if pushed to CRITICAL)
  And rag.embed is NOT called for that refused request

Scenario: a shield lock revokes active Keycloak IdP sessions
  Given Keycloak admin integration is configured and member1 has an active IdP session
  When the shield locks member1 (coverage, honeypot or critical risk)
  Then member1.is_locked is committed in Postgres
  And local Redis session families are revoked and KeycloakAdmin.logout is called
  And if Keycloak is temporarily unreachable, the Postgres lock still succeeds and the failure is logged

Scenario: watermark attribution adjusts threshold for candidate population size
  Given an analyst runs watermark attribution against 1 000 candidate accounts with alpha = 0.001
  Then the adjusted z-score threshold is approximately 4.75 (strictly above 4.0)
  And a candidate with z = 4.2 is not attributed at FWER <= 0.1%

Scenario: production refuses to boot without shield cryptographic secrets
  Given environment is "prod" and shield.seed, shield.watermark_key or shield.honeypot_key is missing or shorter than 32 bytes
  When Settings() validates the configuration
  Then startup fails with a ValidationError naming the missing or weak secret

Scenario: two deployments with different shield_seed produce incompatible hashes, clusters and operating thresholds
  Given deployment A and deployment B run the exact same MIT code on the same corpus with different shield_seed values
  Then semantic token hashes in Redis differ for the same question and cannot be reversed without the deployment key
  And k-means cluster initializations differ between A and B while staying deterministic across restarts of A
  And query_hash HMACs in audit logs differ between A and B
  And effective coverage/verbatim thresholds for a user lie deterministically within [1 - jitter, 1.0] of base limits

Scenario: private watermark lexicon and key rotation survive MIT canonicalization and key rollover
  Given a deployment mounts a private watermark_lexicon.json and later rotates watermark_key while keeping the old key in watermark_previous_keys
  When an attacker canonicalizes every pair from the public MIT PAIRS table
  Then the private lexicon slots still attribute the leaked text to the source account
  And texts generated before rotation are still attributed via watermark_previous_keys with the historical key_id

Scenario: private canary templates avoid fixed MIT regex stripping and rotate keys cleanly
  Given a deployment mounts custom honeypot_templates.json with an organisation-specific signature pattern and rotates honeypot_key
  When a canary is injected and later scanned in leaked text
  Then the generated canary does not match the hardcoded default "PSZ-" prefix
  And find_signatures verifies canaries signed by both the current key and honeypot_previous_keys
```

## Design

### Phase A — Shield coverage, pre-embed gate, session containment & FWER

- **R1. Rolling 90-day window (`Window.D90`):**
  - Add `D90 = "90d"` to `Window` in `shield/coverage.py`; update `SEVERITY = (Window.D90, Window.D30, Window.D7, Window.H24)`.
  - Extend `DAY_TTL` from `timedelta(days=31)` to `timedelta(days=91)` so daily HLL buckets (`cov:{user}:d:{yyyymmdd}:{b|a}`) cover 24h (hourly), 7d, 30d and 90d without adding a second bucket family.
  - Add `coverage_90d_max: float = Field(default=0.40, gt=0, le=1)` to `ShieldSettings` and extend `_windows_widen` to `coverage_24h_max <= coverage_7d_max <= coverage_30d_max <= coverage_90d_max`.
  - `CoverageExceeded.account_locked` returns `True` for `(Window.D7, Window.D30, Window.D90)`.
  - Expose `"90d": shield.coverage_90d_max` in `GET /admin/coverage` (`api/admin.py::CoverageOut.limits`, matching `shield/dashboard.py` which iterates `SEVERITY`), and verify frontend admin security console rendering of the 90d window.
  - Applies automatically to the Visual Atlas (`covatlas:`) because it shares `CoverageTracker` and `ShieldSettings`.

- **R2. Role-aware safety multiplier for `EXPERT` on Wiki (`expert_coverage_multiplier`):**
  - Add `expert_coverage_multiplier: float = Field(default=3.0, ge=1.0, le=10.0)` to `ShieldSettings`.
  - Extend `CoverageTracker.status(...)` and `CoverageTracker.admit(...)` with optional `limit_multiplier: float = 1.0`. When `limit_multiplier > 1.0`, cap effective ratio limits at `min(base_limit * limit_multiplier, 0.95)` so even at 3× a compromised expert cannot silently dump 100% of the corpus; effective floor is `int(min_blocks_before_lock * limit_multiplier)`.
  - In `api/wiki.py::get_article`:
    - Meter `article.status in PUBLIC_STATUSES` (`CANONICAL` and `SUPERSEDED`) whenever `not is_author`.
    - For `is_reviewer(principal)` reading a public article they did not author, pass `limit_multiplier=shield.expert_coverage_multiplier` (and skip `watermark_wiki`).
    - Articles in `DRAFT`, `IN_REVIEW`, `REVISION_REQUIRED`, `DISPUTED` remain exempt for reviewers.
  - Denominator (`CorpusCounter`) continues counting retrievable `CANONICAL` active blocks so archived `SUPERSEDED` blocks never dilute member limits.

- **R3. Pre-embedding gate in `AntiDistillationGuard.ask`:**
  - Reorder `AntiDistillationGuard.ask`:
    1. Check `coverage = await self.coverage.check(user)`; if `coverage.level == CoverageLevel.LOCK`, call `await self.coverage.refuse(user, coverage)` immediately (zero embedding calls).
    2. Compute `intent = extraction_intent(question)`; if present, add `extraction_intent_penalty`.
    3. Compute pre-embedding risk (`incidents + coverage_term`, before the semantic term). If already `CRITICAL`, lock and raise `403` without calling `rag.embed`. If already `HIGH`, verify fresh MFA or `pow_solution` (tracking `pow_redeemed = True` so a valid single-use `nonce` is never redeemed twice); if unverified, issue/escalate step-up (`401`/`403`) without calling `rag.embed`.
    4. Only after passing the pre-embedding gate, call `query = await self.rag.embed(question)`, run `semantic = await self.semantic.observe(...)`, and evaluate full `RiskEngine.assess(user, coverage, semantic)` (skipping PoW re-redemption if `pow_redeemed` is already `True`).

- **R4. Keycloak IdP logout and local session revocation on shield lock (`shield/locks.py`):**
  - Extend `AccountLocker.__init__` with optional `revoke_sessions: Callable[[UUID], Awaitable[int]] | None = None` (wired in `shield/deps.py` to `SessionStore.revoke_user`) and `idp_logout: Callable[[str], Awaitable[None]] | None = None` (wired to `KeycloakAdmin.logout` on `request.app.state` when `keycloak_admin.client_secret` is configured).
  - After committing `user.is_locked = True` and the audit entry in PostgreSQL, call `revoke_sessions` and `idp_logout(user.oidc_subject)` (skipping synthetic system subjects) inside independent `try/except` guards: external outages never roll back the PostgreSQL lock, and failures log only the error class name.

- **R5. FWER-adjusted watermark attribution (`shield/watermark.py`, `shield/tools.py`, `cli.py`):**
  - Add `fwer_z_threshold(candidates: int, alpha: float = 0.001, *, floor: float = 4.0) -> float` via stdlib `statistics.NormalDist().inv_cdf(1.0 - alpha / max(candidates, 1))`, returning `max(floor, computed)`.
  - Add a `spoldzielnia watermark detect` CLI command (`shield/tools.py` + `cli.py`, mirroring `spoldzielnia honeypot`) that evaluates all accounts as candidates and prints raw `z`, candidate count `M` and the FWER-adjusted threshold.

### Phase B — Kerckhoffs deployment parameterization (MIT open-source hardening)

- **R6. Master deployment seed (`shield_seed`), HKDF subkeys & `prod` startup guard (`shield/crypto.py`, `core/settings.py`, `auth/crypto.py`):**
  - New module `shield/crypto.py` providing `ShieldKeys.from_seed(seed: bytes, deployment_id: str)` using **HKDF-SHA256** (`salt=f"spoldzielnia-ai|{deployment_id}".encode()`, domain-separated `info` labels) to derive:
    - `semantic_token_key` (32 bytes, `info=b"spoldzielnia/shield/semantic-tokens/v1"`);
    - `cluster_seed` (63-bit integer, `info=b"spoldzielnia/shield/clusters/v1"`);
    - `query_hash_key` (32 bytes, `info=b"spoldzielnia/shield/query-hash/v1"`);
    - `threshold_key` (32 bytes, `info=b"spoldzielnia/shield/thresholds/v1"`);
    - `audit_checkpoint_key` (32 bytes, `info=b"spoldzielnia/shield/audit-checkpoint/v1"`).
  - Add `security.deployment_id: str | None = None` on both `SecuritySettings` and `WorkerSecuritySettings` (defaults to normalized origin of `oidc.redirect_uri` or `allowed_origins[0]`, falling back to `"default"` in dev/test). Support passing `deployment_id` into `auth/crypto.py::derive_key` (preserving `"spoldzielnia-ai"` default when unset so dev/tests don't break, using deployment-bound salt when configured).
  - Add `shield.seed: SecretStr | None = None` (Docker secret `/run/secrets/shield__seed`, mounted in `compose.yaml` for `api`, `worker-core` and one-shot `audit-verify` alongside `shield__honeypot_key` and `shield__watermark_key`).
  - In `Settings._require_runtime_secrets`: when `self.environment == "prod"`, require `shield.seed`, `shield.watermark_key`, and `shield.honeypot_key` to be set and ≥ 32 non-whitespace characters/bytes (fail closed on startup — no silent Layer 4 disablement in production). In `dev`/`test`, `shield.seed` may remain unset (falling back to a deterministic test-only key or explicit test seed).

- **R7. Keyed `BLAKE2b`, seeded `k-means`, and HMAC `query_hash`:**
  - `shield/semantic.py`: `token_hashes(question, key=...)` uses keyed `hashlib.blake2b(t.encode(), key=key, digest_size=4)` when `semantic_token_key` is provided (always set in `prod` via `shield.seed`).
  - `shield/clusters.py` and `workers/runtime.py`: pass `cluster_seed` derived from `ShieldKeys` (using `WorkerSettings.shield.seed` + `WorkerSettings.security.deployment_id`) into `refresh_clusters(..., seed=cluster_seed)` → `kmeans(vectors, k, seed=cluster_seed)`. Unchanged corpora still yield identical clusters across nightly runs of the same deployment, while remaining unpredictable to outsiders.
  - `shield/honeypot.py`: `query_hash(question, key=...)` computes `hmac.new(key, question.strip().encode(), hashlib.sha256).hexdigest()` when `query_hash_key` is provided (always set in `prod`).

- **R8. Secret Operating Point (*Seeded Threshold Jitter*, `shield/thresholds.py`):**
  - Add `shield.threshold_jitter_fraction: float = Field(default=0.15, ge=0.0, le=0.30)` (set to `0.0` in deterministic unit tests or when an operator explicitly opts out; active by default when `shield.seed` is configured).
  - Helper `jitter_down(key: bytes, scope: str, base: float, fraction: float) -> float` maps `HMAC-SHA256(key, scope)` uniformly into `[base * (1 - fraction), base]`. **Crucial invariant:** jitter only narrows (tightens) ceilings within the safe band, never relaxes operator limits!
  - Apply to:
    - per-account coverage limits (`24h/7d/30d/90d`, preserving monotonicity `24h <= 7d <= 30d <= 90d`);
    - per-deployment verbatim limits (`verbatim_overlap_max`, `verbatim_rouge_l_max`, `verbatim_span_max_words`);
    - per-account `semantic_min_queries` (within `[max(3, base - 1), base + 2]`);
    - per-deployment `risk_elevated` and `risk_high` (within narrow `±0.03` preserving `elevated < high < critical`).

- **R9. Private watermark lexicon, private canary templates & multi-key rotation (`previous_keys`):**
  - **Watermark lexicon (`shield/watermark.py`):**
    - Add `shield.watermark_lexicon_path: str | None = None` and `shield.watermark_lexicon_mode: Literal["merge", "replace"] = "merge"`.
    - JSON schema: `{"pl": [["form0", "form1"], ...], "en": [["form0", "form1"], ...]}` validated on startup (rejects duplicate forms, substring collisions, empty strings, or digits — reusing the existing safety invariants tested on `PAIRS`).
    - When `shield.seed` is set and a lexicon has enough pairs, support optional keyed slot-set activation (`watermark_active_ratio` or full private lexicon) so even overlapping public entries cannot be targeted reliably.
  - **Canary templates & format (`shield/honeypot.py`):**
    - Add `shield.honeypot_templates_path: str | None = None` (JSON containing domain `topics`, `measures`, `templates`, and optional `signature_format` / `signature_regex` with `{prefix}`, `{nonce}`, `{mac}`, `{year}` placeholders — defaulting to the built-in templates when unset).
    - Validate that every custom template includes `{signature}` and that `signature_regex` round-trips generated signatures before accepting startup config.
  - **Key rotation (`previous_keys`):**
    - Add `shield.watermark_previous_keys: list[SecretStr]` and `shield.honeypot_previous_keys: list[SecretStr]` (loaded from secret files or newline-separated Docker secrets, mirroring `StaticKeyProvider.previous_b64`).
    - Fingerprint each key as `key_id = hashlib.sha256(b"<purpose>-key-id|" + key).hexdigest()[:12]`.
    - `Watermarker.apply` and `HoneypotInjector.inject` always use the current key. `Watermarker.detect` and `honeypot.find_signatures` / `trace` scan `[current, *previous]` and attach `key_id` to each match so rotated keys retain full historical forensics.

- **R10. Keyed audit checkpoints (`audit/verify.py`, `core/settings.py`, `cli.py`, `api/admin.py`):**
  - PostgreSQL's `security_audit_log` schema and `BEFORE INSERT` SHA-256 chain stay unchanged (zero database migration).
  - Extend `AuditVerifySettings` with optional `shield_seed: SecretStr | None` (or `shield.seed` + `deployment_id` / optional dedicated `audit_signing_key`) so the one-shot `spoldzielnia audit-verify` job can derive the exact same `audit_checkpoint_key` as `api`.
  - Add `checkpoint_mac(key: bytes, head_id: int, head_hash: bytes) -> str` (`HMAC-SHA256`) using `audit_checkpoint_key`.
  - `spoldzielnia audit-verify` and `GET /admin/audit-log/verify` (`ChainOut`) return `checkpoint_mac: str | None` alongside `(head_id, head_hash)` when keyed, and `spoldzielnia audit-verify --anchor <head_id>:<head_hash>[:<mac>]` verifies that the live log still extends the anchored checkpoint (detecting truncation or post-compromise chain rewrite).

- **R11. No database schema migration and no new dependencies:**
  - Zero Alembic migrations; zero new packages (`cryptography` HKDF and Python 3.12 `statistics.NormalDist` / `hashlib.blake2b` / `hmac` are already present).
  - Non-breaking OpenAPI addition: `ChainOut` gains optional `checkpoint_mac: str | None = None` (regenerate `openapi.json` and `api-schema.d.ts` via `npm run gen:api` in chunk `16.11`).

## Chunks

*Phase A — Shield coverage, pre-embed gate, session containment & FWER*
- [x] 16.1 Wiki coverage hardening (`api/wiki.py`, `shield/coverage.py`, `core/settings.py`): include `SUPERSEDED` articles in coverage budget; add `expert_coverage_multiplier` (default `3.0`, ratio cap `0.95`) for `EXPERT` reads of public Wiki articles; unit and integration tests for `SUPERSEDED`, `EXPERT` 3× cap, and exemption of `IN_REVIEW` / own articles.
- [x] 16.2 Rolling 90-day coverage window (`shield/coverage.py`, `core/settings.py`, `api/admin.py`): add `Window.D90`, `coverage_90d_max = 0.40`, `DAY_TTL = 91d`, `_windows_widen` validation, expose `"90d"` in `GET /admin/coverage` (`CoverageOut.limits`); unit tests with `freezegun` simulating a 4-month slow sweep cut off in month 2 and verifying Atlas (`covatlas:`) inherits the 90-day cap.
- [x] 16.3 Pre-embedding gate in `AntiDistillationGuard` (`shield/guard.py`): check coverage lock, incident+coverage `CRITICAL`, and unredeemed `HIGH` step-up before calling `rag.embed(question)` without double-redeeming a valid `X-Shield-PoW`; unit tests asserting `embed` call count is `0` on refused requests and `1` when a valid PoW passes.
- [x] 16.4 Shield lock session containment (`shield/locks.py`, `shield/deps.py`): revoke local Redis session families and call `KeycloakAdmin.logout` (best-effort) upon `AccountLocker.lock`; unit and integration tests verifying IdP logout on lock and graceful handling when Keycloak is unavailable.
- [x] 16.5 FWER-adjusted watermark attribution (`shield/watermark.py`, `shield/tools.py`, `cli.py`): add `fwer_z_threshold(candidates, alpha)` using `statistics.NormalDist`, add `spoldzielnia watermark detect` CLI command displaying raw `z` and FWER-adjusted threshold, add unit tests for 100 / 1 000 / 10 000 candidates.

*Phase B — Kerckhoffs deployment parameterization (MIT open-source hardening)*
- [x] 16.6 Deployment seed (`shield.seed`), HKDF subkey derivation (`shield/crypto.py`), deployment-scoped HKDF salt (`security.deployment_id` on `SecuritySettings` and `WorkerSecuritySettings`, `auth/crypto.py`), `compose.yaml` secret wiring (`shield__seed` for `api` and `worker-core`), and fail-closed `prod` secret guard in `core/settings.py` (refuse boot in `prod` without valid ≥32-byte `shield.seed`, `watermark_key`, `honeypot_key`); unit tests for HKDF domain separation, cross-deployment isolation and `prod` boot failures.
- [x] 16.7 Keyed `BLAKE2b` token hashes (`shield/semantic.py`), HKDF-seeded spherical `k-means` (`shield/clusters.py`, `workers/runtime.py`), and HMAC-keyed `query_hash` (`shield/honeypot.py`, `shield/wiring.py`); unit tests verifying different `shield.seed` values produce distinct token hashes, cluster initializations and query hashes while remaining deterministic within one deployment.
- [x] 16.8 Secret Operating Point — bounded *Seeded Threshold Jitter* (`shield/thresholds.py`, wired into `coverage.py`, `output_verifier.py`, `semantic.py`, `risk.py`) with `threshold_jitter_fraction = 0.15` (`0.0` disable switch for deterministic tests); property/unit tests guaranteeing monotonicity (`24h <= 7d <= 30d <= 90d`, `elevated < high < critical`) and that jitter never loosens limits above operator ceilings.
- [x] 16.9 Private watermark lexicon (`watermark_lexicon_path`, `merge`/`replace`), private canary templates & signature format (`honeypot_templates_path`), and multi-key rotation (`watermark_previous_keys`, `honeypot_previous_keys` with `key_id` tagging); unit tests proving resistance to public-`PAIRS` canonicalization, custom canary format round-trip, and attribution/verification across rotated keys.
- [x] 16.10 Keyed audit checkpoints (`audit/verify.py`, `core/settings.py::AuditVerifySettings`, `cli.py`, `api/admin.py::ChainOut`): HMAC checkpoint signing over `(head_id, head_hash)` using `audit_checkpoint_key` (out of Postgres) plus `--anchor` verification mode; unit tests for valid anchoring, truncation detection and rewrite detection.
- [x] 16.11 Security review update (`docs/SECURITY_REVIEW.md`), OpenAPI & frontend schema regeneration (`npm run gen:api` for `ChainOut.checkpoint_mac` and 90d admin view check), stage completion sections in this file, `US-10` DONE in `docs/USER_STORIES_LOG.md`, full verification (`ruff`, `pyright`, `pytest`). *(Updating `docs/WHITE_PAPER_DATA_SECURITY*.md` stays deferred until explicit owner instruction.)*

## Risks and notes

- **Small-corpus interaction with `EXPERT` 3× floor:** on a corpus smaller than `150` blocks, the 3× floor (`150` blocks) means an expert will not lock on Wiki reads in a small dev/initial corpus. That is acceptable and prevents blocking reviewers during initial seeding.
- **Pre-embedding gate vs. semantic history:** requests rejected *before* embedding are not appended to `sem:{user}` history; that prevents rejected/unauthenticated-PoW floods from diluting the user's semantic trajectory.
- **Rotating `shield.seed` or `deployment_id`:** rotating `shield.seed` changes `semantic_token_key` (Redis `sem:{user}` entries expire within 7 days, so template matching temporarily cools down), `cluster_seed` (refreshed on next nightly k-means), `query_hash_key` (new audit hashes do not correlate with old ones), and `audit_checkpoint_key` (record the final old-key checkpoint before rotating). Rotating `security.deployment_id` invalidates active Redis sessions and CSRF tokens (users log in again). Document this clearly in deployment ops notes.
- **Keycloak logout is best-effort:** if Keycloak is unreachable when a shield lock commits, the user is still immediately blocked in PostgreSQL (`423`) and local Redis sessions are dropped; an admin alert fires so the operator can verify IdP sessions.
- **Test determinism vs. production jitter:** existing unit/integration tests that assert exact boundary counts should set `shield.threshold_jitter_fraction = 0.0` in test fixtures, while dedicated chunk `16.8` tests verify the live jittered behaviour.
- **MinIO least-privilege credentials & external KMS (Vault Transit):** intentionally kept outside Stage 16 as a dedicated infrastructure hardening stage.

## Implementation

| Chunk | Where |
|---|---|
| 16.1 Wiki coverage hardening | `api/wiki.py::get_article` meters all `PUBLIC_STATUSES` (`CANONICAL` and `SUPERSEDED`) when `not is_author` and applies `shield.expert_coverage_multiplier` (default `3.0`, ratio cap `0.95`) for `EXPERT+MFA` readers (skipping `watermark_wiki`). `shield/coverage.py` (`limit_multiplier` on `status`/`admit`/`check`). |
| 16.2 Rolling 90-day window | `shield/coverage.py` (`Window.D90`, `DAY_TTL = 91d`, `SEVERITY`, `CoverageExceeded.account_locked`), `core/settings.py` (`coverage_90d_max = 0.40`, `_windows_widen`), `api/admin.py` (`CoverageOut.limits["90d"]`). Inherited automatically by Atlas (`atlas/coverage.py`). |
| 16.3 Pre-embedding gate | `shield/risk.py::RiskEngine.assess_pre`, `shield/guard.py::AntiDistillationGuard.ask` (checks coverage lock, pre-embedding `CRITICAL`, and unchallenged `HIGH` step-up before `rag.embed()`, tracking `step_up_passed` so PoW is redeemed once). |
| 16.4 Lock session containment | `shield/locks.py::AccountLocker` (`revoke_sessions` + `idp_logout` post-commit inside independent error guards), wired in `shield/deps.py::get_locker` to `SessionStore.delete_user_families` and `KeycloakAdmin.logout`. |
| 16.5 FWER watermark attribution | `shield/watermark.py::fwer_z_threshold` (stdlib `statistics.NormalDist`) and `attributed(..., fwer_alpha=..., candidate_count=...)`; CLI `spoldzielnia watermark detect` in `shield/tools.py` + `cli.py`. |
| 16.6 Deployment seed & `prod` guard | `core/crypto.py` (`derive_deployment_key`, `resolve_deployment_id`, `key_fingerprint`), `shield/crypto.py` (`ShieldKeys`), `auth/crypto.py` (`derive_key(..., deployment_id=...)`), `main.py`, `core/settings.py` (`shield.seed`, `security.deployment_id`, `prod` ≥32-char secret check), `compose.yaml`, `infra/scripts/init-secrets.sh`. |
| 16.7 Keyed hashes & seeded clusters | `shield/semantic.py` (keyed `BLAKE2b` `token_hashes`), `shield/clusters.py` + `workers/runtime.py` (`refresh_clusters(..., seed=keys.cluster_seed)`), `shield/honeypot.py` (HMAC `query_hash`), wired in `shield/wiring.py`. |
| 16.8 Secret Operating Point | `shield/thresholds.py` (`jitter_down`, `effective_coverage_ratios`, `effective_verbatim_limits`, `effective_semantic_min_queries`, `effective_risk_levels`), wired into `coverage.py`, `output_verifier.py`, `output.py`, `semantic.py`, `risk.py`, `shield/deps.py`, `shield/wiring.py`, `atlas/coverage.py`. |
| 16.9 Private lexicons, canaries & rotation | `shield/watermark.py` (`load_lexicon`, `previous_keys`, `Attribution.key_id`), `shield/honeypot.py` (`CanarySpec`, `load_canary_spec` with MAC round-trip validation, `signing_keys`, `find_signatures_with_keys`), `core/settings.py`. |
| 16.10 Keyed audit checkpoints | `audit/verify.py` (`checkpoint_mac`, `parse_anchor`, anchor verification in `check_chain`/`verify_chain`), `core/settings.py` (`AuditVerifySettings.checkpoint_key`, `Settings.audit_checkpoint_key`), `cli.py` (`audit-verify --anchor`), `api/admin.py` (`ChainOut.checkpoint_mac`). |
| 16.11 OpenAPI & docs | Regenerated `frontend/openapi.json` and `frontend/src/lib/api-schema.d.ts`; updated `docs/SECURITY_REVIEW.md`, `PLAN.md`, `docs/USER_STORIES_LOG.md`. |

## Changes against the plan

- **HKDF helper placed in `core/crypto.py` (re-exported by `shield/crypto.py`).** Importing
  `shield.crypto` from `core/settings.py` broke the `import-linter` contract forbidding
  `llm.playground`/`llm.probes` from transitively importing `spoldzielnia_ai.shield`. Keeping
  pure `derive_deployment_key`, `resolve_deployment_id` and `key_fingerprint` in `core/crypto.py`
  keeps both `import-linter` contracts intact (`2 kept, 0 broken`).
- **IEEE-754 rounding in `effective_coverage_ratios`.** `0.15 * 3.0` evaluates to
  `0.44999999999999996` in float64, tripping at exactly 45%; rounding `base * limit_multiplier`
  to 10 decimal places preserves exact inclusive boundaries.
- **Canary regex load-time check strengthened.** `load_canary_spec` verifies not only 4 regex
  capture groups, but a full `find_signatures` HMAC round-trip, rejecting wrong capture-group
  ordering immediately on startup.
- **Local Redis sessions remain dropped by `current_user` with `423 Locked`.** Eagerly deleting
  the active session inside `get_locker` caused the very next `GET /me` to answer `401` instead
  of `423 Locked`, breaking the locked-account UX contract tested by `test_distillation_attack.py`
  and E2E `6-lockout.spec.ts`. `get_locker` therefore triggers `KeycloakAdmin.logout` immediately
  (revoking IdP sessions/refresh tokens at once) while letting `current_user` drop the local
  session on the next call with `423 Locked`; `AccountLocker` still exposes the optional
  `revoke_sessions` callback for callers that want immediate Redis deletion.

## Tests

- `ruff format --check` / `ruff check src/ tests/`: **clean (0 errors)**.
- `pyright` (strict): **0 errors, 0 warnings, 0 informations**.
- `lint-imports`: **2 kept, 0 broken**.
- Full unit suite (`pytest tests/unit/`): **1080 passed, 0 failed** (including 20 new tests in
  `tests/unit/test_shield_hardening.py` covering `16.1`–`16.10`, `test_deploy_config.py`, and
  `test_committed_openapi_schema_is_current`).
- Frontend (`npm run lint && npm run typecheck && npx vitest run src/components/admin/admin.test.tsx`):
  **clean, 8/8 passed**.
- Integration suite (`tests/integration/test_shield_hardening.py`, `test_distillation_attack.py`,
  `test_shield_api.py`, `test_honeypot.py`, `test_verbatim.py`): **15 passed, 0 failed** against
  real PostgreSQL, Redis and Qdrant containers.
