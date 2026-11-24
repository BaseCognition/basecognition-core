"""Gmail read-side provider (Gmail API v1, ``gmail.readonly`` scope).

Endpoints (read-only): ``GET /gmail/v1/users/me/profile``,
``GET /gmail/v1/users/me/messages/{id}?format=full``, ``GET /gmail/v1/users/me/drafts/{id}``.
Data minimization: bodies are never stored; only a digest of the normalized ``text/plain`` body,
its length, headers needed for verification and attachment metadata. Correlation: the message
must carry the header ``X-BaseCognition-Task: <task key>``. A SENT label is not delivery or read
confirmation. Mapping status: fixture-tested only; **not live-tested**. Note that
``gmail.readonly`` exposes the whole mailbox; users may decline that scope.
"""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import UTC, datetime
from email.utils import getaddresses, parseaddr
from typing import Any

from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import Completeness, CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope, require_str
from basecognition.providers.generic.http import GuardedHttpClient

VERSION = "0.1.0"
SOURCE = "gmail"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
TASK_HEADER = "x-basecognition-task"


def normalize_body(text: str) -> str:
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip()


def body_digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(normalize_body(text).encode()).hexdigest()


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _walk(part: dict[str, Any], texts: list[str], attachments: list[dict[str, Any]]) -> None:
    mime = str(part.get("mimeType", ""))
    body = part.get("body") or {}
    if part.get("filename"):
        attachments.append(
            {
                "filename": str(part["filename"]),
                "mime_type": mime,
                "size": int(body.get("size", 0)),
                "attachment_id": body.get("attachmentId"),
            }
        )
    elif mime == "text/plain" and body.get("data"):
        texts.append(_b64(str(body["data"])).decode("utf-8", "replace"))
    for sub in part.get("parts") or []:
        _walk(sub, texts, attachments)


def normalize_message(m: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = m["payload"]
        headers = {str(h["name"]).lower(): str(h["value"]) for h in payload.get("headers", [])}
        texts: list[str] = []
        attachments: list[dict[str, Any]] = []
        _walk(payload, texts, attachments)
        text = "\n".join(texts)
        internal = datetime.fromtimestamp(int(m["internalDate"]) / 1000, tz=UTC)
    except (KeyError, TypeError, ValueError) as exc:
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected message shape") from exc

    def addrs(name: str) -> list[str]:
        return sorted({a.lower() for _, a in getaddresses([headers.get(name, "")]) if a})

    return {
        "message_id": str(m["id"]),
        "thread_id": str(m.get("threadId", "")),
        "labels": sorted(str(x) for x in m.get("labelIds", [])),
        "from": parseaddr(headers.get("from", ""))[1].lower() or None,
        "to": addrs("to"),
        "cc": addrs("cc"),
        "bcc": addrs("bcc"),
        "subject": headers.get("subject", ""),
        "rfc822_message_id": headers.get("message-id"),
        "task_key": headers.get(TASK_HEADER),
        "body_digest": body_digest(text) if texts else None,
        "body_length": len(normalize_body(text)) if texts else 0,
        "attachments": attachments,
        "internal_date": internal.isoformat().replace("+00:00", "Z"),
    }


class GmailProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="gmail",
            version=VERSION,
            source_type=SOURCE,
            api_version="v1",
            description="Gmail messages and drafts (read-only, minimized).",
            permissions=["OAuth scope https://www.googleapis.com/auth/gmail.readonly"],
            limitations=[
                "A sent-mail record is not recipient delivery or read confirmation.",
                "gmail.readonly grants mailbox-wide read access.",
            ],
            operations=[
                OperationManifest(
                    operation_id="get_message",
                    parameters={"message_id": "string"},
                    output="message",
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="get_draft",
                    parameters={"draft_id": "string"},
                    output="draft message",
                    correlation="task_bound",
                ),
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        fixture = context.connection.transport is not None
        try:
            op = request.operation_id
            name = "message_id" if op == "get_message" else "draft_id"
            if op not in ("get_message", "get_draft"):
                raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "unsupported operation")
            ident = require_str(request.typed_parameters, name)
            if not _ID_RE.match(ident):
                raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"invalid {name}")
            async with GuardedHttpClient(context, timeout=request.timeout_seconds) as client:
                profile = await client.get_json("/gmail/v1/users/me/profile")
                account = str(profile.get("emailAddress", "")).lower()
                expected = context.connection.account_identity
                if expected is not None and account != expected.lower():
                    raise ProviderError(
                        EvidenceErrorCode.FORBIDDEN, "mailbox does not match the configured account"
                    )
                if op == "get_message":
                    raw = await client.get_json(
                        f"/gmail/v1/users/me/messages/{ident}", {"format": "full"}
                    )
                else:
                    draft = await client.get_json(
                        f"/gmail/v1/users/me/drafts/{ident}", {"format": "full"}
                    )
                    raw = draft.get("message") if isinstance(draft, dict) else None
                    if not isinstance(raw, dict):
                        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "draft shape")
            data = normalize_message(raw)
            if op == "get_draft":
                data["draft_id"] = ident
            key = request.task_key
            corr = CorrelationInfo(
                status=CorrelationStatus.TASK_BOUND
                if key and data["task_key"] == key
                else CorrelationStatus.UNESTABLISHED
                if key
                else CorrelationStatus.RESOURCE_BOUND,
                method="X-BaseCognition-Task header == registered task key",
            )
            return envelope(
                request,
                context,
                source_type=SOURCE,
                provider_version=VERSION,
                data=data,
                source_identity=account,
                record_ids=[data["message_id"]],
                resource_time=datetime.fromisoformat(data["internal_date"].replace("Z", "+00:00")),
                completeness=Completeness.COMPLETE,
                correlation=corr,
                fixture=fixture,
            )
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )
