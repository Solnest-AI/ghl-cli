"""CLI tests for api, ops, call, accounts, ai and kb.

They drive the real click commands. The one network function, api.request, is
replaced with a recorder, so what each command would send is checked exactly.
"""
import json

import pytest

pytest.importorskip("click")

from click.testing import CliRunner  # noqa: E402

from cli_anything.gohighlevel import gohighlevel_cli as cli_mod
from cli_anything.gohighlevel.utils import accounts as accounts_mod
from cli_anything.gohighlevel.utils import ghl_client

LOC = "LOC123"


@pytest.fixture
def sent(monkeypatch, tmp_path):
    """Every request the CLI makes, in order. Answers come from `sent.answers`."""
    calls = []

    class Recorder(list):
        answers = {}

    recorder = Recorder()

    def fake_request(method, path, params=None, data=None, version=None, agency=False):
        call = {"method": method, "path": path, "params": params, "data": data,
                "version": version, "agency": agency}
        recorder.append(call)
        return Recorder.answers.get((method, path), {"ok": True})

    monkeypatch.setattr(ghl_client, "request", fake_request)
    monkeypatch.setenv("GHL_LOCATION_ID", LOC)
    monkeypatch.setenv("GHL_API_KEY", "test-key")
    monkeypatch.delenv("GHL_COMPANY_ID", raising=False)
    monkeypatch.delenv("GHL_ACCOUNT", raising=False)
    accounts = tmp_path / "accounts.json"
    accounts.write_text(json.dumps({"accounts": {
        "main": {"location_id": LOC, "company_id": "CO1"},
        "other": {"location_id": "LOC999", "key": "env:OTHER_KEY"},
        "vault": {"location_id": "LOCVAULT", "key": "op://Vault/Item/credential"},
    }}))
    monkeypatch.setenv("GHL_ACCOUNTS_FILE", str(accounts))
    Recorder.answers = {}
    return recorder


def run(*args):
    return CliRunner().invoke(cli_mod.cli, list(args), obj={})


# ── api ──────────────────────────────────────────────────────────────────

def test_api_get_fills_location_placeholder(sent):
    r = run("--json", "api", "GET", "/knowledge-bases/", "-q", "locationId={locationId}", "-q", "limit=5")
    assert r.exit_code == 0, r.output
    assert sent == [{"method": "GET", "path": "/knowledge-bases/",
                     "params": {"locationId": LOC, "limit": "5"}, "data": None,
                     "version": None, "agency": False}]
    assert json.loads(r.output) == {"ok": True}


def test_api_post_body_version_and_agency(sent):
    r = run("api", "post", "locations/", "-d", '{"name": "X", "loc": "{locationId}"}',
            "--api-version", "v3", "--agency")
    assert r.exit_code == 0, r.output
    assert sent[0]["method"] == "POST" and sent[0]["path"] == "/locations/"
    assert sent[0]["data"] == {"name": "X", "loc": LOC}
    assert sent[0]["version"] == "v3" and sent[0]["agency"] is True


def test_api_refuses_bad_json_and_sends_nothing(sent):
    r = run("api", "POST", "/x", "-d", "{nope")
    assert r.exit_code == 2 and sent == []


# ── ops ──────────────────────────────────────────────────────────────────

def test_ops_search_and_show(sent):
    r = run("ops", "search", "knowledge", "faq")
    assert r.exit_code == 0 and "create_knowledge_base_faq" in r.output
    r = run("ops", "show", "create_conversation_ai_agent")
    assert r.exit_code == 0
    assert "personality  (string, required)" in r.output and "version: v3" in r.output
    assert sent == []


def test_ops_list_json_and_groups(sent):
    r = run("--json", "ops", "list", "--group", "knowledge-bases")
    names = {o["name"] for o in json.loads(r.output)}
    assert "create_knowledge_base" in names and all(
        o["group"] == "knowledge-bases" for o in json.loads(r.output))
    r = run("--json", "ops", "groups")
    assert json.loads(r.output)["contacts"] > 10


def test_ops_show_unknown_exits_2(sent):
    assert run("ops", "show", "no_such_thing").exit_code == 2


# ── call ─────────────────────────────────────────────────────────────────

