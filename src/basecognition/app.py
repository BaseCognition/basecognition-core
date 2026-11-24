"""Composition root: wire store, registry, providers, collector and service from config."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from basecognition.config import Config
from basecognition.contracts.loader import load_contract_file
from basecognition.contracts.registry import ContractRegistry
from basecognition.evidence.collector import EvidenceCollector
from basecognition.evidence.provider import ProviderRegistry
from basecognition.fixtures import FixtureTransports
from basecognition.models.common import ContractStatus, utcnow
from basecognition.providers.generic.browser import BrowserProvider
from basecognition.providers.generic.command import CIProvider
from basecognition.providers.generic.events import EventsProvider
from basecognition.providers.generic.mcp_client import MCPClientProvider
from basecognition.providers.generic.rest import RestProvider
from basecognition.providers.integrations.github import GitHubProvider
from basecognition.providers.integrations.gmail import GmailProvider
from basecognition.providers.integrations.postgres import PostgresProvider
from basecognition.providers.integrations.shopify import ShopifyProvider
from basecognition.providers.integrations.stripe import StripeProvider
from basecognition.providers.integrations.zendesk import ZendeskProvider
from basecognition.runtime.service import VerificationService, _new_id
from basecognition.security.secrets import SecretResolver
from basecognition.storage.sqlite import SQLiteStore


def bundled_registry_path() -> Path:
    packaged = Path(__file__).parent / "_registry"
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[2] / "registry"


def default_providers(store: SQLiteStore | None = None) -> ProviderRegistry:
    providers = ProviderRegistry()
    providers.register(RestProvider())
    providers.register(MCPClientProvider())
    providers.register(BrowserProvider())
    if store is not None:
        providers.register(EventsProvider(store))
    providers.register(StripeProvider())
    providers.register(PostgresProvider())
    providers.register(GitHubProvider())
    providers.register(CIProvider())
    providers.register(ZendeskProvider())
    providers.register(ShopifyProvider())
    providers.register(GmailProvider())
    return providers


def build_service(
    config: Config,
    *,
    store: SQLiteStore | None = None,
    providers: ProviderRegistry | None = None,
    transports: FixtureTransports | None = None,
    clock: Callable[[], datetime] = utcnow,
    id_factory: Callable[[str], str] = _new_id,
    secrets: SecretResolver | None = None,
    model_adapter: Any = None,
) -> VerificationService:
    store = store or SQLiteStore(config.store)
    registry = ContractRegistry(store)
    if config.load_bundled_contracts:
        registry.load_bundled(bundled_registry_path(), now=clock())
    for extra in config.contract_paths:
        for path in sorted(Path(extra).rglob("*.yaml")):
            contract = load_contract_file(path)
            if registry.find(contract.id, contract.version) is None:
                registry.add(
                    contract, status=ContractStatus.DRAFT, source=f"local:{path}", now=clock()
                )
    collector = EvidenceCollector(
        providers or default_providers(store),
        {c.connection_id: c for c in config.connections},
        secrets or SecretResolver(),
        transports or FixtureTransports(),
    )
    if model_adapter is None and config.ai.enabled:
        model_adapter = make_model_adapter(config, secrets or SecretResolver())
    return VerificationService(
        store,
        registry,
        collector,
        clock=clock,
        id_factory=id_factory,
        webhook_sources={w.source_id: w for w in config.webhook_sources},
        model_adapter=model_adapter,
    )


def make_model_adapter(config: Config, secrets: SecretResolver) -> Any:
    """Build the configured real model adapter. Only called when ai.enabled is true."""
    from basecognition.llm.adapter import OpenAIModelAdapter

    if config.ai.provider != "openai":
        raise ValueError(f"unsupported AI provider {config.ai.provider!r}")
    if not config.ai.model:
        raise ValueError("ai.model must be set when ai.enabled is true")
    return OpenAIModelAdapter(
        config.ai.model, config.ai.api_key or "env:OPENAI_API_KEY", secrets=secrets
    )
