"""Rules for the generated tools: pages stay at 50 rows, a cut answer says how to read on, collections without
upstream paging get a local limit/offset, and steering parameters (sort) may not name a withheld field."""
import json
import re

from .generated import DROP_PATTERN, error_envelope, render

MAX_PAGE = 50
_STEERING = frozenset(("sort", "fields", "include", "exclude", "filter"))
_TOKEN_SPLIT = re.compile(r"[^A-Za-z0-9_]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _names_withheld(text) -> str | None:
    for word in _TOKEN_SPLIT.split(str(text)):
        for cand in {word, _CAMEL.sub("_", word)}:
            if cand and DROP_PATTERN.search(cand.lower()):
                return word
    return None


def _scan(value):
    if isinstance(value, dict):
        for k, v in value.items():
            hit = _names_withheld(k) or _scan(v)
            if hit:
                return hit
        return None
    if isinstance(value, (list, tuple)):
        return next((h for h in map(_scan, value) if h), None)
    return _names_withheld(value) if isinstance(value, str) else None


async def guard(op, kw, client):
    """Refuse a page size above the limit, a steering value naming withheld data, or a bad limit/offset, before anything is sent."""
    for name in ("count", "limit"):
        size = kw.get(name)
        if isinstance(size, int) and not isinstance(size, bool) and (size > MAX_PAGE or (size < 1 and name == "limit")):
            return error_envelope("invalid_argument", f"{name} must be between 1 and {MAX_PAGE}; read the next page with page_token or offset.")
    off = kw.get("offset")
    if isinstance(off, int) and not isinstance(off, bool) and off < 0:
        return error_envelope("invalid_argument", "offset must be 0 or more.")
    for p in op["params"]:
        if p["wire"].split("[")[0].lower() in _STEERING and kw.get(p["py"]) is not None:
            hit = _scan(kw[p["py"]])
            if hit:
                return error_envelope("invalid_argument", f"{p['wire']} may not name '{hit}': that field is not available through this tool.")
    return None


def shape(op, kw, data):
    """Render like the default; say how to read the rest when rows were cut."""
    local = any(p.get("local") for p in op["params"])
    if local and isinstance(data, dict) and isinstance(data.get("collection"), list):
        rows = data["collection"]
        off, lim = kw.get("offset") or 0, kw.get("limit") or MAX_PAGE
        part = rows[off:off + lim]
        out = {"collection": part, "total": len(rows)}
        if off + lim < len(rows):
            out["next_page"] = f"{len(rows) - off - lim} more rows. Repeat the call with offset={off + lim}."
        return render(out)
    text = render(data)
    try:
        body = json.loads(text)
    except ValueError:
        return text
    if isinstance(body, dict) and body.get("truncated") is True and "partial" in body:
        return json.dumps({"next_page": "The answer was cut. Ask for a smaller count, or narrow it with the filters this tool offers (dates, uris).",
                           "result": body}, ensure_ascii=False, separators=(",", ":"))
    page = data.get("pagination") if isinstance(data, dict) else None
    nxt = page.get("next_page_token") if isinstance(page, dict) else None
    cut = isinstance(body, dict) and any(isinstance(v, list) and any(isinstance(x, dict) and "_truncated" in x for x in v) for v in body.values())
    notes = []
    if nxt:
        if isinstance(body, dict):
            body.setdefault("next_page_token", nxt)
        notes.append("More rows exist. Repeat the call with page_token set to next_page_token.")
    if cut:
        notes.append(f"Rows were cut. Ask for count={MAX_PAGE} or less, then continue with page_token.")
    if not notes:
        return text
    return json.dumps({"next_page": " ".join(notes), "result": body}, ensure_ascii=False, separators=(",", ":"))
