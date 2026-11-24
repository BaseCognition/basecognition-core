"""Safe contract loading: YAML safe loader, duplicate-key rejection, strict schema validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import TypeAdapter, ValidationError

from basecognition.canonical import digest
from basecognition.models.contract import AnyContract, CompositeContract, ContractTemplate

SUPPORTED_SCHEMA_VERSIONS = frozenset({1})
MAX_CONTRACT_BYTES = 256 * 1024

_ADAPTER: TypeAdapter[ContractTemplate | CompositeContract] = TypeAdapter(AnyContract)


class ContractLoadError(ValueError):
    """A contract document could not be parsed or failed schema validation."""


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of silently overwriting."""


def _construct_mapping(loader: _UniqueKeySafeLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in mapping:
            raise ContractLoadError(f"duplicate key {key!r} at line {key_node.start_mark.line + 1}")
        mapping[key] = loader.construct_object(value_node, deep=True)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping,
)
# Keep timestamps as plain strings: typing is decided by the schema, not by YAML implicit tags.
_UniqueKeySafeLoader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ContractLoadError(f"duplicate key {key!r}")
        out[key] = value
    return out


def parse_document(text: str, *, fmt: str = "yaml") -> dict[str, Any]:
    if len(text.encode("utf-8")) > MAX_CONTRACT_BYTES:
        raise ContractLoadError("contract document exceeds size limit")
    try:
        if fmt == "json":
            data = json.loads(
                text,
                object_pairs_hook=_reject_duplicate_json_keys,
                parse_constant=_reject_constant,
            )
        else:
            data = yaml.load(text, Loader=_UniqueKeySafeLoader)  # noqa: S506 - safe subclass
    except ContractLoadError:
        raise
    except (yaml.YAMLError, json.JSONDecodeError) as exc:
        raise ContractLoadError(f"unparseable contract document: {exc}") from exc
    if not isinstance(data, dict):
        raise ContractLoadError("contract document must be a mapping")
    return data


def _reject_constant(name: str) -> Any:
    raise ContractLoadError(f"non-finite number {name} is not allowed")


def contract_from_dict(data: dict[str, Any]) -> ContractTemplate | CompositeContract:
    version = data.get("schema_version")
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ContractLoadError(f"unsupported contract schema_version {version!r}")
    data = {"kind": "contract", **data}
    try:
        return _ADAPTER.validate_python(data)
    except ValidationError as exc:
        raise ContractLoadError(_format_validation_error(exc)) from exc


def load_contract_text(text: str, *, fmt: str = "yaml") -> ContractTemplate | CompositeContract:
    return contract_from_dict(parse_document(text, fmt=fmt))


def load_contract_file(path: Path) -> ContractTemplate | CompositeContract:
    fmt = "json" if path.suffix == ".json" else "yaml"
    return load_contract_text(path.read_text(encoding="utf-8"), fmt=fmt)


def contract_digest(contract: ContractTemplate | CompositeContract) -> str:
    return digest(contract.model_dump(mode="json"))


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors()[:10]:
        loc = ".".join(str(p) for p in err["loc"])
        parts.append(f"{loc}: {err['msg']}")
    return "invalid contract: " + "; ".join(parts)
