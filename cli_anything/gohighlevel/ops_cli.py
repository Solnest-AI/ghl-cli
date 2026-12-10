"""Commands that give the CLI the whole GHL API.

  ghl api METHOD PATH          any endpoint, exactly as written
  ghl ops list|search|show     the catalog of 648 named operations
  ghl call NAME key=value ...  run one of them
  ghl accounts list            the named sub-accounts (--account NAME)
  ghl ai agents ...            Conversation AI agents
  ghl kb ...                   knowledge bases and their FAQs

Registered onto the main `cli` group by gohighlevel_cli at import time.
"""
from __future__ import annotations

import csv
import io
import json
import os
import sys
from pathlib import Path

import click

from cli_anything.gohighlevel.utils import accounts as accounts_mod
from cli_anything.gohighlevel.utils import ghl_client as api
from cli_anything.gohighlevel.utils import ops

NEEDS_CONFIRM = 2


def register(cli, _output, _handle_error, _loc):
    """Attach the commands. The helpers come from the main CLI module."""

    def fail(message: str, code: int = NEEDS_CONFIRM):
        click.echo(f"Error: {message}", err=True)
        sys.exit(code)

    def company(ctx) -> str | None:
        """The agency id: GHL_COMPANY_ID, else the one accounts.json lists for this sub-account."""
        if os.environ.get("GHL_COMPANY_ID"):
            return os.environ["GHL_COMPANY_ID"]
        try:
            for account in accounts_mod.load().get("accounts", {}).values():
                if account.get("location_id") == _loc(ctx) and account.get("company_id"):
                    return account["company_id"]
        except accounts_mod.AccountError:
            pass
        return None

    def send(ctx, req: ops.Request):
        try:
            return api.request(req.method, req.path, params=req.query or None,
                               data=req.body, version=req.version, agency=req.agency)
        except Exception as e:  # noqa: BLE001 - reported the same way as every command
            _handle_error(e)

    def run_op(ctx, name: str, args: dict, *, confirm: bool = False,
               dry_run: bool = False, label: str = ""):
        """Run one catalog operation and print the answer."""
        try:
            op = ops.find(name)
            req = ops.build_request(op, ops.coerce(op, args), location_id=_loc(ctx),
                                    company_id=company(ctx))
        except ops.OpError as e:
            fail(str(e))
        if dry_run:
            click.echo(json.dumps(req.describe(), indent=2, default=str))
            return None
        if op["destructive"] and not confirm:
            fail(f"{op['name']} is destructive ({op['method']} {req.path}). "
                 "Nothing was sent. Run it again with --confirm.")
        data = send(ctx, req)
        _output(ctx, data, label or op["title"])
        return data

    def given(**values) -> dict:
        """The options a person actually passed."""
        return {k: v for k, v in values.items() if v is not None and v != ()}

    # ── raw passthrough ──────────────────────────────────────────────────

    @cli.command("api", context_settings={"ignore_unknown_options": True})
    @click.argument("method", type=click.Choice(
        ["GET", "POST", "PUT", "PATCH", "DELETE"], case_sensitive=False))
    @click.argument("path")
    @click.option("-q", "--query", "query", multiple=True, help="Query value, key=value. Repeatable.")
    @click.option("-d", "--data", "data", default=None, help="JSON body, or @file.json.")
    @click.option("--api-version", default=None, help="Version header, e.g. v3 or 2021-04-15.")
    @click.option("--agency", is_flag=True, help="Use the agency key instead of the sub-account key.")
    @click.option("--no-location", is_flag=True,
                  help="Do not replace {locationId} or add it to anything.")
    @click.pass_context
    def api_cmd(ctx, method, path, query, data, api_version, agency, no_location):
        """Call any GHL API endpoint.

        \b
        ghl api GET /knowledge-bases/ -q locationId={locationId}
        ghl api GET /conversation-ai/agents/search --api-version v3
        ghl api POST /contacts/ -d '{"email":"a@b.com","locationId":"{locationId}"}'

        {locationId} and {companyId} in the path, query or body are replaced with
        the current account's ids. Nothing is confirmed or checked: this sends
        exactly what you write.
        """
        try:
            params = ops.parse_pairs(query)
            body = json.loads(ops.read_value(data)) if data is not None else None
        except ops.OpError as e:
            fail(str(e))
        except ValueError as e:
            fail(f"--data must be JSON. {e}")

        def swap(value):
            if no_location or not isinstance(value, str):
                return value
            value = value.replace("{locationId}", _loc(ctx))
            return value.replace("{companyId}", company(ctx) or "{companyId}")

        def deep(value):
            if isinstance(value, dict):
                return {k: deep(v) for k, v in value.items()}
            if isinstance(value, list):
                return [deep(v) for v in value]
            return swap(value)

        if not path.startswith("/"):
            path = "/" + path
        req = ops.Request(method=method.upper(), path=swap(path),
                          query={k: swap(v) for k, v in params.items()},
                          body=deep(body), version=api_version, agency=agency)
        _output(ctx, send(ctx, req), f"{req.method} {req.path}")

    # ── catalog ──────────────────────────────────────────────────────────

    @cli.group("ops")
    def ops_group():
        """Browse every API operation the CLI can run by name."""

    def print_ops(ctx, found):
        if ctx.obj.get("json"):
            click.echo(json.dumps([
                {"name": o["name"], "group": ops.group_of(o), "method": o["method"],
                 "path": o["path"], "read_only": o["read_only"],
                 "destructive": o["destructive"], "title": o["title"]} for o in found],
                indent=2))
            return
        for op in found:
            click.echo(ops.summary(op))
        click.echo(f"\n{len(found)} operations. Details: ghl ops show <name>")

    @ops_group.command("list")
    @click.option("--group", default=None, help="Only one API area, e.g. contacts.")
    @click.option("--reads", "kind", flag_value="read", help="Only operations that read.")
    @click.option("--writes", "kind", flag_value="write", help="Only operations that change something.")
    @click.pass_context
    def ops_list(ctx, group, kind):
        """List operations."""
        try:
            print_ops(ctx, ops.search("", group=group, kind=kind))
        except ops.OpError as e:
            fail(str(e))

    @ops_group.command("search")
    @click.argument("words", nargs=-1, required=True)
    @click.option("--group", default=None, help="Only one API area.")
    @click.pass_context
    def ops_search(ctx, words, group):
        """Find operations by words in their name, title or path."""
        try:
            print_ops(ctx, ops.search(" ".join(words), group=group))
        except ops.OpError as e:
            fail(str(e))

    @ops_group.command("groups")
    @click.pass_context
    def ops_groups(ctx):
        """List the API areas and how many operations each has."""
        try:
            counts = ops.groups()
        except ops.OpError as e:
            fail(str(e))
        if ctx.obj.get("json"):
            click.echo(json.dumps(counts, indent=2))
            return
        for name, count in counts.items():
            click.echo(f"{count:4d}  {name}")
        click.echo(f"\n{sum(counts.values())} operations in {len(counts)} areas.")

    @ops_group.command("show")
    @click.argument("name")
    @click.pass_context
    def ops_show(ctx, name):
        """Show one operation: what it calls and the arguments it takes."""
        try:
            op = ops.find(name)
        except ops.OpError as e:
            fail(str(e))
        if ctx.obj.get("json"):
            click.echo(json.dumps(op, indent=2))
            return
        click.echo(ops.summary(op))
        if op["description"] and op["description"] != op["title"]:
            click.echo(op["description"])
        click.echo(f"key: {'agency' if op.get('client') == 'agency' else 'sub-account'}"
                   f"   version: {op.get('version') or 'default'}   MCP tool: {op['tool']}")
        click.echo("\nArguments (key=value):")
        for p in op["params"]:
            need = "required" if p["required"] else "optional"
            extra = f" one of {', '.join(p['enum'])}" if p.get("enum") else ""
            click.echo(f"  {p['name']}  ({p['type']}, {need}){extra}"
                       + (f"  {p['description']}" if p.get("description") else ""))
        if not op["params"]:
            click.echo("  none")
        click.echo("\nlocationId, companyId and altId are filled in from the current account "
                   "when you leave them out.")

    @cli.command("call", context_settings={"ignore_unknown_options": True})
    @click.argument("name")
    @click.argument("pairs", nargs=-1)
    @click.option("-d", "--data", default=None,
                  help="Arguments as one JSON object, or @file.json. key=value words win.")
    @click.option("--confirm", is_flag=True, help="Required for a destructive operation.")
    @click.option("--dry-run", is_flag=True, help="Print the request and send nothing.")
    @click.pass_context
    def call_cmd(ctx, name, pairs, data, confirm, dry_run):
        """Run any catalog operation: ghl call NAME key=value ...

        \b
        ghl call get_contact contactId=abc123
        ghl call add_contact_tags contactId=abc123 tags=vip,cortex
        ghl call create_knowledge_base name="Cortex support" --dry-run

        A value starting with @ is read from that file. Arrays take a comma list
        or JSON; objects take JSON.
        """
        try:
            args = {}
            if data is not None:
                loaded = json.loads(ops.read_value(data))
                if not isinstance(loaded, dict):
                    raise ops.OpError("--data must be a JSON object.")
                args.update(loaded)
            args.update(ops.parse_pairs(pairs))
        except ops.OpError as e:
            fail(str(e))
        except ValueError as e:
            fail(f"--data must be JSON. {e}")
        run_op(ctx, name, args, confirm=confirm, dry_run=dry_run)

    # ── accounts ─────────────────────────────────────────────────────────

    @cli.group("accounts")
    def accounts_group():
        """The named sub-accounts `--account NAME` can point at."""

    @accounts_group.command("list")
    @click.pass_context
    def accounts_list(ctx):
        """List named sub-accounts. Keys are never shown, only where they live."""
        try:
            data = accounts_mod.load()
        except accounts_mod.AccountError as e:
            fail(str(e))
        rows = [{"name": name, "location_id": a.get("location_id"),
                 "key": ("1Password" if str(a.get("key", "")).startswith("op://")
                         else a.get("key") or ".env"),
                 "note": a.get("note", "")}
                for name, a in sorted(data.get("accounts", {}).items())]
        if ctx.obj.get("json"):
            click.echo(json.dumps(rows, indent=2))
            return
        for row in rows:
            click.echo(f"{row['name']:14s} {row['location_id']}  key: {row['key']}  {row['note']}")
        click.echo(f"\nFile: {accounts_mod.accounts_file()}")

    # ── Conversation AI ──────────────────────────────────────────────────

    @cli.group("ai")
    def ai_group():
        """Conversation AI: the agents that answer messages."""

    @ai_group.group("agents")
    def agents_group():
        """Create, read, change and delete Conversation AI agents."""

    def agent_options(fn):
        for option in reversed([
            click.option("--business-name", default=None),
            click.option("--mode", type=click.Choice(["off", "suggestive", "auto-pilot"]), default=None,
                         help="off: silent. suggestive: drafts for a person. auto-pilot: sends itself."),
            click.option("--channel", "channels", multiple=True,
                         type=click.Choice(["IG", "FB", "SMS", "WebChat", "WhatsApp", "Live_Chat", "Email"]),
                         help="Repeat for each channel."),
            click.option("--primary/--not-primary", "is_primary", default=None,
                         help="The primary agent answers general inbound messages."),
            click.option("--kb", "kb_ids", multiple=True, help="Knowledge base id. Repeatable."),
            click.option("--wait-time", type=int, default=None),
            click.option("--wait-unit", type=click.Choice(["minutes", "seconds"]), default=None),
            click.option("--max-messages", type=int, default=None, help="1 to 100."),
            click.option("--sleep-on-manual/--no-sleep-on-manual", default=None,
                         help="Go quiet when a person replies."),
            click.option("--full-prompt", default=None, help="Whole prompt, or @file."),
            click.option("-d", "--data", default=None, help="More fields as JSON, or @file.json."),
            click.option("--dry-run", is_flag=True, help="Print the request and send nothing."),
        ]):
            fn = option(fn)
        return fn

    def agent_args(data, **opts) -> dict:
        args = {}
        if data is not None:
            try:
                args.update(json.loads(ops.read_value(data)))
            except (ValueError, ops.OpError) as e:
                fail(f"--data must be JSON. {e}")
        args.update(given(
            name=opts.get("name"), personality=opts.get("personality"), goal=opts.get("goal"),
            instructions=opts.get("instructions"), businessName=opts.get("business_name"),
            mode=opts.get("mode"), channels=list(opts.get("channels") or ()) or None,
            isPrimary=opts.get("is_primary"), knowledgeBaseIds=list(opts.get("kb_ids") or ()) or None,
            waitTime=opts.get("wait_time"), waitTimeUnit=opts.get("wait_unit"),
            autoPilotMaxMessages=opts.get("max_messages"),
            sleepOnManualMessage=opts.get("sleep_on_manual"), fullPrompt=opts.get("full_prompt")))
        for key in ("personality", "goal", "instructions", "fullPrompt"):
            if isinstance(args.get(key), str):
                try:
                    args[key] = ops.read_value(args[key])
                except ops.OpError as e:
                    fail(str(e))
        return args

    @agents_group.command("list")
    @click.option("--query", default=None, help="Search on the agent name (lowercase).")
    @click.option("--limit", type=int, default=None)
    @click.pass_context
    def agents_list(ctx, query, limit):
        """List Conversation AI agents in this sub-account."""
        run_op(ctx, "search_conversation_ai_agents", given(query=query, limit=limit),
               label="Conversation AI agents")

    @agents_group.command("get")
    @click.argument("agent_id")
    @click.pass_context
    def agents_get(ctx, agent_id):
        """Show one agent's full configuration."""
        run_op(ctx, "get_conversation_ai_agent", {"agentId": agent_id})

    @agents_group.command("create")
    @click.option("--name", required=True)
    @click.option("--personality", required=True, help="Text, or @file.")
    @click.option("--goal", required=True, help="Text, or @file.")
    @click.option("--instructions", required=True, help="Text, or @file.")
    @agent_options
    @click.pass_context
    def agents_create(ctx, data, dry_run, **opts):
        """Create an agent. It is created switched off unless --mode says otherwise."""
        args = agent_args(data, **opts)
        args.setdefault("mode", "off")
        run_op(ctx, "create_conversation_ai_agent", args, dry_run=dry_run, label="Agent created")

    @agents_group.command("update")
    @click.argument("agent_id")
    @click.option("--name", default=None)
    @click.option("--personality", default=None, help="Text, or @file.")
    @click.option("--goal", default=None, help="Text, or @file.")
    @click.option("--instructions", default=None, help="Text, or @file.")
    @agent_options
    @click.pass_context
    def agents_update(ctx, agent_id, data, dry_run, **opts):
        """Change an agent. Pass only the fields you want changed.

        GHL replaces the whole agent on an update (it refuses one without
        personality and instructions), so the current agent is read first and
        your changes are laid over it.
        """
        changes = agent_args(data, **opts)
        if not changes:
            fail("Nothing to change. Pass at least one field.")
        try:
            update_op = ops.find("update_conversation_ai_agent")
            get_req = ops.build_request(ops.find("get_conversation_ai_agent"),
                                        {"agentId": agent_id})
        except ops.OpError as e:
            fail(str(e))
        current = send(ctx, get_req) or {}
        writable = [p["name"] for p in update_op["params"] if p["name"] != "agentId"]
        args = {k: current[k] for k in writable if current.get(k) is not None}
        if not current.get("sleepEnabled"):
            # GHL returns a sleep time on every agent but refuses it back
            # while sleep is off.
            args.pop("sleepTime", None)
            args.pop("sleepTimeUnit", None)
        args.update(changes)
        args["agentId"] = agent_id
        run_op(ctx, "update_conversation_ai_agent", args, dry_run=dry_run, label="Agent updated")

    @agents_group.command("delete")
    @click.argument("agent_id")
    @click.option("--confirm", is_flag=True, help="Required. Deleting an agent cannot be undone.")
    @click.pass_context
    def agents_delete(ctx, agent_id, confirm):
        """Delete an agent permanently."""
        run_op(ctx, "delete_conversation_ai_agent", {"agentId": agent_id}, confirm=confirm,
               label="Agent deleted")

    @agents_group.command("email")
    @click.argument("agent_id")
    @click.option("--from-name", default=None, help="Sender name customers see.")
    @click.option("--from-email", default=None, help="Address replies are sent from.")
    @click.option("--greeting", default=None, help='Opening line, e.g. "Hi {{contact.first_name}},"')
    @click.option("--signature", default=None, help="Sign-off text, or @file.")
    @click.option("--wait", type=int, default=None, help="Wait this long before replying to an email.")
    @click.option("--wait-unit", type=click.Choice(["seconds", "minutes", "hours"]), default="minutes")
    @click.option("--cc", multiple=True, help="Copy this address on every reply. Repeatable.")
    @click.option("--bcc", multiple=True, help="Blind-copy this address on every reply. Repeatable.")
    @click.option("--dry-run", is_flag=True, help="Print what would be saved and send nothing.")
    @click.pass_context
    def agents_email(ctx, agent_id, from_name, from_email, greeting, signature, wait,
                     wait_unit, cc, bcc, dry_run):
        """Show or set an agent's email channel (sender, greeting, signature, wait).

        With no options it shows the current settings. The public API cannot set
        these, so this uses the web app's own route and needs --experimental and
        the Firebase session (ghl --experimental workflows auth-check).
        """
        if not ctx.obj.get("experimental"):
            fail("This uses GHL's internal route. Run it as: ghl --experimental ai agents email ...")
        from cli_anything.gohighlevel.utils import ghl_internal_client as internal
        try:
            current = internal.ai_employees_request("GET", f"/employees/{agent_id}")
        except RuntimeError as e:
            fail(str(e), 1)
        setting = any(v not in (None, ()) for v in (from_name, from_email, greeting, signature, wait)) or cc or bcc
        if not setting:
            _output(ctx, {"emailSettings": current.get("emailSettings") or {},
                          "emailWaitTime": current.get("emailWaitTime"),
                          "emailWaitTimeUnit": current.get("emailWaitTimeUnit"),
                          "channels": current.get("channels"), "mode": current.get("mode")},
                    "Email channel")
            return
        old = current.get("emailSettings") or {}
        sender, reply = old.get("senderDetails") or {}, old.get("replyBehavior") or {}
        name = from_name if from_name is not None else sender.get("fromName")
        address = from_email if from_email is not None else sender.get("fromEmail")
        if not name or not address:
            fail("An email channel needs --from-name and --from-email the first time.")
        try:
            sig = ops.read_value(signature) if signature is not None else old.get("signature", "")
        except ops.OpError as e:
            fail(str(e))
        keep_wait = reply.get("customWaitTime") if reply.get("waitTimeType") == "custom" else None
        settings = internal.email_settings(
            name, address,
            greeting=greeting if greeting is not None else reply.get("greetingPersonalization", ""),
            signature=sig,
            wait=wait if wait is not None else keep_wait,
            wait_unit=wait_unit if wait is not None else reply.get("customWaitTimeUnit", "minutes"),
            cc=list(cc) or sender.get("ccRecipients"), bcc=list(bcc) or sender.get("bccRecipients"))
        body = {"locationId": current.get("locationId") or _loc(ctx), "emailSettings": settings}
        if settings["replyBehavior"]["waitTimeType"] == "custom":
            body["emailWaitTime"] = settings["replyBehavior"]["customWaitTime"]
            body["emailWaitTimeUnit"] = settings["replyBehavior"]["customWaitTimeUnit"]
        if dry_run:
            click.echo(json.dumps(body, indent=2))
            return
        try:
            internal.ai_employees_request("PUT", f"/employees/{agent_id}", body)
            saved = internal.ai_employees_request("GET", f"/employees/{agent_id}")
        except RuntimeError as e:
            fail(str(e), 1)
        if (saved.get("emailSettings") or {}).get("senderDetails", {}).get("fromEmail") != address:
            fail("GHL accepted the save but the agent does not show the new sender. Nothing is confirmed.", 1)
        _output(ctx, {"emailSettings": saved.get("emailSettings"),
                      "emailWaitTime": saved.get("emailWaitTime"),
                      "emailWaitTimeUnit": saved.get("emailWaitTimeUnit")}, "Email channel saved")

    @agents_group.command("deploy")
    @click.argument("agent_id")
    @click.option("--channel", "channels", multiple=True,
                  type=click.Choice(["Email", "SMS", "WebChat", "Live_Chat", "WhatsApp", "FB", "IG", "GMB", "TIKTOK"]),
                  help="Channel to deploy the agent on. Repeatable.")
    @click.option("--off", is_flag=True, help="Stop the agent answering on the given channels.")
    @click.option("--dry-run", is_flag=True, help="Print what would be saved and send nothing.")
    @click.pass_context
    def agents_deploy(ctx, agent_id, channels, off, dry_run):
        """Show or set which inbound channels an agent answers (the app's Deploy tab).

        An agent with a channel switched on in its settings still answers nothing
        until it is deployed on that channel. With no --channel this lists the
        agent's deployments. Needs --experimental (GHL's internal route).

        Deploying does not make the agent send: its mode decides that. In
        suggestive mode it only drafts; in auto-pilot it replies to customers.
        """
        if not ctx.obj.get("experimental"):
            fail("This uses GHL's internal route. Run it as: ghl --experimental ai agents deploy ...")
        from cli_anything.gohighlevel.utils import ghl_internal_client as internal
        from urllib.parse import urlencode
        location = _loc(ctx)
        query = urlencode({"locationId": location, "agentId": agent_id})
        try:
            configs = internal.agent_deployment_request("GET", f"/routing-config/configs?{query}")
        except RuntimeError as e:
            fail(str(e), 1)
        configs = configs if isinstance(configs, list) else configs.get("configs", [])
        if not channels:
            _output(ctx, [{"channel": c.get("channel"), "enabled": c.get("enabled"),
                           "id": c.get("id") or c.get("_id")} for c in configs],
                    "Channels this agent is deployed on")
            return
        by_channel = {c.get("channel"): c for c in configs}
        plan = []
        for channel in channels:
            existing = by_channel.get(channel)
            if existing:
                plan.append(("PATCH", f"/routing-config/configs/{existing.get('id') or existing.get('_id')}",
                             {"enabled": not off}))
            elif not off:
                plan.append(("POST", "/routing-config/configs", {
                    "locationId": location, "channel": channel, "providerId": channel,
                    "enabled": True, "agentId": agent_id, "agentProductType": "conversation_ai",
                    "allIdentifiers": True, "specificIdentifiers": [],
                    "includeTags": [], "includeTagsOperator": "AND",
                    "excludeTags": [], "excludeTagsOperator": "AND"}))
        if dry_run:
            click.echo(json.dumps([{"method": m, "path": p, "body": b} for m, p, b in plan], indent=2))
            return
        try:
            for method, path, body in plan:
                internal.agent_deployment_request(method, path, body)
            after = internal.agent_deployment_request("GET", f"/routing-config/configs?{query}")
        except RuntimeError as e:
            fail(str(e), 1)
        after = after if isinstance(after, list) else after.get("configs", [])
        _output(ctx, [{"channel": c.get("channel"), "enabled": c.get("enabled"),
                       "id": c.get("id") or c.get("_id")} for c in after],
                "Channels this agent is deployed on")

    @agents_group.command("actions")
    @click.argument("agent_id")
    @click.pass_context
    def agents_actions(ctx, agent_id):
        """List the actions attached to an agent (handover, workflows, booking)."""
        run_op(ctx, "list_agent_actions", {"agentId": agent_id}, label="Agent actions")

    # ── knowledge bases ──────────────────────────────────────────────────

    @cli.group("kb")
    def kb_group():
        """Knowledge bases: what the AI agents answer from."""

    @kb_group.command("list")
    @click.pass_context
    def kb_list(ctx):
        """List knowledge bases in this sub-account."""
        run_op(ctx, "get_knowledge_bases", {}, label="Knowledge bases")

    @kb_group.command("get")
    @click.argument("kb_id")
    @click.pass_context
    def kb_get(ctx, kb_id):
        """Show one knowledge base."""
        run_op(ctx, "get_knowledge_base_by_id", {"knowledgeBaseId": kb_id})

    @kb_group.command("create")
    @click.option("--name", required=True)
    @click.option("--description", default=None)
    @click.option("--dry-run", is_flag=True)
    @click.pass_context
    def kb_create(ctx, name, description, dry_run):
        """Create a knowledge base (15 at most per sub-account)."""
        run_op(ctx, "create_knowledge_base", given(name=name, description=description),
               dry_run=dry_run, label="Knowledge base created")

    @kb_group.command("update")
    @click.argument("kb_id")
    @click.option("--name", default=None)
    @click.option("--description", default=None)
    @click.pass_context
    def kb_update(ctx, kb_id, name, description):
        """Rename a knowledge base or change its description."""
        args = given(name=name, description=description)
        if not args:
            fail("Nothing to change. Pass --name or --description.")
        run_op(ctx, "update_knowledge_base", {"id": kb_id, **args}, label="Knowledge base updated")

    @kb_group.command("delete")
    @click.argument("kb_id")
    @click.option("--confirm", is_flag=True, help="Required. This removes its trained content too.")
    @click.pass_context
    def kb_delete(ctx, kb_id, confirm):
        """Delete a knowledge base and everything in it."""
        run_op(ctx, "delete_knowledge_base", {"knowledgeBaseId": kb_id}, confirm=confirm,
               label="Knowledge base deleted")

    @kb_group.group("faqs")
    def faqs_group():
        """Question and answer pairs inside a knowledge base."""

    @faqs_group.command("list")
    @click.argument("kb_id")
    @click.option("--limit", type=int, default=None)
    @click.pass_context
    def faqs_list(ctx, kb_id, limit):
        """List the FAQs in a knowledge base."""
        run_op(ctx, "list_knowledge_base_faqs", given(knowledgeBaseId=kb_id, limit=limit),
               label="FAQs")

    @faqs_group.command("add")
    @click.argument("kb_id")
    @click.option("--question", required=True)
    @click.option("--answer", required=True, help="Text, or @file.")
    @click.option("--dry-run", is_flag=True)
    @click.pass_context
    def faqs_add(ctx, kb_id, question, answer, dry_run):
        """Add one FAQ."""
        try:
            answer = ops.read_value(answer)
        except ops.OpError as e:
            fail(str(e))
        run_op(ctx, "create_knowledge_base_faq",
               {"knowledgeBaseId": kb_id, "question": question, "answer": answer},
               dry_run=dry_run, label="FAQ added")

    @faqs_group.command("update")
    @click.argument("faq_id")
    @click.option("--question", required=True)
    @click.option("--answer", required=True, help="Text, or @file.")
    @click.pass_context
    def faqs_update(ctx, faq_id, question, answer):
        """Replace an FAQ's question and answer."""
        try:
            answer = ops.read_value(answer)
        except ops.OpError as e:
            fail(str(e))
        run_op(ctx, "update_knowledge_base_faq",
               {"id": faq_id, "question": question, "answer": answer}, label="FAQ updated")

    @faqs_group.command("delete")
    @click.argument("faq_id")
    @click.option("--confirm", is_flag=True, help="Required.")
    @click.pass_context
    def faqs_delete(ctx, faq_id, confirm):
        """Delete an FAQ."""
        run_op(ctx, "delete_knowledge_base_faq", {"id": faq_id}, confirm=confirm,
               label="FAQ deleted")

    @faqs_group.command("import")
    @click.argument("kb_id")
    @click.argument("file", type=click.Path(exists=True, dir_okay=False))
    @click.option("--dry-run", is_flag=True, help="Show what would be added and send nothing.")
    @click.pass_context
    def faqs_import(ctx, kb_id, file, dry_run):
        """Add many FAQs from a file.

        The file is JSON (a list of {"question": ..., "answer": ...}) or a CSV
        with question and answer columns. Stops at the first one GHL refuses.
        """
        try:
            rows = read_faq_file(Path(file))
        except ops.OpError as e:
            fail(str(e))
        if dry_run:
            for row in rows:
                click.echo(f"would add: {row['question']}")
            click.echo(f"\n{len(rows)} FAQs. Nothing was sent.")
            return
        op = ops.find("create_knowledge_base_faq")
        added = 0
        for row in rows:
            req = ops.build_request(
                op, {"knowledgeBaseId": kb_id, **row}, location_id=_loc(ctx))
            try:
                api.request(req.method, req.path, data=req.body, version=req.version)
            except Exception as e:  # noqa: BLE001
                click.echo(f"Added {added} of {len(rows)} before this one failed: "
                           f"{row['question']!r}", err=True)
                _handle_error(e)
            added += 1
        click.echo(json.dumps({"added": added}) if ctx.obj.get("json")
                   else f"Added {added} FAQs.")


def read_faq_file(path: Path) -> list[dict]:
    """Question and answer pairs from a JSON or CSV file."""
    text = path.read_text()
    if path.suffix.lower() == ".csv":
        rows = [{(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
                for row in csv.DictReader(io.StringIO(text))]
    else:
        try:
            rows = json.loads(text)
        except ValueError as e:
            raise ops.OpError(f"{path} is not valid JSON. {e}")
        if not isinstance(rows, list):
            raise ops.OpError(f"{path} must hold a list of question and answer pairs.")
    out = []
    for i, row in enumerate(rows, 1):
        question = str((row or {}).get("question", "")).strip() if isinstance(row, dict) else ""
        answer = str((row or {}).get("answer", "")).strip() if isinstance(row, dict) else ""
        if not question or not answer:
            raise ops.OpError(f"Row {i} of {path} needs both a question and an answer.")
        out.append({"question": question, "answer": answer})
    if not out:
        raise ops.OpError(f"{path} has no FAQs in it.")
    return out
