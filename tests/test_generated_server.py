"""Wiring tests for the spec-generated tools on the real server object: default-off, grant gating,
comma-separated array params, bearer from the request context, write retry rules."""

from __future__ import annotations

import json

import httpx
import pytest

from calendly_mcp import client as client_module
from calendly_mcp.generated_tools import generated
from calendly_mcp.generated_tools.generated_ops import OPS
from calendly_mcp.middleware import _credential
from calendly_mcp.server import build_mcp

ALL_CLASSES = ("read", "restricted_read", "write", "high_risk")


@pytest.fixture
def all_served(monkeypatch):
    """Serve every class, so the write/confirm/retry paths of the registrar are still exercised."""
    real = generated.register
    monkeypatch.setattr(generated, "register", lambda *a, **kw: real(*a, **kw, served=ALL_CLASSES))



@pytest.fixture(autouse=True)
def _cred():
    tok = _credential.set("tok-1")
    yield
    _credential.reset(tok)


def _patch_transport(monkeypatch, handler):
    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(client_module.httpx, "AsyncClient", factory)

    async def _no_sleep(*_a, **_k):
        return None

    monkeypatch.setattr(client_module.asyncio, "sleep", _no_sleep)


async def _call(mcp, name, args):
    res = await mcp.call_tool(name, args)
    content = res[0] if isinstance(res, tuple) else res
    return json.loads(content[0].text)


@pytest.mark.asyncio
async def test_default_registers_no_generated_tool_and_grant_registers_only_reads():
    base = {t.name for t in await build_mcp().list_tools()}
    granted = await build_mcp(check_grant=lambda n: True).list_tools()
    gen = [t for t in granted if t.name not in base]
    assert {t.name for t in gen} == {o["name"] for o in OPS if o["cls"] == "read"} and gen  # SERVED = ("read",)
    assert all(t.meta["requiresExplicitGrant"] is True for t in gen)


@pytest.mark.asyncio
async def test_all_classes_served_when_asked(all_served):
    base = {t.name for t in await build_mcp().list_tools()}
    granted = await build_mcp(check_grant=lambda n: True).list_tools()
    gen = [t for t in granted if t.name not in base]
    assert len(gen) == 69
    assert all(t.meta["requiresExplicitGrant"] is True for t in gen)


@pytest.mark.asyncio
async def test_denied_grant_does_not_call_vendor(monkeypatch):
    calls = []
    _patch_transport(monkeypatch, lambda r: calls.append(r) or httpx.Response(200, json={}))
    mcp = build_mcp(check_grant=lambda n: False)
    out = await _call(mcp, "calendly_users_get_current_user", {})
    assert out["error"]["code"] == "unauthorized" and calls == []


@pytest.mark.asyncio
async def test_array_params_comma_separated_and_bearer(monkeypatch, all_served):
    seen = {}

    def handler(request):
        seen["url"], seen["auth"] = request.url, request.headers["authorization"]
        return httpx.Response(200, json={"collection": [{"uri": "u", "note": None}]})

    _patch_transport(monkeypatch, handler)
    mcp = build_mcp(check_grant=lambda n: True)
    out = await _call(mcp, "calendly_contacts_list_notes", {"contact": ["https://api.calendly.com/contacts/a", "https://api.calendly.com/contacts/b"], "count": 5})
    assert seen["url"].params["contact"] == "https://api.calendly.com/contacts/a,https://api.calendly.com/contacts/b"
    assert seen["url"].params["count"] == "5"
    assert seen["auth"] == "Bearer tok-1" and out == {"collection": [{"uri": "u"}]}


@pytest.mark.asyncio
async def test_write_needs_confirm_and_is_not_replayed_after_5xx(monkeypatch, all_served):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503, json={"message": "x"})

    _patch_transport(monkeypatch, handler)
    mcp = build_mcp(check_grant=lambda n: True)
    args = {"uuid": "ev1", "body": {"reason": "r"}}
    assert (await _call(mcp, "calendly_scheduled_events_create_scheduled_event_cancellation", args))["error"]["code"] == "invalid_argument"
    assert calls == []
    out = await _call(mcp, "calendly_scheduled_events_create_scheduled_event_cancellation", {**args, "confirm": True})
    assert len(calls) == 1 and out["error"]["code"] == "upstream_error" and out["error"]["retryable"] is False
    assert json.loads(calls[0].content) == {"reason": "r"} and calls[0].url.path == "/scheduled_events/ev1/cancellation"


@pytest.mark.asyncio
async def test_write_retried_on_429_and_read_retried_on_5xx(monkeypatch, all_served):
    seq = {"w": [429, 200], "r": [502, 200]}

    def handler(request):
        key = "w" if request.method == "POST" else "r"
        st = seq[key].pop(0)
        return httpx.Response(st, headers={"Retry-After": "0"}, json={"resource": {}} if st == 200 else {"message": "x"})

    _patch_transport(monkeypatch, handler)
    mcp = build_mcp(check_grant=lambda n: True)
    await _call(mcp, "calendly_scheduling_links_create_scheduling_link", {"body": {"max_event_count": 1}, "confirm": True})
    await _call(mcp, "calendly_users_get_current_user", {})
    assert seq == {"w": [], "r": []}
