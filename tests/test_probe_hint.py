"""A probe hint round-trips through its wire form: what the broker sends as ``try`` parses back."""

import asyncio
import socket

import httpx
import pytest

from vramstoker.broker.probe import Hint, ProbeResult, probe


def test_hint_round_trips_through_its_alias():
    hint = Hint(problem="The broker cannot find host.", try_=["Write it as http://<address>:<port>"])

    wire = hint.model_dump(by_alias=True)

    assert wire["try"] == ["Write it as http://<address>:<port>"]
    assert Hint.model_validate(wire).try_ == ["Write it as http://<address>:<port>"]


def test_probe_result_hints_round_trip_through_the_wire_form():
    result = ProbeResult(
        url="http://x:1",
        ok=False,
        steps=[],
        hints=[Hint(problem="Refused.", try_=["Start the service"])],
    )

    parsed = ProbeResult.model_validate(result.model_dump(by_alias=True))

    assert parsed.hints[0].try_ == ["Start the service"]


async def test_probe_tries_subsequent_resolved_addresses_when_first_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()
    infos = [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 11434, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 11434)),
    ]

    async def fake_getaddrinfo(*_args, **_kwargs):
        return infos

    attempted: list[str] = []

    class _DummyWriter:
        def close(self) -> None:
            pass

        async def wait_closed(self) -> None:
            pass

    async def fake_open_connection(host, port, **kwargs):
        attempted.append(host)
        if host == "::1":
            raise ConnectionRefusedError("IPv6 refused")
        return None, _DummyWriter()

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=httpx.ByteStream(b"ok")))
    ) as client:
        res = await probe("http://localhost:11434", client)

    assert attempted == ["::1", "127.0.0.1"]
    assert res.ok is True
    connect = next(s for s in res.steps if s.step == "connect")
    assert connect.ok is True and "127.0.0.1:11434" in connect.detail
