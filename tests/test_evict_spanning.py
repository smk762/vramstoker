"""Evicting a server that spans two cards of one machine (#370): a service names one node, but the eviction is
confirmed only when NVML shows the memory back on both cards. The agent and servers are fakes."""

from __future__ import annotations

import httpx
import pytest
from test_openai_server import T0, client_for, svc
from test_sleep_wake import World as OneCardWorld

from vramstoker.broker.actions import evict_resident
from vramstoker.broker.config import BrokerConfig
from vramstoker.broker.state import Broker
from vramstoker.models import GpuInfo, GpuProcess, NodeSnapshot

LOADED_MB, ASLEEP_MB = 6000, 300


class TwoCards(OneCardWorld):
    """The server holds *second* MB on card 1 while awake, and *second_after* once asleep."""

    def __init__(self, second: int = LOADED_MB, second_after: int = ASLEEP_MB, container: str = "llm") -> None:
        super().__init__()
        self.second, self.second_after, self.container = second, second_after, container

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not request.url.host.startswith("agent") or request.method != "GET":
            return super().handler(request)
        held = [ASLEEP_MB, self.second_after] if self.asleep else [LOADED_MB, self.second]
        snap = NodeSnapshot(
            node="gpu0",
            taken_at=T0,
            agent_version="t",
            gpus=[
                GpuInfo(index=i, name="g", uuid=f"u{i}", total_mb=8192, free_mb=8192 - mb, used_mb=mb)
                for i, mb in enumerate(held)
            ],
            processes=[
                GpuProcess(pid=7 + i, gpu=i, vram_mb=mb, container=name, first_seen=T0, idle_s=900)
                for i, (mb, name) in enumerate(zip(held, ["llm", self.container], strict=True))
            ],
        )
        return httpx.Response(200, json=snap.model_dump(mode="json"))


async def evict(world: TwoCards, second_agent: str = "http://agent:9110"):
    config = {
        "nodes": {
            "gpu0": {"agent_url": "http://agent:9110", "gpu": 0},
            "gpu1": {"agent_url": second_agent, "gpu": 1},
        },
        "services": [svc("vllm", evict_by="sleep")],
        "evict_confirm_s": 0.05,
    }
    broker = Broker(BrokerConfig.model_validate(config), client=client_for(world))
    await broker.poll_once()
    return await evict_resident(broker, "gpu0/llm", poll_s=0.01)


async def test_both_cards_giving_the_memory_back_confirms_it():
    result = await evict(TwoCards())
    assert result.confirmed and (result.before_mb, result.after_mb) == (LOADED_MB, ASLEEP_MB)


async def test_a_second_card_that_keeps_its_memory_leaves_it_unconfirmed():
    result = await evict(TwoCards(second_after=LOADED_MB))
    assert not result.confirmed
    assert "its memory on gpu1 was not seen back" in result.detail


@pytest.mark.parametrize(
    ("world", "second_agent"),
    [
        pytest.param(TwoCards(second=400, second_after=400), "http://agent:9110", id="only a CUDA context there"),
        pytest.param(TwoCards(second_after=LOADED_MB, container="other"), "http://agent:9110", id="another container"),
        pytest.param(TwoCards(second_after=LOADED_MB), "http://agent2:9110", id="same name on another machine"),
    ],
)
async def test_a_second_card_that_is_not_the_servers_does_not_hold_up_the_confirmation(world, second_agent):
    assert (await evict(world, second_agent)).confirmed
