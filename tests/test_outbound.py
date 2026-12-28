"""A token is never sent over plain http outside the private network, unless its host is listed (ADR-0036)."""

from __future__ import annotations

import ast
from pathlib import Path

import httpx
import pytest
import structlog
from typer.testing import CliRunner

from vramstoker import outbound
from vramstoker.agent.app import Agent, AgentSettings
from vramstoker.broker.actions import ActionError, container_action, warm_service
from vramstoker.broker.config import BrokerConfig, OperatorService, RegisteredService
from vramstoker.broker.state import Broker
from vramstoker.cli import app

SRC = Path(outbound.__file__).parent
LIST = "ARGUS_PLAIN_HTTP_KEY_HOSTS"
AGENT, SERVICE = "http://gpu.example.com:9110", "http://llm.example.com:8000"
CONFIG = {
    "nodes": {"far": {"agent_url": AGENT}},
    "services": [
        {
            "id": "llm",
            "node": "far",
            "adapter": "argus-http",
            "base_url": SERVICE,
            "container": "llm",
            "token_env": "TEST_LLM_TOKEN",
            "warm_path": "/admin/wake",
        }
    ],
}


@pytest.fixture(autouse=True)
def _tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGUS_ENV_FILE", "off")
    monkeypatch.delenv(LIST, raising=False)
    monkeypatch.delenv("VRAMSTOKER_AGENT_READ_TOKEN", raising=False)
    monkeypatch.setenv("VRAMSTOKER_AGENT_TOKEN", "agent-tok")
    monkeypatch.setenv("TEST_LLM_TOKEN", "llm-tok")
    monkeypatch.setattr(outbound, "_told", type(outbound._told)())


@pytest.mark.parametrize(
    "url",
    [
        "https://gpu.example.com",
        "http://127.0.0.1:8120",
        "http://localhost:8120",
        "http://[::1]:8120",
        "http://192.168.1.20:9110",
        "http://10.0.0.5",
        "http://172.16.0.9",
        "http://100.64.0.7:9110",  # a VPN's shared address space, such as Tailscale's
        "http://[fd12:3456::1]:9110",
        "http://[fe80::1%25eth0]:9110",
        "http://[::ffff:192.168.1.20]:9110",
        "http://rtx3090:9110",
        "http://argus_comfyui:8188",
        "http://GPU.LAN.:9110",
        "http://host.docker.internal:11434",
    ],
)
def test_a_token_goes_over_https_and_inside_a_private_network(url: str) -> None:
    assert outbound.withheld(url) is None
    assert outbound.bearer("tok", url) == {"Authorization": "Bearer tok"}
    assert outbound.bearer(None, url) == outbound.bearer("", url) == {}


@pytest.mark.parametrize(
    "url",
    [
        "http://8.8.8.8:9110",
        "http://gpu.example.com:9110",
        "http://box.tailnet.ts.net:9110",
        "http://evil.example/.lan",
        "http://192.168.1.20@8.8.8.8/",
        "http://lan.example",
        "http://172.32.0.1",
        "http://[2001:db9::1]:9110",
        "http://[::ffff:8.8.8.8]:9110",
        "http://[64:ff9b::808:808]",
        "http://134744072",  # 8.8.8.8, to the C library
        "http://0x8080808",
        "http://8.8.2056",
        "http://exa%6dple",
        "http://gpü",
        "http://224.0.0.1",
        "http://",
        "http://[bad",
    ],
)
def test_no_token_goes_anywhere_else_over_plain_http(url: str) -> None:
    with structlog.testing.capture_logs() as logs:
        assert outbound.bearer("s3cret", url) == {} == outbound.bearer("s3cret", url)
    assert [e["event"] for e in logs] == ["token_withheld"], "said once, not on every poll"
    assert "s3cret" not in str(logs)


def test_the_withheld_log_does_not_keep_every_host_forever() -> None:
    outbound._told.clear()
    n = 400
    for i in range(n):
        assert outbound.bearer("tok", f"http://host{i}.example.com:9") == {}
    assert len(outbound._told) < n
    # A host still in the window is not logged again; one that fell out of it is.
    with structlog.testing.capture_logs() as logs:
        outbound.bearer("tok", "http://host399.example.com:9")
        outbound.bearer("tok", "http://host0.example.com:9")
    assert [e["event"] for e in logs] == ["token_withheld"]


def test_a_listed_host_gets_its_token_at_the_listed_port_only(monkeypatch: pytest.MonkeyPatch) -> None:
    assert f"add gpu.example.com:9110 to {LIST}" in (outbound.withheld(AGENT) or "")
    monkeypatch.setenv(LIST, "other.example, gpu.example.com:9110")
    assert outbound.bearer("tok", AGENT) == {"Authorization": "Bearer tok"}
    assert outbound.withheld("http://gpu.example.com:9111")


