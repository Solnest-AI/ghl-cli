"""The operations catalog and the request builder. No network.

The catalog is data: these tests check the data is usable (every argument an
operation routes somewhere is one it declares) and that each routing shape the
builder knows produces the request the MCP server would have sent.
"""
import json
import re

import pytest

from cli_anything.gohighlevel.utils import ops

LOC = "LOC123"


def op(**over):
    base = {
        "name": "thing", "tool": "ghl_thing", "title": "Thing", "description": "",
        "read_only": False, "destructive": False, "method": "POST", "path": "/things/",
        "client": "location", "version": None, "query": None, "body": None,
        "params": [],
    }
    base.update(over)
    return base


def p(name, kind="string", required=False, **extra):
    return {"name": name, "type": kind, "required": required, **extra}


# ── the shipped catalog ──────────────────────────────────────────────────

def test_catalog_loads_and_every_operation_is_described():
    catalog = ops.load()
    assert len(catalog) >= 600
    assert [o["name"] for o in catalog if o.get("manual")] == []


def test_catalog_names_are_unique():
    names = [o["name"] for o in ops.load()]
    assert len(names) == len(set(names))


def test_every_routed_argument_is_declared():
    for o in ops.load():
        declared = {x["name"] for x in o["params"]}
        for var in re.findall(r"\{(\w+)\}", o["path"]):
            assert var in declared, (o["name"], var)
        for part in ("query", "body"):
            spec = o.get(part) or {}
            for arg, _key in spec.get("map", []):
                assert arg in declared, (o["name"], part, arg)
            if "value" in spec:
                assert spec["value"] in declared, (o["name"], part)


def test_no_operation_has_a_bare_generic_name():
    names = {o["name"] for o in ops.load()}
    assert not names & {"list", "create", "update", "delete", "delete_v3"}


def test_conversation_ai_matches_the_official_reference():
    search = ops.find("search_conversation_ai_agents")
    assert search["version"] == "v3"
    assert "locationId" not in {x["name"] for x in search["params"]}
    create = ops.find("create_conversation_ai_agent")
    required = {x["name"] for x in create["params"] if x["required"]}
    assert required == {"name", "personality", "goal", "instructions"}


# ── finding operations ───────────────────────────────────────────────────

def test_find_accepts_cli_name_tool_name_and_dashes():
    a = ops.find("get_contact")
    assert ops.find("ghl_get_contact") is a
    assert ops.find("get-contact") is a


def test_find_accepts_the_old_tool_name_of_a_renamed_operation():
    assert ops.find("ghl_delete_v3")["name"] == "delete_knowledge_base_faq"


def test_find_unknown_suggests_close_names():
    with pytest.raises(ops.OpError) as e:
        ops.find("knowledge")
    assert "create_knowledge_base" in str(e.value)


def test_search_needs_every_word_and_filters_by_kind():
    found = ops.search("knowledge base faq")
    assert {o["name"] for o in found} >= {"create_knowledge_base_faq", "list_knowledge_base_faqs"}
    assert all(o["read_only"] for o in ops.search("contact", kind="read"))
    assert not any(o["read_only"] for o in ops.search("contact", kind="write"))


def test_groups_cover_every_operation():
    assert sum(ops.groups().values()) == len(ops.load())


# ── arguments ────────────────────────────────────────────────────────────

def test_parse_pairs_keeps_equals_signs_in_values():
    assert ops.parse_pairs(["q=a=b", "x=1"]) == {"q": "a=b", "x": "1"}


def test_parse_pairs_refuses_a_bare_word():
    with pytest.raises(ops.OpError):
        ops.parse_pairs(["oops"])


def test_coerce_types():
    o = op(params=[p("n", "number"), p("f", "number"), p("b", "boolean"),
                   p("tags", "array"), p("ids", "array", items="number"),
                   p("obj", "object"), p("s")])
    got = ops.coerce(o, {"n": "5", "f": "1.5", "b": "yes", "tags": "a, b,c",
                         "ids": "1,2", "obj": '{"k": 1}', "s": "007"})
    assert got == {"n": 5, "f": 1.5, "b": True, "tags": ["a", "b", "c"],
                   "ids": [1, 2], "obj": {"k": 1}, "s": "007"}


def test_coerce_array_takes_json_too():
    o = op(params=[p("stages", "array")])
    assert ops.coerce(o, {"stages": '[{"name": "New"}]'}) == {"stages": [{"name": "New"}]}


def test_coerce_leaves_already_typed_values_alone():
    o = op(params=[p("tags", "array")])
    assert ops.coerce(o, {"tags": ["a"]}) == {"tags": ["a"]}


