"""Reads the Agents Platform's REST API with one credential, and returns only sanitized records.

The platform resolves the tenant from the credential server side. This module never sends a tenant id, a workspace selector or
anything taken from a browser request, and every fetch helper passes the upstream JSON through ``sanitize`` before returning, so
nothing raw is ever kept by the hub. Where the credential comes from is the host's business: the source is handed a callable.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

import httpx

from ... import sanitize

log = logging.getLogger("agents_office.sources.agents_platform.client")

QUESTIONS_LIMIT = 500


class APError(RuntimeError):
    """The platform is unreachable or answered with a non-auth error."""


class APAuthError(APError):
    """The platform refused the credential (401/403)."""


def credential_fingerprint(base: str, token: str) -> str:
    """Change detection for a (platform, token) pair: the same token against another platform is another credential."""
    return token_fingerprint(f"{(base or '').rstrip('/')}\n{token}")


def token_fingerprint(token: str) -> str:
    """A stable, non-reversible handle for a credential. Change detection only: never a storage key."""
    return hashlib.sha256(token.encode()).hexdigest()[:16]


async def fetch_tenant(base: str, token: str, http: httpx.AsyncClient) -> str:
    """The tenant id the Agents Platform itself answers for this credential (``GET /api/me``).

    The token's own ``tenant`` claim is never read: two tokens carrying the same claim can belong to different platform
    tenants, and only the platform knows which."""
    api = APClient(base, token, http)
    data = await api.get("/api/me")
    tenant = data.get("tenant_id") if isinstance(data, dict) else None
    if not isinstance(tenant, (str, int)) or not str(tenant):
        raise APError("the platform did not name a tenant")
    return "tenant:" + str(tenant)


class APClient:
    """Thin async client. One instance per poll cycle."""

    def __init__(self, base: str, token: str, client: httpx.AsyncClient):
        self.base = base.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}
        self._client = client

    async def get(self, path: str, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v is not None}
        try:
            resp = await self._client.get(
                self.base + path, headers=self._headers, params=clean, timeout=15.0
            )
        except httpx.HTTPError as exc:
            raise APError(f"could not reach the Agents Platform: {type(exc).__name__}") from exc
        if resp.status_code in (401, 403):
            raise APAuthError(f"platform refused the credential ({resp.status_code})")
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise APError(f"platform answered {resp.status_code} for {path}")
        try:
            return resp.json()
        except ValueError as exc:
            raise APError(f"platform answered non-JSON for {path}") from exc

    async def post(self, path: str, body: dict) -> Any:
        try:
            resp = await self._client.post(self.base + path, headers=self._headers, json=body, timeout=15.0)
        except httpx.HTTPError as exc:
            raise APError(f"could not reach the Agents Platform: {type(exc).__name__}") from exc
        if resp.status_code in (401, 403):
            raise APAuthError(f"platform refused the credential ({resp.status_code})")
        if resp.status_code >= 400:
            raise APError(f"platform answered {resp.status_code} for {path}")
        try:
            return resp.json()
        except ValueError as exc:
            raise APError(f"platform answered non-JSON for {path}") from exc

    # ---- sanitized fetchers --------------------------------------------

    @staticmethod
    def _rows(data: Any, key: str | None = None) -> list:
        if isinstance(data, dict) and key:
            data = data.get(key)
        return data if isinstance(data, list) else []

    def _clean(self, data: Any, fn, key: str | None = None) -> list[dict]:
        out = []
        for row in self._rows(data, key):
            if isinstance(row, dict):
                rec = fn(row)
                if rec is not None:
                    out.append(rec)
        return out

    async def agents(self) -> list[dict]:
        return self._clean(await self.get("/api/agents"), sanitize.agent)

    async def groups(self) -> list[dict]:
        return self._clean(await self.get("/api/agent-groups"), sanitize.group)

    async def workflows(self) -> list[dict]:
        return self._clean(await self.get("/api/workflows"), sanitize.workflow)

    async def runs(self, *, limit: int, status: str | None = None) -> list[dict]:
        data = await self.get(
            "/api/runs", limit=limit, status=status, category="work", summary="true"
        )
        return self._clean(data, sanitize.run)

    async def run_events(
        self, run_id: str, *, after_ts: str | None, after_id: str | None, limit: int = 200
    ) -> list[dict]:
        data = await self.get(
            f"/api/runs/{sanitize.ident(run_id)}/events",
            after_ts=after_ts or None,
            after_id=after_id or None,
            kinds="tool_call,tool_result",
            limit=limit,
        )
        return self._clean(data, sanitize.run_event)

    async def human_questions(self, limit: int = QUESTIONS_LIMIT) -> tuple[list[dict], bool]:
        """Pending questions, newest first, and whether the list is complete
        (shorter than ``limit``; the platform caps it)."""
        data = await self.get("/api/human-questions", status="pending", kind="all", limit=limit)
        return self._clean(data, sanitize.human_question), len(self._rows(data)) < limit

    async def wakeups(self) -> list[dict]:
        return self._clean(await self.get("/api/wakeups/scheduled"), sanitize.wakeup, "wakeups")

    async def dismiss_questions(self, ids: list[str]) -> list[str]:
        """Close pending ask rows by id (status ``cancelled``). Returns the ids the platform closed; ids only, no text."""
        data = await self.post("/api/human-questions/dismiss", {"ids": [sanitize.ident(i) for i in ids]})
        done = data.get("dismissed") if isinstance(data, dict) else None
        return [sanitize.ident(i) for i in done if sanitize.ident(i)] if isinstance(done, list) else []

    async def sweep_errored(self, workspace: str) -> int:
        """Ask the platform to hide errored sessions past saving. Sends the workspace only (no ids); returns how many were hidden."""
        data = await self.post("/api/runs/errored/sweep", {"workspace": workspace})
        n = data.get("dismissed") if isinstance(data, dict) else None
        return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else 0
