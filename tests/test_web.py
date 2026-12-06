from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from aiohttp.test_utils import TestClient, TestServer

from mcx import config as cfg
from mcx.paths import Paths
from mcx.service import Service
from mcx.web import WebApp
from tests.fakes import ALICE, FakeModel, FakeRadio

TOKEN = "t" * 43


@pytest.fixture
async def client(service: Service, paths: Paths) -> AsyncIterator[TestClient]:
    server = TestServer(WebApp(service, paths, TOKEN, 0).build(), host="127.0.0.1")
    await server.start_server()
    app_port = server.port
    web = WebApp(service, paths, TOKEN, app_port)
    await server.close()
    server = TestServer(web.build(), host="127.0.0.1", port=app_port)
    c = TestClient(server)
    await c.start_server()
    yield c
    await c.close()


AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def test_requires_token(client: TestClient) -> None:
    assert (await client.get("/api/status")).status == 401
    assert (await client.get("/api/status", headers={"Authorization": "Bearer wrong"})).status == 401
    assert (await client.get("/api/status", headers=AUTH)).status == 200


async def test_rejects_foreign_host_and_origin(client: TestClient) -> None:
    r = await client.get("/api/status", headers={**AUTH, "Host": "evil.example"})
    assert r.status == 421
    r = await client.post("/api/bot/kill", headers={**AUTH, "Origin": "http://evil.example"})
    assert r.status == 403


async def test_login_code_is_single_use(client: TestClient) -> None:
    code = (await (await client.post("/api/login-code", headers=AUTH)).json())["code"]
    first = await client.get(f"/login?c={code}", allow_redirects=False)
    assert first.status == 302 and "mcx_token" in first.cookies
    second = await client.get(f"/login?c={code}", allow_redirects=False)
    assert second.status == 401


async def test_public_channel_send_needs_confirmation(client: TestClient, radio: FakeRadio) -> None:
    r = await client.post("/api/send", headers=AUTH, json={"kind": "channel", "peer": "0", "text": "hi"})
    assert r.status == 409
    assert radio.sent == []
    r = await client.post(
        "/api/send", headers=AUTH, json={"kind": "channel", "peer": "0", "text": "hi", "confirm_public": True}
    )
    assert r.status == 200 and radio.sent == [("channel", (0, "hi"))]


async def test_advert_needs_confirmation(client: TestClient, radio: FakeRadio) -> None:
    assert (await client.post("/api/advert", headers=AUTH, json={"flood": True})).status == 409
    assert radio.sent == []


async def test_bot_allowlist_refuses_public(client: TestClient) -> None:
    r = await client.post("/api/bot", headers=AUTH, json={"allow_channels": ["Public"]})
    assert r.status == 400


async def test_estimate_and_messages(client: TestClient) -> None:
    est = await (
        await client.post("/api/estimate", headers=AUTH, json={"kind": "dm", "peer": ALICE, "text": "hey"})
    ).json()
    assert est["bytes"] == 3 and est["limit"] == 150 and est["airtime_s"] > 0
    r = await client.get(f"/api/messages?kind=dm&peer={ALICE}", headers=AUTH)
    assert r.status == 200 and await r.json() == []


async def test_bad_node_key_and_trace_path(client: TestClient) -> None:
    assert (await client.post("/api/node/zz/request/status", headers=AUTH)).status == 400
    assert (await client.post("/api/trace", headers=AUTH, json={"path": "a1;rm"})).status == 400


async def test_map_asset_path_traversal_refused(client: TestClient) -> None:
    r = await client.get("/map-assets/..%2F..%2Fstate%2Fapi-token", headers=AUTH)
    assert r.status in (400, 404)


async def test_index_served_with_csp(client: TestClient) -> None:
    r = await client.get("/", headers=AUTH)
    body = await r.text()
    assert r.status == 200 and "Content-Security-Policy" in body


async def test_login_can_deep_link_a_tab(client: TestClient) -> None:
    code = (await (await client.post("/api/login-code", headers=AUTH)).json())["code"]
    r = await client.get(f"/login?c={code}&tab=map", allow_redirects=False)
    assert r.headers["Location"] == "/#tab=map"
    code = (await (await client.post("/api/login-code", headers=AUTH)).json())["code"]
    r = await client.get(f"/login?c={code}&tab=javascript:alert(1)", allow_redirects=False)
    assert r.headers["Location"] == "/"


@pytest.fixture
async def offline_client(paths: Paths) -> AsyncIterator[TestClient]:
    radio = FakeRadio()  # never connected
    service = Service(cfg.Config().validate(), paths, radio, FakeModel())
    probe = TestServer(WebApp(service, paths, TOKEN, 0).build(), host="127.0.0.1")
    await probe.start_server()
    port = probe.port
    await probe.close()
    web = WebApp(service, paths, TOKEN, port)
    client = TestClient(TestServer(web.build(), host="127.0.0.1", port=port))
    await client.start_server()
    yield client
    await client.close()


async def test_ai_draft_works_when_radio_is_offline(offline_client: TestClient) -> None:
    # The old UI failed to fetch because the daemon was down. With the daemon up and
    # no radio, assist must still return a draft.
    status = await (await offline_client.get("/api/status", headers=AUTH)).json()
    assert status["connected"] is False
    r = await offline_client.post(
        "/api/ai/draft",
        headers=AUTH,
        json={"kind": "channel", "peer": "1", "intent": "tell them we will be late"},
    )
    assert r.status == 200
    body = await r.json()
    assert body.get("text")
    send = await offline_client.post(
        "/api/send", headers=AUTH, json={"kind": "channel", "peer": "1", "text": "hi"}
    )
    assert send.status == 409
    assert "radio offline" in (await send.json())["error"]
