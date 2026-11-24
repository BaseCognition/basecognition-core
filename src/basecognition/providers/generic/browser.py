"""Browser (Playwright) evidence provider for portals without a usable read API.

Safety (§7.1): a fresh, isolated browser context per collection (separate verifier session);
navigation and sub-requests only to the connection's allowlisted host (route interception aborts
everything else, plus non-GET requests); reviewed routes and selectors from admin config;
extraction via locators (text/attributes) only: no clicks, no agent- or model-supplied script.
A missing selector is reported as schema drift (inconclusive), never as a business failure.
A UI can be stale or incomplete; evidence establishes only what the page displays.

    options:
      executable_path: /path/to/chrome   # optional; else BASECOGNITION_BROWSER_EXECUTABLE
      routes:
        employee_access:
          path: /employees/{employee_id}
          params: {employee_id: string}
          wait_for: "#employee"
          fields: {status: {selector: "#account-status", attr: text}}
          lists: {apps: {selector: "tr.app", fields: {app: {attr: data-app},
                                                      access: {selector: td.access}}}}
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

from pydantic import Field

from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import (
    Completeness,
    CorrelationStatus,
    EvidenceErrorCode,
    StrictModel,
)
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope
from basecognition.providers.generic.http import check_destination

VERSION = "0.1.0"
SOURCE = "browser"
_PARAM = re.compile(r"\{([a-z][a-z0-9_]*)\}")


class FieldSpec(StrictModel):
    selector: str | None = Field(default=None, max_length=300)
    attr: str = Field(default="text", pattern=r"^(text|[a-z][a-z0-9-]*)$")
    required: bool = True


class ListSpec(StrictModel):
    selector: str = Field(max_length=300)
    fields: dict[str, FieldSpec]
    max_items: int = Field(default=200, ge=1, le=5000)


class RouteSpec(StrictModel):
    path: str = Field(pattern=r"^/[A-Za-z0-9_./{}-]*$")
    params: dict[str, Literal["string"]] = Field(default_factory=dict)
    wait_for: str = Field(max_length=300)
    fields: dict[str, FieldSpec] = Field(default_factory=dict)
    lists: dict[str, ListSpec] = Field(default_factory=dict)
    timeout_ms: int = Field(default=5000, ge=100, le=60000)


class BrowserOptions(StrictModel):
    routes: dict[str, RouteSpec]
    executable_path: str | None = None
    fixture: bool = False


def find_chromium() -> str | None:
    """Explicit executable, else the pre-installed build, else None (Playwright's own)."""
    env = os.environ.get("BASECOGNITION_BROWSER_EXECUTABLE")
    if env:
        return env
    root = Path("/opt/pw-browsers")
    candidates = sorted(root.glob("chromium-*/chrome-linux*/chrome")) if root.is_dir() else []
    return str(candidates[-1]) if candidates else None


def chromium_available() -> bool:
    """True if a Chromium build is usable: explicit/pre-installed, or Playwright's own."""
    if find_chromium():
        return True
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            return Path(pw.chromium.executable_path).exists()
    except Exception:  # noqa: BLE001 - any failure means "not available"
        return False


class BrowserProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="browser",
            version=VERSION,
            source_type=SOURCE,
            description="Read-only extraction from reviewed portal routes (Playwright).",
            dynamic_operations=True,
            permissions=["A dedicated read-only verifier account for the portal"],
            limitations=[
                "A portal can show stale or partial data; evidence is what the page "
                "displays, not backend truth.",
                "Selector drift yields inconclusive.",
            ],
            operations=[OperationManifest(operation_id="<configured route>")],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        fixture = bool(context.connection.options.get("fixture"))
        try:
            try:
                options = BrowserOptions.model_validate(context.connection.options)
            except ValueError as exc:
                raise ProviderError(
                    EvidenceErrorCode.INVALID_REQUEST, f"invalid browser options: {exc}"
                ) from exc
            route = options.routes.get(request.operation_id)
            if route is None:
                raise ProviderError(
                    EvidenceErrorCode.POLICY_DENIED,
                    f"route {request.operation_id!r} is not configured",
                )
            base = (context.connection.base_url or "").rstrip("/")
            path = _PARAM.sub(
                lambda m: quote(self._param(route, request, m.group(1)), safe=""), route.path
            )
            url = base + path
            conn = context.connection
            check_destination(
                url,
                conn.allowed_hosts,
                allow_private=conn.allow_private_network,
                resolve=not fixture,
            )
            data = await self._extract(url, route, options, context)
            return envelope(
                request,
                context,
                source_type=SOURCE,
                provider_version=VERSION,
                data=data,
                source_identity=conn.account_identity,
                record_ids=[path],
                completeness=Completeness.COMPLETE,
                correlation=CorrelationInfo(
                    status=CorrelationStatus.RESOURCE_BOUND, method=f"portal route {path}"
                ),
                fixture=fixture,
            )
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )

    @staticmethod
    def _param(route: RouteSpec, request: EvidenceRequest, name: str) -> str:
        value = request.typed_parameters.get(name)
        if name not in route.params or not isinstance(value, str) or not value:
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"parameter {name} required")
        return value

    async def _extract(
        self, url: str, route: RouteSpec, options: BrowserOptions, context: CollectionContext
    ) -> dict[str, Any]:
        try:
            from playwright.async_api import Error as PwError
            from playwright.async_api import TimeoutError as PwTimeout
            from playwright.async_api import async_playwright
        except ImportError as exc:  # pragma: no cover
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, "install basecognition[browser]"
            ) from exc
        allowed = urlsplit(url).netloc
        exe = options.executable_path or find_chromium()
        async with async_playwright() as pw:
            try:
                browser = await pw.chromium.launch(executable_path=exe, headless=True)
            except PwError as exc:
                raise ProviderError(EvidenceErrorCode.UNAVAILABLE, "browser unavailable") from exc
            try:
                ctx = await browser.new_context(
                    java_script_enabled=True, accept_downloads=False, service_workers="block"
                )
                blocked: list[str] = []

                async def guard(r: Any) -> None:
                    req_url = r.request.url
                    if urlsplit(req_url).netloc != allowed or r.request.method != "GET":
                        blocked.append(req_url)
                        await r.abort()
                    else:
                        await r.continue_()

                await ctx.route("**/*", guard)
                page = await ctx.new_page()
                try:
                    response = await page.goto(
                        url, timeout=route.timeout_ms, wait_until="domcontentloaded"
                    )
                except PwTimeout as exc:
                    raise ProviderError(
                        EvidenceErrorCode.TIMEOUT, "portal timed out", retriable=True
                    ) from exc
                except PwError as exc:
                    raise ProviderError(
                        EvidenceErrorCode.UNAVAILABLE, "portal unreachable", retriable=True
                    ) from exc
                status = response.status if response else 0
                if page.url.split("#")[0] != url and urlsplit(page.url).netloc != allowed:
                    raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "redirected off-host")
                if status == 404:
                    raise ProviderError(
                        EvidenceErrorCode.NOT_FOUND, "page not found", retriable=True
                    )
                if status in (401, 403):
                    raise ProviderError(EvidenceErrorCode.FORBIDDEN, "portal denied access")
                if status >= 500 or status == 0:
                    raise ProviderError(
                        EvidenceErrorCode.UNAVAILABLE, f"portal error {status}", retriable=True
                    )
                try:
                    await page.wait_for_selector(route.wait_for, timeout=route.timeout_ms)
                except PwTimeout as exc:
                    raise ProviderError(
                        EvidenceErrorCode.SCHEMA_MISMATCH,
                        f"selector drift: {route.wait_for!r} not found",
                    ) from exc
                data: dict[str, Any] = {}
                for name, spec in route.fields.items():
                    data[name] = await self._read(page, spec, name)
                for name, lst in route.lists.items():
                    items = []
                    rows = page.locator(lst.selector)
                    count = await rows.count()
                    if count > lst.max_items:
                        raise ProviderError(EvidenceErrorCode.INCOMPLETE, "list too long")
                    for i in range(count):
                        row = rows.nth(i)
                        items.append(
                            {
                                f: await self._read(row, fs, f, scoped=True)
                                for f, fs in lst.fields.items()
                            }
                        )
                    data[name] = items
                data["_blocked_requests"] = len(blocked)
                return data
            finally:
                await browser.close()

    @staticmethod
    async def _read(scope: Any, spec: FieldSpec, name: str, *, scoped: bool = False) -> Any:
        target = scope.locator(spec.selector).first if spec.selector else scope
        if spec.selector and await scope.locator(spec.selector).count() == 0:
            if spec.required:
                raise ProviderError(
                    EvidenceErrorCode.SCHEMA_MISMATCH,
                    f"selector drift: field {name!r} ({spec.selector!r})",
                )
            return None
        if spec.attr == "text":
            text = await target.text_content()
            return " ".join((text or "").split())
        value = await target.get_attribute(spec.attr)
        return value
