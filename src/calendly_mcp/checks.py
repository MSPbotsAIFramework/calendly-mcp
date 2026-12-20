"""List-bound label checks. No links or invitee identifiers returned."""

import re
from mcp.types import ToolAnnotations
from .client import CalendlyClient
from .errors import ToolError, dumps

ID = re.compile("[A-Za-z0-9_-]{1,64}")
ROOT = "https://api.calendly.com"
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)


async def lookup(uuid, invitee=None):
    if not ID.fullmatch(uuid) or invitee is not None and not ID.fullmatch(invitee):
        return ToolError("invalid_argument", "Invalid Calendly identifier").to_json()
    try:
        async with CalendlyClient() as client:
            params = {"count": 20}
            if invitee is None:
                profile = (await client.request("GET", "/users/me"))["resource"]["uri"]
                if not re.fullmatch(
                    r"https://api[.]calendly[.]com/users/[a-zA-Z0-9_-]{1,64}", profile
                ):
                    raise ValueError
                params["user"] = profile
                base = "/event_types"
                key = uuid
            else:
                base = f"/scheduled_events/{uuid}/invitees"
                key = invitee
            path = base + "/" + key
            uris = {ROOT + path, ROOT + "/api/v2" + path}
            items = (await client.request("GET", base, params=params))["collection"]
            if not isinstance(items, list) or len(items) > 20:
                raise ValueError
            matches = [i for i in items if i["uri"] in uris]
            if len(matches) != 1:
                return ToolError(
                    "not_found", "Not present in the first list page"
                ).to_json()
            row = (await client.request("GET", path))["resource"]
            if row["uri"] not in uris:
                raise ValueError
            if invitee is not None:
                if row["event"] != ROOT + "/scheduled_events/" + uuid or row[
                    "status"
                ] not in ("active", "canceled"):
                    raise ValueError
                result = {"status": row["status"]}
            else:
                if (
                    not isinstance(row["name"], str)
                    or len(row["name"]) > 512
                    or type(row["active"]) is not bool
                ):
                    raise ValueError
                result = {"name": row["name"], "active": row["active"]}
            if any(
                type(value) is not type(matches[0].get(k)) or matches[0][k] != value
                for k, value in result.items()
            ):
                raise ValueError
            return dumps(result)
    except ToolError as exc:
        return ToolError(exc.code, "Calendly lookup failed", exc.retryable).to_json()
    except Exception:
        return ToolError("upstream_error", "Unexpected Calendly response").to_json()


def register(mcp):
    @mcp.tool(
        description="Get a meeting type label from the current user's first 20 event types.",
        annotations=READ,
        structured_output=False,
        meta={
            "category": "event_types",
            "tags": ["calendly", "event_types"],
            "requiresExplicitGrant": False,
        },
    )
    async def calendly_get_event_type(uuid: str) -> str:
        return await lookup(uuid)

    @mcp.tool(
        description="Check invitee status in the first 20 visible invitees of one meeting.",
        annotations=READ,
        structured_output=False,
        meta={
            "category": "invitees",
            "tags": ["calendly", "invitees"],
            "requiresExplicitGrant": False,
        },
    )
    async def calendly_get_event_invitee_status(
        event_uuid: str, invitee_uuid: str
    ) -> str:
        return await lookup(event_uuid, invitee_uuid)
