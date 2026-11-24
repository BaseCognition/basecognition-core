"""Local configuration (``basecognition.yaml``). Holds secret handles, never secret values."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import Field

from basecognition.contracts.loader import ContractLoadError, parse_document
from basecognition.evidence.provider import ConnectionConfig
from basecognition.models.common import StrictModel
from basecognition.security.webhooks import WebhookSource

DEFAULT_CONFIG_NAME = "basecognition.yaml"


class AIConfig(StrictModel):
    enabled: bool = False
    provider: str = "openai"
    model: str | None = None
    api_key: str | None = Field(default=None, pattern=r"^env:[A-Z][A-Z0-9_]*$")
    send_raw_content: bool = False


class Config(StrictModel):
    store: str = ".basecognition/basecognition.db"
    #: Extra directories of locally authored contracts (loaded as drafts unless approved).
    contract_paths: list[str] = Field(default_factory=list)
    load_bundled_contracts: bool = True
    connections: list[ConnectionConfig] = Field(default_factory=list)
    webhook_sources: list[WebhookSource] = Field(default_factory=list)
    ai: AIConfig = AIConfig()
    store_original_request: bool = False


def load_config(path: str | Path | None = None) -> Config:
    if path is None:
        candidate = Path(DEFAULT_CONFIG_NAME)
        if not candidate.exists():
            return Config()
        path = candidate
    p = Path(path)
    try:
        data: dict[str, Any] = parse_document(p.read_text(encoding="utf-8"))
    except ContractLoadError as exc:
        raise ValueError(f"invalid config {p}: {exc}") from exc
    cfg = Config.model_validate(data)
    if cfg.store != ":memory:" and not Path(cfg.store).is_absolute():
        cfg = cfg.model_copy(update={"store": str((p.parent / cfg.store).resolve())})
    return cfg


def default_config_text() -> str:
    example = {
        "store": ".basecognition/basecognition.db",
        "load_bundled_contracts": True,
        "connections": [
            {
                "connection_id": "payments_read",
                "provider_id": "stripe",
                "base_url": "https://api.stripe.com",
                "secret": "env:STRIPE_RESTRICTED_KEY",
                "account_identity": "acct_REPLACE_ME",
                "allowed_operations": ["find_refund_by_request", "list_refunds_for_request"],
                "allowed_hosts": ["api.stripe.com"],
            }
        ],
        "ai": {"enabled": False},
    }
    header = (
        "# BaseCognition local configuration. Secrets are referenced as env:NAME handles only.\n"
        "# Connections should use read-only/restricted credentials.\n"
    )
    return header + yaml.safe_dump(example, sort_keys=False)
