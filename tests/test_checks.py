import json
from unittest.mock import AsyncMock
import pytest
from calendly_mcp import checks
from calendly_mcp.server import build_mcp


@pytest.mark.asyncio
@pytest.mark.parametrize("invitee", [True, False])
@pytest.mark.parametrize(
    "case",
    ["ok", "missing", "mismatch", "bad-id", "invalid-parent", "changed", "too-many"],
)
async def test_checks(monkeypatch, invitee, case):
    client = AsyncMock()
    client.__aenter__.return_value = client
    monkeypatch.setattr(checks, "CalendlyClient", lambda: client)
    path = "/scheduled_events/ABC/invitees/I" if invitee else "/event_types/ABC"
    ref = checks.ROOT + path
    fields = {"status": "active"} if invitee else {"active": True, "name": "Meeting"}
    row = {
        "uri": ref,
        "event": checks.ROOT + "/scheduled_events/ABC",
        "email": "hidden",
        **fields,
    }
    detail = dict(row)
    if case == "mismatch":
        detail["uri"] += "x"
    if case == "invalid-parent":
        if invitee:
            detail["event"] += "x"
        else:
            detail["active"] = 1
    if case == "changed":
        detail.update({"status": "canceled", "name": "other"})
    items = [] if case == "missing" else [row] * (21 if case == "too-many" else 1)
    client.request.side_effect = (
        [] if invitee else [{"resource": {"uri": checks.ROOT + "/users/A"}}]
    ) + [{"collection": items}, {"resource": detail}]
    key = "../ABC" if case == "bad-id" else "ABC"
    args = {"event_uuid": key, "invitee_uuid": "I"} if invitee else {"uuid": key}
    name = "calendly_get_event_invitee_status" if invitee else "calendly_get_event_type"
    output = json.loads((await build_mcp().call_tool(name, args))[0].text)
    assert "hidden" not in str(output)
    if case == "ok":
        assert output == fields
        assert client.request.await_args.args == ("GET", path)
    else:
        assert "error" in output
    if case == "bad-id":
        client.request.assert_not_called()
    if case in ("missing", "too-many"):
        assert client.request.await_count == (1 if invitee else 2)