@pytest.mark.parametrize("raw", [{"n": "five"}, {"b": "maybe"}, {"obj": "{bad"},
                                 {"mode": "loud"}, {"nope": "1"}])
def test_coerce_refuses_bad_values(raw):
    o = op(params=[p("n", "number"), p("b", "boolean"), p("obj", "object"),
                   p("mode", enum=["off", "on"])])
    with pytest.raises(ops.OpError):
        ops.coerce(o, raw)


def test_value_can_come_from_a_file(tmp_path):
    f = tmp_path / "answer.txt"
    f.write_text("from a file")
    o = op(params=[p("answer")])
    assert ops.coerce(o, {"answer": f"@{f}"}) == {"answer": "from a file"}
    with pytest.raises(ops.OpError):
        ops.coerce(o, {"answer": f"@{tmp_path / 'missing.txt'}"})


# ── building the request ─────────────────────────────────────────────────

def test_all_sends_every_argument_as_query():
    o = op(method="GET", path="/x", query={"all": True},
           params=[p("locationId", required=True), p("limit", "number")])
    req = ops.build_request(o, {"limit": 3}, location_id=LOC)
    assert (req.method, req.path, req.query, req.body) == ("GET", "/x", {"locationId": LOC, "limit": 3}, None)


def test_rest_leaves_the_path_arguments_out_of_the_body():
    o = op(method="PUT", path="/agents/{agentId}", body={"rest": ["agentId"]},
           params=[p("agentId", required=True), p("name")])
    req = ops.build_request(o, {"agentId": "a 1", "name": "N"})
    assert req.path == "/agents/a%201"
    assert req.body == {"name": "N"}


def test_map_renames_keys_and_skips_what_was_not_given():
    o = op(method="GET", path="/x", query={"map": [["startAfter", "start-after"], ["limit", "limit"]]},
           params=[p("startAfter"), p("limit", "number")])
    assert ops.build_request(o, {"startAfter": "z"}).query == {"start-after": "z"}


def test_const_and_value_bodies():
    send = op(path="/invoices/{id}/send", body={"map": [], "const": {"action": "send"}},
              params=[p("id", required=True)])
    assert ops.build_request(send, {"id": "i1"}).body == {"action": "send"}
    raw = op(path="/oauth/token", body={"value": "body"}, params=[p("body", "object", True)])
    assert ops.build_request(raw, {"body": {"a": 1}}).body == {"a": 1}


def test_body_stays_none_when_the_call_sends_none():
    o = op(method="DELETE", path="/x/{id}", params=[p("id", required=True)])
    assert ops.build_request(o, {"id": "1"}).body is None


def test_account_ids_are_filled_in_but_never_override():
    o = op(method="GET", path="/x", query={"all": True},
           params=[p("locationId", required=True), p("companyId"), p("altId"), p("altType")])
    req = ops.build_request(o, {}, location_id=LOC, company_id="CO")
    assert req.query == {"locationId": LOC, "companyId": "CO", "altId": LOC, "altType": "location"}
    req = ops.build_request(o, {"locationId": "MINE"}, location_id=LOC)
    assert req.query["locationId"] == "MINE"


def test_missing_required_argument_is_named():
    o = op(path="/x/{id}", params=[p("id", required=True), p("name", required=True)])
    with pytest.raises(ops.OpError) as e:
        ops.build_request(o, {"id": "1"})
    assert "name" in str(e.value)


def test_agency_and_version_are_carried():
    o = op(method="GET", path="/locations/search", client="agency", version="v3")
    req = ops.build_request(o, {})
    assert req.agency is True and req.version == "v3"
    assert req.describe() == {"method": "GET", "path": "/locations/search",
                              "version": "v3", "key": "agency"}


def test_manual_operation_is_refused():
    with pytest.raises(ops.OpError):
        ops.build_request(op(manual=True, why="odd"), {})


def test_real_operation_add_contact_tags():
    o = ops.find("add_contact_tags")
    req = ops.build_request(o, ops.coerce(o, {"contactId": "c1", "tags": "vip,cortex"}))
    assert (req.method, req.path, req.body) == ("POST", "/contacts/c1/tags", {"tags": ["vip", "cortex"]})


def test_real_operation_remove_contact_tags_sends_a_delete_body():
    o = ops.find("remove_contact_tags")
    req = ops.build_request(o, {"contactId": "c1", "tags": ["vip"]})
    assert (req.method, req.body) == ("DELETE", {"tags": ["vip"]})


def test_catalog_file_is_valid_json_with_a_source():
    data = json.loads(ops.CATALOG.read_text())
    assert data["source"] and isinstance(data["operations"], list)