def _broker(seen: list[httpx.Request], status: int = 401) -> Broker:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        up = request.url.path == "/health"
        return httpx.Response(200 if up else status, json={"loaded": False, "busy": False} if up else {"detail": "no"})

    return Broker(BrokerConfig.model_validate(CONFIG), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_the_broker_sends_a_public_host_neither_the_read_nor_the_service_token(monkeypatch) -> None:
    for listed in ("", "gpu.example.com, llm.example.com"):
        monkeypatch.setenv(LIST, listed)
        seen: list[httpx.Request] = []
        broker = _broker(seen)
        await broker.poll_once()
        node = broker.nodes["far"]
        await broker.aclose()
        assert {r.url.host for r in seen} == {"gpu.example.com", "llm.example.com"}
        assert all(("authorization" in r.headers) is bool(listed) for r in seen)
        assert (LIST in (node.error or "")) is not bool(listed), "the 401 must not read as a wrong token"
        assert broker.registry.describe_services()[0]["admin_token"] is True, "it is set, only not sent"


async def test_a_down_service_says_that_its_token_was_held_back() -> None:
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(401)))
    broker = Broker(BrokerConfig.model_validate(CONFIG), client=client)
    await broker.poll_once()
    error = broker.nodes["far"].services[0].error
    await broker.aclose()
    assert "401" in error and f"add llm.example.com:8000 to {LIST}" in error


async def test_a_container_action_is_refused_before_the_agent_token_is_sent() -> None:
    seen: list[httpx.Request] = []
    broker = _broker(seen)
    with pytest.raises(ActionError, match=f"cannot stop llm: .*gpu.example.com:9110 to {LIST}") as refused:
        await container_action(broker, broker.config.services[0], "stop")
    await broker.aclose()
    assert refused.value.status == 409 and not seen


async def test_a_warm_refused_for_want_of_the_token_says_why() -> None:
    seen: list[httpx.Request] = []
    broker = _broker(seen)
    with pytest.raises(ActionError, match=f"/admin/wake: HTTP 401 .*llm.example.com:8000 to {LIST}"):
        await warm_service(broker, "llm", force=True)
    await broker.aclose()
    assert not [r for r in seen if "authorization" in r.headers]


@pytest.mark.parametrize("cls", [RegisteredService, OperatorService])
def test_a_registered_or_operator_services_token_is_held_back_too(cls, monkeypatch) -> None:
    base = {"id": "s", "node": "far", "adapter": "argus-http", "base_url": SERVICE}
    extra = {"tenant": "t", "resident": "r"} if cls is RegisteredService else {}
    svc = cls(**base, **extra).with_token("tok")
    assert svc.headers() == {} and svc.has_token and LIST in svc.token_withheld
    monkeypatch.setenv(LIST, "llm.example.com:8000")
    assert svc.headers() == {"Authorization": "Bearer tok"} and svc.token_withheld is None
    svc.with_token(None)
    assert svc.headers() == {} and not svc.has_token


async def test_an_agent_does_not_announce_itself_with_its_token_to_a_public_broker(monkeypatch) -> None:
    seen: list[httpx.Request] = []

    def broker(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    agent = Agent.__new__(Agent)  # announce() reads the settings and nothing else
    agent.settings = AgentSettings(node="far", token="agent-tok", broker_url="http://broker.example.com:8120")
    async with httpx.AsyncClient(transport=httpx.MockTransport(broker)) as client:
        with structlog.testing.capture_logs() as logs:
            assert not await agent.announce(client)
        assert not seen and logs[0]["event"] == "announce_withheld" and LIST in logs[0]["reason"]
        monkeypatch.setenv(LIST, "broker.example.com:8120")
        assert await agent.announce(client)
    assert seen[0].headers["authorization"] == "Bearer agent-tok"


def test_bench_stops_before_it_sends_the_caller_token_to_a_public_broker(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_GPU_BROKER_TOKEN", "caller-tok")
    monkeypatch.delenv("VRAMSTOKER_CONFIG", raising=False)

    def refuse(**_kw):
        raise AssertionError("a client was opened")

    monkeypatch.setattr(httpx, "AsyncClient", refuse)
    result = CliRunner().invoke(app, ["bench", "--broker", "http://broker.example.com:8120"])
    assert result.exit_code == 1 and f"broker.example.com:8120 to {LIST}" in result.output
    assert "caller-tok" not in result.output


def _authorization_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and str(node.value).lower() == "authorization"


def _writes_authorization(node: ast.AST) -> bool:
    """Whether *node* names the Authorization header in a write or a header-shaped construction."""
    if _authorization_name(node):
        return True
    return isinstance(node, ast.keyword) and (node.arg or "").lower() == "authorization"


def test_no_other_module_writes_an_authorization_header() -> None:
    trees = {str(p.relative_to(SRC)): ast.parse(p.read_text(encoding="utf-8")) for p in SRC.rglob("*.py")}
    assert {name for name, tree in trees.items() if any(map(_writes_authorization, ast.walk(tree)))} == {"outbound.py"}


@pytest.mark.parametrize(
    "source",
    [
        'headers = {"Authorization": token}',
        'headers["Authorization"] = token',
        "headers = dict(Authorization=token)",
        'headers.setdefault("Authorization", token)',
        'headers.add("authorization", token)',
        'headers.update({"Authorization": token})',
        'pairs = [("Authorization", token)]',
    ],
)
def test_the_authorization_guard_flags_common_write_patterns(source: str) -> None:
    tree = ast.parse(source)
    assert any(map(_writes_authorization, ast.walk(tree))), source