def test_call_read_fills_location(sent):
    r = run("--json", "call", "get_knowledge_bases")
    assert r.exit_code == 0, r.output
    assert sent[0]["method"] == "GET" and sent[0]["params"] == {"locationId": LOC}


def test_call_coerces_arguments(sent):
    r = run("call", "add_contact_tags", "contactId=c1", "tags=vip,cortex")
    assert r.exit_code == 0, r.output
    assert sent[0]["path"] == "/contacts/c1/tags" and sent[0]["data"] == {"tags": ["vip", "cortex"]}


def test_call_data_object_and_pairs_win(sent):
    r = run("call", "create_knowledge_base", "-d", '{"name": "A", "description": "d"}', "name=B")
    assert r.exit_code == 0, r.output
    assert sent[0]["data"] == {"name": "B", "description": "d", "locationId": LOC}


def test_call_destructive_needs_confirm(sent):
    r = run("call", "delete_knowledge_base", "knowledgeBaseId=kb1")
    assert r.exit_code == 2 and sent == []
    assert "--confirm" in r.output
    r = run("call", "delete_knowledge_base", "knowledgeBaseId=kb1", "--confirm")
    assert r.exit_code == 0 and sent[0]["method"] == "DELETE" and sent[0]["path"] == "/knowledge-bases/kb1"


def test_call_dry_run_sends_nothing(sent):
    r = run("call", "delete_knowledge_base", "knowledgeBaseId=kb1", "--dry-run")
    assert r.exit_code == 0 and sent == []
    assert json.loads(r.output) == {"method": "DELETE", "path": "/knowledge-bases/kb1",
                                    "version": "v3"}


def test_call_missing_or_unknown_argument_exits_2(sent):
    assert run("call", "get_contact").exit_code == 2
    assert run("call", "get_contact", "contactId=c1", "bogus=1").exit_code == 2
    assert run("call", "no_such_operation").exit_code == 2
    assert sent == []


def test_call_agency_operation_uses_company_from_accounts_file(sent):
    r = run("call", "search_locations", "limit=2")
    assert r.exit_code == 0, r.output
    assert sent[0]["agency"] is True
    assert sent[0]["params"]["companyId"] == "CO1"


# ── accounts ─────────────────────────────────────────────────────────────

def test_accounts_list_never_shows_a_key(sent):
    r = run("accounts", "list")
    assert r.exit_code == 0
    assert "main" in r.output and "1Password" in r.output
    assert "op://" not in r.output


def test_account_with_env_key_points_the_call_at_it(sent, monkeypatch):
    monkeypatch.setenv("OTHER_KEY", "other-secret")
    r = run("--account", "other", "call", "get_knowledge_bases")
    assert r.exit_code == 0, r.output
    assert sent[0]["params"] == {"locationId": "LOC999"}
    import os
    assert os.environ["GHL_API_KEY"] == "other-secret"


def test_account_with_1password_key_reruns_under_the_runner(sent, monkeypatch, tmp_path):
    runner = tmp_path / "op-sa"
    runner.write_text("#!/bin/sh\n")
    monkeypatch.setattr(accounts_mod, "DEFAULT_RUNNER", str(runner))
    seen = {}

    def fake_exec(path, argv, env):
        seen.update(path=path, argv=argv, key=env["GHL_API_KEY"],
                    location=env["GHL_LOCATION_ID"], active=env[accounts_mod.ACTIVE_VAR])
        raise SystemExit(0)

    monkeypatch.setattr(accounts_mod.os, "execvpe", fake_exec)
    monkeypatch.setattr(cli_mod.sys, "argv", ["ghl", "--account", "vault", "kb", "list"])
    r = run("--account", "vault", "kb", "list")
    assert r.exit_code == 0 and sent == []
    assert seen["path"] == str(runner)
    assert seen["argv"][1:3] == ["run", "--"]
    assert seen["argv"][-4:] == ["--account", "vault", "kb", "list"]
    assert seen["key"] == "op://Vault/Item/credential"  # a reference, never the secret
    assert seen["location"] == "LOCVAULT" and seen["active"] == "vault"


def test_account_already_under_the_runner_does_not_rerun(sent, monkeypatch):
    monkeypatch.setenv(accounts_mod.ACTIVE_VAR, "vault")
    monkeypatch.setattr(accounts_mod.os, "execvpe",
                        lambda *a: pytest.fail("must not re-run"))
    r = run("--account", "vault", "call", "get_knowledge_bases")
    assert r.exit_code == 0, r.output
    assert sent[0]["params"] == {"locationId": "LOCVAULT"}


