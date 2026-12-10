"""The operations catalog: every GoHighLevel API call the CLI can make by name.

`data/operations.json` describes 648 operations (built from the GHL MCP server
by scripts/build_ops_catalog.py). Each entry says which HTTP method and path to
use and where each argument goes, so `ghl call <name> key=value ...` can run any
of them without a hand-written command.

Nothing in this module touches the network. `build_request()` returns a plain
description of the request; the CLI sends it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

CATALOG = Path(__file__).resolve().parent.parent / "data" / "operations.json"


class OpError(Exception):
    """A problem the person running the command can fix (bad name, bad argument)."""


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, Any] = field(default_factory=dict)
    body: Any = None
    version: str | None = None
    agency: bool = False

    def describe(self) -> dict:
        out = {"method": self.method, "path": self.path}
        if self.query:
            out["query"] = self.query
        if self.body is not None:
            out["body"] = self.body
        if self.version:
            out["version"] = self.version
        if self.agency:
            out["key"] = "agency"
        return out


@lru_cache(maxsize=1)
def load() -> tuple[dict, ...]:
    if not CATALOG.is_file():
        raise OpError(
            f"The operations catalog is missing ({CATALOG}). "
            "Build it with: python3 scripts/build_ops_catalog.py")
    return tuple(json.loads(CATALOG.read_text())["operations"])


def _norm(name: str) -> str:
    name = name.strip().lower().replace("-", "_")
    return name[4:] if name.startswith("ghl_") else name


def group_of(op: dict) -> str:
    """The API area an operation belongs to: the first part of its path."""
    return op["path"].strip("/").split("/")[0]


def find(name: str) -> dict:
    """The operation called `name`. Accepts the CLI name or the MCP tool name."""
    want = _norm(name)
    ops = load()
    for op in ops:
        if op["name"] == want or _norm(op["tool"]) == want:
            return op
    close = [o["name"] for o in ops if want in o["name"]][:8]
    hint = f" Close matches: {', '.join(close)}." if close else ""
    raise OpError(f"No operation called {name!r}.{hint} Try: ghl ops search <word>")


def search(text: str = "", group: str | None = None, kind: str | None = None) -> list[dict]:
    """Operations whose name, title, description or path contains every word."""
    words = text.lower().replace("-", "_").split()
    out = []
    for op in load():
        if group and group_of(op) != group:
            continue
        if kind == "read" and not op["read_only"]:
            continue
        if kind == "write" and op["read_only"]:
            continue
        hay = " ".join((op["name"], op["title"], op["description"], op["path"])).lower()
        if all(w in hay or w.replace("_", " ") in hay for w in words):
            out.append(op)
    return out


def groups() -> dict[str, int]:
    counts: dict[str, int] = {}
    for op in load():
        counts[group_of(op)] = counts.get(group_of(op), 0) + 1
    return dict(sorted(counts.items()))


# ── arguments ────────────────────────────────────────────────────────────

def parse_pairs(pairs: tuple[str, ...] | list[str]) -> dict[str, str]:
    """`key=value` words from the command line. A value may contain `=`."""
    out = {}
    for pair in pairs:
        if "=" not in pair:
            raise OpError(f"Arguments are written key=value. Got {pair!r}.")
        key, value = pair.split("=", 1)
        out[key.strip()] = value
    return out


def read_value(text: str) -> str:
    """`@path` reads the file at that path; anything else is the value itself."""
    if text.startswith("@"):
        path = Path(text[1:]).expanduser()
        if not path.is_file():
            raise OpError(f"No file at {path}.")
        return path.read_text()
    return text


def coerce(op: dict, raw: dict[str, Any]) -> dict[str, Any]:
    """Turn command-line strings into the types the operation declares."""
    known = {p["name"]: p for p in op["params"]}
    unknown = [k for k in raw if k not in known]
    if unknown:
        raise OpError(
            f"{op['name']} has no argument {', '.join(repr(k) for k in unknown)}. "
            f"It takes: {', '.join(known) or 'nothing'}.")
    out = {}
    for key, value in raw.items():
        out[key] = _coerce_one(known[key], value) if isinstance(value, str) else value
    return out


def _coerce_one(param: dict, text: str) -> Any:
    kind, name = param["type"], param["name"]
    text = read_value(text)
    if kind == "string":
        if "enum" in param and text not in param["enum"]:
            raise OpError(f"{name} must be one of: {', '.join(param['enum'])}. Got {text!r}.")
        return text
    if kind == "number":
        try:
            return int(text) if re.fullmatch(r"-?\d+", text.strip()) else float(text)
        except ValueError:
            raise OpError(f"{name} must be a number. Got {text!r}.")
    if kind == "boolean":
        low = text.strip().lower()
        if low in ("true", "1", "yes", "y", "on"):
            return True
        if low in ("false", "0", "no", "n", "off"):
            return False
        raise OpError(f"{name} must be true or false. Got {text!r}.")
    if kind == "array":
        stripped = text.strip()
        if stripped.startswith("["):
            return _json(name, stripped)
        # a plain comma list is the common case: tags=a,b,c
        items = [i.strip() for i in stripped.split(",") if i.strip()]
        if param.get("items") == "number":
            return [_coerce_one({"type": "number", "name": name}, i) for i in items]
        return items
    if kind == "object":
        return _json(name, text)
    # "any": JSON when it parses, the text otherwise
    try:
        return json.loads(text)
    except ValueError:
        return text


def _json(name: str, text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as e:
        raise OpError(f"{name} must be JSON. {e}")


# ── request ──────────────────────────────────────────────────────────────

def build_request(op: dict, args: dict[str, Any], *, location_id: str | None = None,
                  company_id: str | None = None) -> Request:
    """The HTTP request for `op` with `args` (already coerced)."""
    if op.get("manual"):
        raise OpError(
            f"{op['name']} is not described in the catalog ({op.get('why', 'unknown')}). "
            f"Use: ghl api {op.get('method', 'METHOD')} <path>")
    args = dict(args)
    declared = {p["name"] for p in op["params"]}
    # The account the CLI is pointed at fills in the ids every call needs.
    if "locationId" in declared and "locationId" not in args and location_id:
        args["locationId"] = location_id
    if "companyId" in declared and "companyId" not in args and company_id:
        args["companyId"] = company_id
    if "altId" in declared and "altId" not in args and location_id:
        args["altId"] = location_id
        if "altType" in declared and "altType" not in args:
            args["altType"] = "location"

    missing = [p["name"] for p in op["params"] if p["required"] and p["name"] not in args]
    if missing:
        raise OpError(
            f"{op['name']} needs {', '.join(missing)}. See: ghl ops show {op['name']}")

    def fill(match: re.Match) -> str:
        key = match.group(1)
        if key not in args:
            raise OpError(f"{op['name']} needs {key} for its address.")
        return quote(str(args[key]), safe="")

    return Request(
        method=op["method"],
        path=re.sub(r"\{(\w+)\}", fill, op["path"]),
        query=_part(op.get("query"), args) or {},
        body=_part(op.get("body"), args),
        version=op.get("version"),
        agency=op.get("client") == "agency",
    )


def _part(spec: dict | None, args: dict[str, Any]) -> Any:
    """The query or body a spec describes. None when the call sends none."""
    if spec is None:
        return None
    if "value" in spec:
        return args.get(spec["value"])
    out: dict[str, Any] = {}
    if spec.get("all"):
        out.update(args)
    if "rest" in spec:
        out.update({k: v for k, v in args.items() if k not in spec["rest"]})
    for arg, key in spec.get("map", []):
        if arg in args:
            out[key] = args[arg]
    out.update(spec.get("const", {}))
    return out


def summary(op: dict) -> str:
    kind = "read" if op["read_only"] else ("DESTRUCTIVE" if op["destructive"] else "write")
    return f"{op['name']}  [{kind}]  {op['method']} {op['path']}  {op['title']}"
