"""Submit one complete ESC/POS document per CUPS job over IPP/1.1."""

from __future__ import annotations

import asyncio
from ipaddress import ip_address
import re
from secrets import randbelow
from struct import pack, unpack_from
from typing import Any

from aiohttp import ClientError
from escpos.printer import Dummy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util
from yarl import URL

from ..const import DOMAIN
from .base_adapter import EscposPrinterAdapterBase
from .config import CupsPrinterConfig

_MAX_REPLY = 256 * 1024
_PRINT_JOB = 0x02
_GET_PRINTER_ATTRIBUTES = 0x0B


class CupsError(Exception):
    """The queue did not confirm the requested operation."""


def queue_url(config: CupsPrinterConfig) -> URL:
    """Build the queue endpoint from a bare hostname and a single queue name."""
    host = config.host
    try:
        ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,252}", host):
            raise ValueError("Invalid CUPS host") from None
    if "%" in host or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,126}", config.queue):
        raise ValueError("Invalid CUPS endpoint")
    return URL.build(
        scheme="https" if config.tls else "http",
        host=host,
        port=config.port,
        path=f"/printers/{config.queue}",
    )


def _attribute(tag: int, name: bytes, value: bytes) -> bytes:
    return pack(">BH", tag, len(name)) + name + pack(">H", len(value)) + value


def _request(url: URL, request_id: int, document: bytes | None) -> bytes:
    uri = url.with_scheme("ipps" if url.scheme == "https" else "ipp")
    operation = _GET_PRINTER_ATTRIBUTES if document is None else _PRINT_JOB
    body = (
        pack(">HHIB", 0x0101, operation, request_id, 0x01)
        + _attribute(0x47, b"attributes-charset", b"utf-8")
        + _attribute(0x48, b"attributes-natural-language", b"en")
        + _attribute(0x45, b"printer-uri", str(uri).encode("ascii"))
        + _attribute(0x42, b"requesting-user-name", b"homeassistant")
    )
    if document is None:
        return (
            body + _attribute(0x44, b"requested-attributes", b"printer-is-accepting-jobs") + b"\x03"
        )
    return (
        body
        + _attribute(0x49, b"document-format", b"application/vnd.cups-raw")
        + b"\x03"
        + document
    )


def _check_reply(data: bytes, request_id: int, *, probe: bool) -> None:
    """Check IPP status independently of HTTP and require a positive queue probe."""
    if len(data) < 10 or data[0] not in (1, 2) or data[8] != 1:
        raise CupsError
    status, reply_id = unpack_from(">HI", data, 2)
    if status >= 0x100 or reply_id != request_id:
        raise CupsError
    offset = 8
    accepting = False
    while offset < len(data):
        tag = data[offset]
        offset += 1
        if tag == 3:
            if probe and not accepting:
                raise CupsError
            return
        if tag < 0x10:
            continue
        if offset + 2 > len(data):
            raise CupsError
        size = unpack_from(">H", data, offset)[0]
        offset += 2
        name = data[offset : offset + size]
        offset += size
        if offset + 2 > len(data):
            raise CupsError
        size = unpack_from(">H", data, offset)[0]
        offset += 2
        if tag == 0x22 and name == b"printer-is-accepting-jobs":
            accepting = data[offset : offset + size] == b"\x01"
        offset += size
    raise CupsError


async def cups_request(
    hass: HomeAssistant, config: CupsPrinterConfig, document: bytes | None = None
) -> None:
    """Probe or submit once. Replaying a timed-out POST could print a second receipt."""
    url = queue_url(config)
    request_id = randbelow(0x7FFFFFFF) + 1
    try:
        async with (
            asyncio.timeout(config.timeout),
            async_get_clientsession(hass).post(
                url,
                data=_request(url, request_id, document),
                headers={"Content-Type": "application/ipp"},
                allow_redirects=False,
            ) as response,
        ):
            if response.status != 200 or response.content_type != "application/ipp":
                raise CupsError
            data = bytearray()
            async for chunk in response.content.iter_chunked(8192):
                if len(data) + len(chunk) > _MAX_REPLY:
                    raise CupsError
                data.extend(chunk)
            _check_reply(bytes(data), request_id, probe=document is None)
    except (ClientError, TimeoutError, OSError) as exc:
        raise CupsError from exc


class CupsPrinterAdapter(EscposPrinterAdapterBase):
    """Render into memory and submit only after the entire job succeeds."""

    def __init__(self, config: CupsPrinterConfig) -> None:
        super().__init__(config)
        self._cups = config

    def _connect(self) -> Dummy:
        return Dummy(profile=self._profile_for_constructor())

    def get_connection_info(self) -> str:
        return str(queue_url(self._cups))

    async def start(self, hass: HomeAssistant, *, keepalive: bool, status_interval: int) -> None:
        await super().start(hass, keepalive=False, status_interval=status_interval)

    async def _status_check(self, hass: HomeAssistant) -> None:
        async with self._probe_lock_or_skip() as acquired:
            if not acquired:
                return
            try:
                await cups_request(hass, self._cups)
            except CupsError:
                self._last_check = self._last_error = dt_util.utcnow()
                self._last_error_reason = "CUPS queue unavailable"
                self._notify_status_change(False)
            else:
                self._last_error_reason = None
                await self._mark_success()

    async def _release_printer(
        self,
        hass: HomeAssistant,
        printer: Any,
        *,
        owned: bool,
        failed: bool = False,
        notify_status: bool = True,
    ) -> None:
        try:
            if not failed and (document := printer.output):
                await cups_request(hass, self._cups, document)
                self._last_error_reason = None
        except CupsError as exc:
            failed = True
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cups_print_failed"
            ) from exc
        finally:
            await super()._release_printer(
                hass, printer, owned=owned, failed=failed, notify_status=notify_status
            )
