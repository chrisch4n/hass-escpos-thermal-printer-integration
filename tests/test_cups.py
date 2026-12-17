"""Exercise CUPS configuration and binary IPP jobs against a loopback queue."""

from struct import pack
from types import SimpleNamespace

from aiohttp import web
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.escpos_printer.const import DOMAIN
from custom_components.escpos_printer.printer import CupsPrinterConfig, create_printer_adapter
from custom_components.escpos_printer.printer.cups_adapter import (
    CupsError,
    _check_reply,
    queue_url,
)
from custom_components.escpos_printer.sample_print import async_print_sample


@pytest.fixture
async def queue(socket_enabled, unused_tcp_port):
    """Serve IPP probe and print responses without requiring a CUPS daemon."""
    state = SimpleNamespace(port=unused_tcp_port, jobs=[], accepting=True, status=0, http=200)

    async def handle(request):
        assert request.content_type == "application/ipp"
        body = await request.read()
        assert body[:2] == b"\x01\x01"
        assert f"ipp://127.0.0.1:{state.port}{request.path}".encode() in body
        reply = (
            b"\x01\x01"
            + pack(">H", state.status)
            + body[4:8]
            + b"\x01\x47\x00\x12attributes-charset\x00\x05utf-8"
        )
        if body[2:4] == b"\x00\x0b":
            assert body.endswith(b"printer-is-accepting-jobs\x03")
            reply += b"\x04\x22\x00\x19printer-is-accepting-jobs\x00\x01" + bytes([state.accepting])
        else:
            assert body[2:4] == b"\x00\x02"
            header, marker, payload = body.partition(b"application/vnd.cups-raw\x03")
            assert header
            assert marker
            state.jobs.append(payload)
            reply += b"\x02\x21\x00\x06job-id\x00\x04\x00\x00\x00\x01"
        return web.Response(body=reply + b"\x03", content_type="application/ipp", status=state.http)

    app = web.Application()
    app.router.add_post("/printers/{name}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", state.port).start()
        yield state
    finally:
        await runner.cleanup()


async def test_cups_flow(hass, queue):
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    fid = result["flow_id"]
    result = await flow.async_configure(fid, {"connection_type": "cups"})
    assert result["step_id"] == "cups"
    values = {
        "host": "127.0.0.1",
        "port": queue.port,
        "queue": "CatPrint_USB",
        "tls": False,
        "timeout": 4,
    }
    bad = await flow.async_configure(fid, {**values, "queue": "../admin"})
    assert bad["errors"] == {"base": "cups_invalid"}
    queue.accepting = False
    bad = await flow.async_configure(fid, values)
    assert bad["errors"] == {"base": "cups_unavailable"}
    queue.accepting = True
    result = await flow.async_configure(fid, values)
    assert result["step_id"] == "codepage"
    result = await flow.async_configure(
        fid, {"codepage": "", "line_width": "48", "default_align": "left", "default_cut": "none"}
    )
    assert result["type"] == "create_entry"
    entry = result["result"]
    await hass.async_block_till_done()
    assert entry.title == "CUPS (CatPrint_USB)"
    assert not queue.jobs
    adapter = entry.runtime_data.adapter
    assert adapter.get_status()
    await adapter.print_text(hass, text="Test", cut="none")
    assert len(queue.jobs) == 1
    assert b"Test" in queue.jobs[0]
    await async_print_sample(hass, entry)
    assert len(queue.jobs) == 2
    assert b"Receipt demo" in queue.jobs[1]
    assert b"\x1dV" in queue.jobs[1]
    other = await flow.async_init(DOMAIN, context={"source": "user"})
    await flow.async_configure(other["flow_id"], {"connection_type": "cups"})
    dup = await flow.async_configure(other["flow_id"], {**values, "queue": "catprint_usb"})
    assert dup["reason"] == "already_configured"
    change = await flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    updated = await flow.async_configure(change["flow_id"], {**values, "queue": "Desk"})
    assert updated["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.data["queue"] == "Desk"
    assert entry.unique_id.endswith("/desk")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cups_atomic_jobs(hass, queue):
    config = CupsPrinterConfig(host="127.0.0.1", port=queue.port, queue="Desk")
    adapter = create_printer_adapter(config)
    await adapter.start(hass, keepalive=True, status_interval=0)
    assert adapter.get_connection_info().endswith("/printers/Desk")
    async with adapter.batch_connection(hass) as page:
        await page.print_text(text="First")
        await page.print_text(text="Second")
        assert not queue.jobs
    assert len(queue.jobs) == 1
    assert queue.jobs[0].index(b"First") < queue.jobs[0].index(b"Second")

    async def fail_batch():
        async with adapter.batch_connection(hass) as page:
            await page.print_text(text="Discard")
            raise RuntimeError

    with pytest.raises(RuntimeError):
        await fail_batch()
    assert len(queue.jobs) == 1
    queue.status = 0x0406
    with pytest.raises(HomeAssistantError, match="cups_print_failed"):
        await adapter.print_text(hass, text="Rejected")
    assert len(queue.jobs) == 2
    assert not adapter.get_status()
    queue.http = 403
    await adapter.async_request_status_check(hass)
    assert not adapter.get_status()
    await adapter.stop(hass)


def test_cups_url_and_reply_validation():
    assert (
        str(queue_url(CupsPrinterConfig(host="::1", queue="Desk", tls=True)))
        == "https://[::1]:631/printers/Desk"
    )
    for host in ("user@host", "http://host", "host/path", ""):
        with pytest.raises(ValueError):
            queue_url(CupsPrinterConfig(host=host, queue="Desk"))
    header = pack(">HHIB", 0x0101, 0, 42, 1)
    for data in (
        b"",
        header + b"\x21",
        header + b"\x21\x00\xff",
        header + b"\x21\x00\x00\x00\x05x",
        header + b"\x02",
    ):
        with pytest.raises(CupsError):
            _check_reply(data, 42, probe=False)
    with pytest.raises(CupsError):
        _check_reply(header + b"\x03", 43, probe=False)
