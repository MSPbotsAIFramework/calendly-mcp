"""Review rules for the generated tools: withheld fields, paging, write-once, error wording, default-off."""
import json

import httpx
import pytest

from calendly_mcp import client as client_module
from calendly_mcp.generated_tools import generated, generated_page
from calendly_mcp.generated_tools.generated_ops import OPS
from calendly_mcp.middleware import _credential
from calendly_mcp.server import build_mcp

ALL = ("read", "restricted_read", "write", "high_risk")
BY = {o["name"]: o for o in OPS}
CANCEL = "calendly_scheduled_events_create_scheduled_event_cancellation"
DELETE = "calendly_shares_delete_share"
LIST_ET = "calendly_event_types_list_event_types"
BUSY = "calendly_availability_list_user_busy_times"


@pytest.fixture(autouse=True)
def _cred():
    tok = _credential.set("tok-1")
    yield
    _credential.reset(tok)


@pytest.fixture
def mcp(monkeypatch):
    real = generated.register
    monkeypatch.setattr(generated, "register", lambda *a, **kw: real(*a, **kw, served=ALL))
    return build_mcp(check_grant=lambda n: True)


def _serve(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)}))

    async def _no_sleep(*_a, **_k):
        return None

    monkeypatch.setattr(client_module.asyncio, "sleep", _no_sleep)


async def _call(m, name, args):
    res = await m.call_tool(name, args)
    return json.loads((res[0] if isinstance(res, tuple) else res)[0].text)


def test_no_confirm_parameter_and_untested_note():
    assert generated.UNTESTED is True
    for op in OPS:
        assert "confirm" not in {p["py"] for p in op["params"]}


@pytest.mark.asyncio
async def test_description_marks_untested_and_params_have_text(mcp):
    tools = {t.name: t for t in await mcp.list_tools()}
    t = tools[LIST_ET]
    assert "[not yet tested with a live account]" in t.description and "<Info" not in t.description
    assert tools[DELETE].description.count("high risk") == 1
    for op in OPS:
        for p in op["params"]:
            assert p["desc"].strip()


@pytest.mark.asyncio
async def test_withheld_fields_are_removed_at_every_depth(mcp, monkeypatch):
    body = {"collection": [{
        "uri": "https://api.calendly.com/event_types/E1", "name": "Intro", "scheduling_url": "https://calendly.com/x/y",
        "schedulingUrl": "u", "custom_questions": [{"name": "q"}], "customFields": [1],
        "profile": {"owner": "https://api.calendly.com/users/U1", "avatar_url": "a", "contactEmail": "a@b.c", "Phone-Number": "1"},
        "fields": [{"name": "Custom Field", "value": "secret-v"}, {"name": "Color", "value": "blue"}],
        "internal_note": "n", "cost_centre": "CC1", "billing_rate": 5, "tax_rate": 0.2,
    }], "pagination": {"count": 1, "next_page_token": None}}
    _serve(monkeypatch, lambda r: httpx.Response(200, json=body))
    out = await _call(mcp, LIST_ET, {"organization": "o"})
    text = json.dumps(out)
    for gone in ("scheduling", "custom", "avatar", "@b.c", "Phone", "secret-v", "internal", "billing", "calendly.com/x"):
        assert gone not in text
    row = out["collection"][0]
    assert row["uri"].endswith("E1") and row["name"] == "Intro" and row["tax_rate"] == 0.2 and row["cost_centre"] == "CC1"
    assert {"name": "Color", "value": "blue"} in row["fields"]


@pytest.mark.asyncio
async def test_steering_values_cannot_name_withheld_fields(mcp, monkeypatch):
    calls = []
    _serve(monkeypatch, lambda r: calls.append(r) or httpx.Response(200, json={"collection": []}))
    out = await _call(mcp, LIST_ET, {"organization": "o", "sort": "name:asc,customQuestions:asc"})
    assert out["error"]["code"] == "invalid_argument" and not calls
    for op in OPS:
        if op["cls"] == "read":
            for p in op["params"]:
                assert not generated.DROP_PATTERN.search(p["wire"])
                for v in p.get("enum") or []:
                    assert not generated.DROP_PATTERN.search(str(v).split(":")[0])


@pytest.mark.asyncio
async def test_page_size_capped_and_next_page_explained(mcp, monkeypatch):
    seen = []

    def handler(r):
        seen.append(r)
        return httpx.Response(200, json={"collection": [{"uri": f"u{i}"} for i in range(3)],
                                         "pagination": {"count": 3, "next_page_token": "TOK9"}})

    _serve(monkeypatch, handler)
    assert (await _call(mcp, LIST_ET, {"organization": "o", "count": 51}))["error"]["code"] == "invalid_argument" and not seen
    out = await _call(mcp, LIST_ET, {"organization": "o", "count": 50, "page_token": "T1"})
    assert seen[0].url.params["count"] == "50" and seen[0].url.params["page_token"] == "T1"
    assert out["result"]["next_page_token"] == "TOK9" and "page_token" in out["next_page"]


@pytest.mark.asyncio
async def test_rows_cut_by_the_response_cap_say_how_to_continue(mcp, monkeypatch):
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"collection": [{"uri": f"u{i}"} for i in range(80)], "pagination": {}}))
    out = await _call(mcp, LIST_ET, {"organization": "o"})
    assert "Rows were cut" in out["next_page"] and "count=50" in out["next_page"]