def test_unknown_account_exits_2(sent):
    r = run("--account", "nope", "kb", "list")
    assert r.exit_code == 2 and "Known: main, other, vault" in r.output and sent == []


# ── ai agents ────────────────────────────────────────────────────────────

def test_agents_list_sends_no_location(sent):
    r = run("ai", "agents", "list", "--query", "support")
    assert r.exit_code == 0, r.output
    assert sent[0] == {"method": "GET", "path": "/conversation-ai/agents/search",
                       "params": {"query": "support"}, "data": None, "version": "v3", "agency": False}


def test_agents_create_is_off_by_default(sent, tmp_path):
    prompt = tmp_path / "instructions.txt"
    prompt.write_text("Answer from the knowledge base only.")
    r = run("ai", "agents", "create", "--name", "Cortex Support", "--personality", "Plain",
            "--goal", "Answer how-to questions", "--instructions", f"@{prompt}",
            "--channel", "Email", "--kb", "kb1", "--kb", "kb2", "--not-primary")
    assert r.exit_code == 0, r.output
    assert sent[0]["method"] == "POST" and sent[0]["version"] == "v3"
    assert sent[0]["data"] == {
        "name": "Cortex Support", "personality": "Plain", "goal": "Answer how-to questions",
        "instructions": "Answer from the knowledge base only.", "mode": "off",
        "channels": ["Email"], "isPrimary": False, "knowledgeBaseIds": ["kb1", "kb2"]}


def test_agents_update_lays_changes_over_the_current_agent(sent):
    sent.answers[("GET", "/conversation-ai/agents/a1")] = {
        "id": "a1", "name": "Bot", "personality": "P", "goal": "G", "instructions": "I",
        "mode": "off", "sleepEnabled": False, "sleepTime": 2, "sleepTimeUnit": "hours",
        "autoPilotMaxMessages": 75, "actions": [], "createdAt": "x"}
    r = run("ai", "agents", "update", "a1", "--mode", "suggestive", "--max-messages", "20")
    assert r.exit_code == 0, r.output
    assert [c["method"] for c in sent] == ["GET", "PUT"]
    body = sent[1]["data"]
    assert body == {"name": "Bot", "personality": "P", "goal": "G", "instructions": "I",
                    "mode": "suggestive", "autoPilotMaxMessages": 20}
    # GHL refuses a sleep time while sleep is off, and read-only fields are not sent back
    assert "sleepTime" not in body and "actions" not in body and "id" not in body


def test_agents_update_keeps_sleep_time_when_sleep_is_on(sent):
    sent.answers[("GET", "/conversation-ai/agents/a1")] = {
        "name": "Bot", "personality": "P", "goal": "G", "instructions": "I",
        "sleepEnabled": True, "sleepTime": 2, "sleepTimeUnit": "hours"}
    run("ai", "agents", "update", "a1", "--name", "Bot 2")
    assert sent[1]["data"]["sleepTime"] == 2 and sent[1]["data"]["name"] == "Bot 2"


def test_agents_update_with_nothing_to_change_sends_nothing(sent):
    assert run("ai", "agents", "update", "a1").exit_code == 2 and sent == []


def test_agents_delete_needs_confirm(sent):
    assert run("ai", "agents", "delete", "a1").exit_code == 2 and sent == []
    assert run("ai", "agents", "delete", "a1", "--confirm").exit_code == 0
    assert sent[0]["method"] == "DELETE" and sent[0]["path"] == "/conversation-ai/agents/a1"


# ── knowledge bases ──────────────────────────────────────────────────────

def test_kb_create_get_update_delete(sent):
    run("kb", "create", "--name", "Cortex support")
    run("kb", "get", "kb1")
    run("kb", "update", "kb1", "--name", "New name")
    run("kb", "delete", "kb1", "--confirm")
    assert [(c["method"], c["path"]) for c in sent] == [
        ("POST", "/knowledge-bases/"), ("GET", "/knowledge-bases/kb1"),
        ("PUT", "/knowledge-bases/kb1"), ("DELETE", "/knowledge-bases/kb1")]
    assert sent[0]["data"] == {"name": "Cortex support", "locationId": LOC}
    assert sent[2]["data"] == {"name": "New name"}


