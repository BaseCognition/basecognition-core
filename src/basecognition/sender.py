"""Sends events to BaseCognition: redacted, signed, batched, and spilled to disk when unreachable.

Sending never raises into the agent. If BaseCognition is down, the agent keeps working.
"""

import asyncio
import hashlib
import hmac
import json
import logging
from pathlib import Path
from typing import Any

import httpx

from basecognition.redact import redact_payload

log = logging.getLogger("basecognition")


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class Sender:
    def __init__(
        self,
        api_key: str,
        endpoint: str,
        *,
        spool: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        key_id, _, secret = api_key.partition(".")
        if not secret:
            raise ValueError("api_key must look like <key_id>.<secret>")
        self._key_id = key_id
        self._secret = secret
        self._spool = spool
        self._client = httpx.AsyncClient(base_url=endpoint, timeout=10, transport=transport)

    async def post(self, path: str, payload: dict[str, Any]) -> httpx.Response | None:
        """POST redacted JSON. Returns None when BaseCognition can't be reached."""
        body = json.dumps(redact_payload(payload), default=str).encode()
        try:
            response = await self._request("POST", path, body)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500:
                log.error("basecognition: %s rejected (%s)", path, exc.response.status_code)
                return None
            log.warning("basecognition: %s failed (%s); spooled", path, exc)
            self._write_spool(path, body)
            return None
        except httpx.HTTPError as exc:
            log.warning("basecognition: %s failed (%s); spooled", path, exc)
            self._write_spool(path, body)
            return None
        await self.flush_spool()
        return response

    async def get(self, path: str, timeout: float = 10) -> httpx.Response | None:
        try:
            return await self._request("GET", path, b"", timeout=timeout)
        except httpx.HTTPError as exc:
            log.warning("basecognition: %s failed (%s)", path, exc)
            return None

    async def flush_spool(self) -> None:
        if not self._spool or not self._spool.exists():
            return
        lines = self._spool.read_text().splitlines()
        self._spool.unlink()
        for line in lines:
            item = json.loads(line)
            try:
                await self._request("POST", item["path"], item["body"].encode())
            except httpx.HTTPError:
                self._write_spool(item["path"], item["body"].encode())

    async def close(self) -> None:
        await self._client.aclose()

    async def _request(
        self, method: str, path: str, body: bytes, timeout: float = 10
    ) -> httpx.Response:
        headers = {
            "content-type": "application/json",
            "x-bc-key": self._key_id,
            "x-bc-signature": sign(self._secret, body),
        }
        for attempt in range(3):
            try:
                response = await self._client.request(
                    method, path, content=body, headers=headers, timeout=timeout
                )
                if response.status_code < 500:
                    response.raise_for_status()
                    return response
            except httpx.TransportError:
                if attempt == 2:
                    raise
            await asyncio.sleep(0.2 * 2**attempt)
        response.raise_for_status()
        return response

    def _write_spool(self, path: str, body: bytes) -> None:
        if not self._spool:
            return
        self._spool.parent.mkdir(parents=True, exist_ok=True)
        with self._spool.open("a") as f:
            f.write(json.dumps({"path": path, "body": body.decode()}) + "\n")