@pytest.mark.asyncio
async def test_local_limit_and_offset_for_unpaged_lists(mcp, monkeypatch):
    seen = []

    def handler(r):
        seen.append(r)
        return httpx.Response(200, json={"collection": [{"uri": f"b{i}"} for i in range(120)]})

    _serve(monkeypatch, handler)
    out = await _call(mcp, BUSY, {"user": "u", "start_time": "a", "end_time": "b", "limit": 10, "offset": 100})
    assert [r["uri"] for r in out["collection"]][0] == "b100" and len(out["collection"]) == 10 and out["total"] == 120
    assert "offset=110" in out["next_page"]
    assert "limit" not in seen[0].url.params and "offset" not in seen[0].url.params
    out = await _call(mcp, BUSY, {"user": "u", "start_time": "a", "end_time": "b"})
    assert len(out["collection"]) == 50 and "offset=50" in out["next_page"]
    assert (await _call(mcp, BUSY, {"user": "u", "start_time": "a", "end_time": "b", "limit": 99}))["error"]["code"] == "invalid_argument"


@pytest.mark.asyncio
@pytest.mark.parametrize("make", [
    lambda r: httpx.Response(503, json={"message": "x"}),
    lambda r: httpx.Response(200, content=b""),
    lambda r: httpx.Response(302, headers={"Location": "https://other.example/x"}),
    lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("t")),
    lambda r: (_ for _ in ()).throw(httpx.ConnectError("c")),
])
async def test_unknown_write_outcome_is_sent_once_and_not_retryable(mcp, monkeypatch, make):
    calls = []
    _serve(monkeypatch, lambda r: calls.append(r) or make(r))
    out = await _call(mcp, CANCEL, {"uuid": "e1", "body": {"reason": "r"}})
    err = out["error"]
    assert len(calls) == 1 and err["retryable"] is False
    assert "may already have been carried out" in err["message"] and "Check" in err["message"]


@pytest.mark.asyncio
async def test_write_429_is_retryable_and_says_not_carried_out(mcp, monkeypatch):
    calls = []
    _serve(monkeypatch, lambda r: calls.append(r) or httpx.Response(429, json={"message": "Too many"}))
    err = (await _call(mcp, CANCEL, {"uuid": "e1", "body": {}}))["error"]
    assert err["retryable"] is True and err["http_status"] == 429 and "Not carried out" in err["message"] and "again" in err["message"]


@pytest.mark.asyncio
async def test_write_4xx_keeps_the_vendor_reason(mcp, monkeypatch):
    _serve(monkeypatch, lambda r: httpx.Response(409, json={"title": "Conflict", "message": "Event already canceled"}))
    err = (await _call(mcp, CANCEL, {"uuid": "e1", "body": {}}))["error"]
    assert err["code"] == "conflict" and "Event already canceled" in err["message"] and err["retryable"] is False


@pytest.mark.asyncio
async def test_204_delete_is_success_and_empty_read_is_marked(mcp, monkeypatch):
    _serve(monkeypatch, lambda r: httpx.Response(204))
    assert await _call(mcp, DELETE, {"uuid": "s1"}) == {"ok": True}
    assert (await _call(mcp, "calendly_users_get_current_user", {})).get("empty") is True


@pytest.mark.asyncio
async def test_default_off_without_header_or_grant():
    assert not {o["name"] for o in OPS} & {t.name for t in await build_mcp().list_tools()}
    assert all(t.meta["requiresExplicitGrant"] for t in await build_mcp(check_grant=lambda n: True).list_tools() if t.name in BY)
    assert generated.SERVED == ("read", "restricted_read", "write", "high_risk")


def test_restricted_reads_have_no_value_matching_filters():
    for op in OPS:
        if op["cls"] in ("read", "restricted_read"):
            names = {p["wire"] for p in op["params"]}
            assert not names & {"email", "invitee_email", "phone_number"}, op["name"]


@pytest.mark.asyncio
async def test_change_tools_say_what_they_change_and_are_annotated(mcp):
    tools = {t.name: t for t in await mcp.list_tools()}
    for op in OPS:
        t = tools[op["name"]]
        assert "[not yet tested with a live account]" in t.description
        if op["cls"] in ("write", "high_risk"):
            assert t.annotations.readOnlyHint is False
            assert t.annotations.destructiveHint == (op["method"] in ("DELETE", "PUT", "PATCH") or op["cls"] == "high_risk")
            assert op["name"] in generated.EFFECTS and generated.EFFECTS[op["name"]] in t.description
        else:
            assert t.annotations.readOnlyHint is True


def test_withheld_names_and_params():
    from calendly_mcp.generated_tools import generated_ops as o
    for pat in ("text_reminder_number", "questions_and_answers"):
        assert o._DROP.search(pat)
    ops = {op["name"]: op for op in o.OPS}
    assert "attendee" not in [p["wire"] for p in ops["calendly_notetaker_list_meeting_recaps"]["params"]]
    assert "search_term" not in [p["wire"] for p in ops["calendly_activity_log_list_activity_log_entries"]["params"]]