def test_kb_delete_needs_confirm(sent):
    assert run("kb", "delete", "kb1").exit_code == 2 and sent == []


def test_faqs_add_list_update_delete(sent):
    run("kb", "faqs", "add", "kb1", "--question", "Q?", "--answer", "A.")
    run("kb", "faqs", "list", "kb1")
    run("kb", "faqs", "update", "f1", "--question", "Q2?", "--answer", "A2.")
    run("kb", "faqs", "delete", "f1", "--confirm")
    assert sent[0]["data"] == {"locationId": LOC, "question": "Q?", "answer": "A.",
                               "knowledgeBaseId": "kb1"}
    assert sent[1]["params"] == {"knowledgeBaseId": "kb1", "locationId": LOC}
    assert (sent[2]["path"], sent[2]["data"]) == ("/knowledge-bases/faqs/f1",
                                                  {"question": "Q2?", "answer": "A2."})
    assert (sent[3]["method"], sent[3]["path"]) == ("DELETE", "/knowledge-bases/faqs/f1")


def test_faqs_import_json_and_csv(sent, tmp_path):
    j = tmp_path / "faqs.json"
    j.write_text(json.dumps([{"question": "One?", "answer": "1"}, {"question": "Two?", "answer": "2"}]))
    r = run("kb", "faqs", "import", "kb1", str(j))
    assert r.exit_code == 0 and "Added 2 FAQs." in r.output
    c = tmp_path / "faqs.csv"
    c.write_text("Question,Answer\nThree?,3\n")
    assert run("kb", "faqs", "import", "kb1", str(c)).exit_code == 0
    assert [x["data"]["question"] for x in sent] == ["One?", "Two?", "Three?"]
    assert all(x["data"]["knowledgeBaseId"] == "kb1" for x in sent)


def test_faqs_import_dry_run_and_bad_rows_send_nothing(sent, tmp_path):
    j = tmp_path / "faqs.json"
    j.write_text(json.dumps([{"question": "One?", "answer": "1"}]))
    r = run("kb", "faqs", "import", "kb1", str(j), "--dry-run")
    assert r.exit_code == 0 and "would add: One?" in r.output
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([{"question": "No answer"}]))
    assert run("kb", "faqs", "import", "kb1", str(bad)).exit_code == 2
    assert sent == []


def test_faqs_import_stops_at_the_first_refusal(sent, tmp_path, monkeypatch):
    j = tmp_path / "faqs.json"
    j.write_text(json.dumps([{"question": f"Q{i}?", "answer": "a"} for i in range(3)]))
    count = {"n": 0}

    def flaky(method, path, params=None, data=None, version=None, agency=False):
        count["n"] += 1
        if count["n"] == 2:
            raise RuntimeError("GHL said no")
        return {}

    monkeypatch.setattr(ghl_client, "request", flaky)
    r = run("kb", "faqs", "import", "kb1", str(j))
    assert r.exit_code == 1 and "Added 1 of 3" in r.output
    assert count["n"] == 2


# ── client helper ────────────────────────────────────────────────────────

def test_query_booleans_are_lowercase_and_none_is_dropped():
    assert ghl_client._query({"a": True, "b": False, "c": None, "d": 3}) == {
        "a": "true", "b": "false", "d": 3}


# ── agent email channel and deployment (internal routes) ─────────────────

@pytest.fixture
def internal(monkeypatch, sent):
    """Records calls to the web app's services. `state` is what GET returns."""
    from cli_anything.gohighlevel.utils import ghl_internal_client as ic
    calls = []
    state = {"employee": {"locationId": LOC, "channels": ["Email"], "mode": "off",
                          "emailSettings": {}}, "configs": []}

    def employees(method, path, body=None, token_mgr=None, base=None):
        calls.append((method, path, body))
        if method == "PUT":
            state["employee"].update(body)
        return state["employee"]

    def deployment(method, path, body=None, token_mgr=None):
        calls.append((method, path, body))
        if method == "POST":
            state["configs"].append({"id": "cfg1", **body})
        if method == "PATCH":
            state["configs"][0].update(body)
        return state["configs"]

    monkeypatch.setattr(ic, "ai_employees_request", employees)
    monkeypatch.setattr(ic, "agent_deployment_request", deployment)
    return calls, state


