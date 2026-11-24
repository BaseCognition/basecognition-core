"""Guarded async HTTP client used by REST-based providers.

Controls (§13): explicit host allowlist per connection, HTTPS required (plain HTTP only for
loopback fixtures with explicit private-network permission), redirects never followed
automatically, DNS resolution checked against private/link-local/metadata ranges, response size
and timeout limits, credentials injected from secret handles only.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import Any
from urllib.parse import urlsplit

import httpx

from basecognition.evidence.provider import CollectionContext, ProviderError
from basecognition.models.common import EvidenceErrorCode
from basecognition.security.secrets import SecretError, redact

MAX_RESPONSE_BYTES = 5 * 1024 * 1024
_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata", "169.254.169.254"})


def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_private: bool) -> bool:
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return True
    if str(ip) in ("169.254.169.254", "fd00:ec2::254"):
        return True
    return bool((ip.is_private or ip.is_loopback) and not allow_private)


def check_destination(
    url: str, allowed_hosts: list[str], *, allow_private: bool, resolve: bool = True
) -> None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host:
        raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "URL has no host")
    if parts.username or parts.password:
        raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "credentials in URL are not allowed")
    if host in _METADATA_HOSTS:
        raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "metadata endpoints are blocked")
    if host not in {h.lower() for h in allowed_hosts}:
        raise ProviderError(EvidenceErrorCode.POLICY_DENIED, f"host {host!r} is not allowlisted")
    if parts.scheme != "https" and not (parts.scheme == "http" and allow_private):
        raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "only https destinations are allowed")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if _ip_is_blocked(literal, allow_private):
            raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "destination address blocked")
        return
    if not resolve:
        return
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80))
    except OSError as exc:
        raise ProviderError(
            EvidenceErrorCode.UNAVAILABLE, f"DNS resolution failed for {host}", retriable=True
        ) from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if _ip_is_blocked(ip, allow_private):
            raise ProviderError(
                EvidenceErrorCode.POLICY_DENIED, f"{host} resolves to a blocked address"
            )


class GuardedHttpClient:
    """Small wrapper around httpx with the controls above. One instance per collection."""

    def __init__(
        self,
        context: CollectionContext,
        *,
        auth_scheme: str = "Bearer",
        extra_headers: dict[str, str] | None = None,
        timeout: float = 10.0,
        auth_header: str | None = None,
    ) -> None:
        conn = context.connection
        if not conn.base_url:
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "connection has no base_url")
        self._context = context
        self._base_url = conn.base_url.rstrip("/")
        self._fixture = conn.transport is not None
        transport = context.transports(conn.transport) if conn.transport else None
        if conn.transport and transport is None:
            raise ProviderError(
                EvidenceErrorCode.INVALID_REQUEST, f"unknown fixture transport {conn.transport}"
            )
        headers = {"User-Agent": "basecognition-core/0.1", **(extra_headers or {})}
        try:
            token = context.secrets.resolve(conn.secret)
        except SecretError as exc:
            raise ProviderError(EvidenceErrorCode.UNAUTHORIZED, str(exc)) from exc
        if token and auth_header:
            headers[auth_header] = token
        elif token:
            headers["Authorization"] = f"{auth_scheme} {token}"
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers=headers,
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
        )

    @property
    def is_fixture(self) -> bool:
        return self._fixture

    async def __aenter__(self) -> GuardedHttpClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self._request("GET", path, params=params)

    async def post_graphql(self, path: str, query: str, variables: dict[str, Any]) -> Any:
        """POST a provider-defined, reviewed GraphQL *query* (never a mutation)."""
        stripped = query.lstrip()
        if not stripped.startswith("query") or re.search(r"\b(mutation|subscription)\b", stripped):
            raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "only GraphQL queries allowed")
        if stripped.count("query ") > 1:
            raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "one operation per request")
        body = await self._request("POST", path, json={"query": query, "variables": variables})
        if isinstance(body, dict) and body.get("errors"):
            raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "GraphQL errors returned")
        return body.get("data") if isinstance(body, dict) else None

    async def _request(
        self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None
    ) -> Any:
        if not path.startswith("/") or ".." in path or "://" in path:
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "invalid request path")
        url = self._base_url + path
        conn = self._context.connection
        check_destination(
            url,
            conn.allowed_hosts,
            allow_private=conn.allow_private_network,
            resolve=not self._fixture,
        )
        try:
            response = await self._client.request(method, path, params=params, json=json)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                EvidenceErrorCode.TIMEOUT, "request timed out", retriable=True
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, redact(f"transport error: {exc}"), retriable=True
            ) from exc
        status = response.status_code
        if 300 <= status < 400:
            raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "redirects are not followed")
        if status == 401:
            raise ProviderError(EvidenceErrorCode.UNAUTHORIZED, "source rejected credentials")
        if status == 403:
            raise ProviderError(EvidenceErrorCode.FORBIDDEN, "source denied access")
        if status == 404:
            raise ProviderError(EvidenceErrorCode.NOT_FOUND, "source returned 404")
        if status == 429:
            raise ProviderError(EvidenceErrorCode.RATE_LIMITED, "rate limited", retriable=True)
        if status >= 500:
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, f"source error {status}", retriable=True
            )
        if status >= 400:
            raise ProviderError(
                EvidenceErrorCode.INVALID_REQUEST, f"source rejected request {status}"
            )
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "response too large")
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "malformed JSON") from exc