def test_agent_email_needs_experimental(sent, internal):
    r = run("ai", "agents", "email", "a1", "--from-name", "X", "--from-email", "x@y.com")
    assert r.exit_code == 2 and internal[0] == []


def test_agent_email_saves_the_wizard_settings(sent, internal):
    calls, state = internal
    r = run("--experimental", "ai", "agents", "email", "a1", "--from-name", "Cortex Support",
            "--from-email", "support@x.ai", "--greeting", "Hi,", "--signature", "Team", "--wait", "2")
    assert r.exit_code == 0, r.output
    put = [c for c in calls if c[0] == "PUT"][0]
    assert put[1] == "/employees/a1"
    assert put[2]["locationId"] == LOC
    assert put[2]["emailWaitTime"] == 2 and put[2]["emailWaitTimeUnit"] == "minutes"
    assert put[2]["emailSettings"] == {
        "senderDetails": {"fromName": "Cortex Support", "fromEmail": "support@x.ai",
                          "ccEnabled": False, "bccEnabled": False,
                          "ccRecipients": [], "bccRecipients": []},
        "replyBehavior": {"greetingPersonalization": "Hi,", "waitTimeType": "custom",
                          "customWaitTime": 2, "customWaitTimeUnit": "minutes"},
        "emailFormat": "plain_text", "signature": "Team", "templateId": ""}


def test_agent_email_keeps_what_is_already_set(sent, internal):
    calls, state = internal
    run("--experimental", "ai", "agents", "email", "a1", "--from-name", "A", "--from-email", "a@x.ai",
        "--signature", "Sig")
    r = run("--experimental", "ai", "agents", "email", "a1", "--greeting", "Hello,")
    assert r.exit_code == 0, r.output
    saved = state["employee"]["emailSettings"]
    assert saved["senderDetails"]["fromEmail"] == "a@x.ai" and saved["signature"] == "Sig"
    assert saved["replyBehavior"]["greetingPersonalization"] == "Hello,"


def test_agent_email_first_time_needs_a_sender(sent, internal):
    r = run("--experimental", "ai", "agents", "email", "a1", "--greeting", "Hi,")
    assert r.exit_code == 2 and not [c for c in internal[0] if c[0] == "PUT"]


def test_agent_email_show_and_dry_run_change_nothing(sent, internal):
    calls, _ = internal
    assert run("--experimental", "ai", "agents", "email", "a1").exit_code == 0
    assert run("--experimental", "ai", "agents", "email", "a1", "--from-name", "A",
               "--from-email", "a@x.ai", "--dry-run").exit_code == 0
    assert not [c for c in calls if c[0] == "PUT"]


def test_agent_deploy_creates_then_toggles(sent, internal):
    calls, state = internal
    r = run("--experimental", "ai", "agents", "deploy", "a1", "--channel", "Email")
    assert r.exit_code == 0, r.output
    post = [c for c in calls if c[0] == "POST"][0]
    assert post[1] == "/routing-config/configs"
    assert post[2] == {"locationId": LOC, "channel": "Email", "providerId": "Email", "enabled": True,
                       "agentId": "a1", "agentProductType": "conversation_ai",
                       "allIdentifiers": True, "specificIdentifiers": [],
                       "includeTags": [], "includeTagsOperator": "AND",
                       "excludeTags": [], "excludeTagsOperator": "AND"}
    r = run("--experimental", "ai", "agents", "deploy", "a1", "--channel", "Email", "--off")
    assert r.exit_code == 0
    assert [c for c in calls if c[0] == "PATCH"][0][1:] == ("/routing-config/configs/cfg1", {"enabled": False})
    assert len([c for c in calls if c[0] == "POST"]) == 1


def test_agent_deploy_list_and_off_on_nothing_send_no_writes(sent, internal):
    calls, _ = internal
    assert run("--experimental", "ai", "agents", "deploy", "a1").exit_code == 0
    assert run("--experimental", "ai", "agents", "deploy", "a1", "--channel", "SMS", "--off").exit_code == 0
    assert all(c[0] == "GET" for c in calls)
    assert run("ai", "agents", "deploy", "a1", "--channel", "Email").exit_code == 2
