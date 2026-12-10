"""Named sub-accounts, so one flag points the CLI at the right place.

A GHL key works for exactly one sub-account. `~/.ghl-cli/accounts.json` (beside
your keys, so no update touches it) maps a short name to a sub-account id and to
where that sub-account's key lives. It holds no secrets: a key is either left out
(use the key saved with `ghl keys paste api-key`), `env:NAME` (read that
environment variable) or an `op://` reference, which is resolved by re-running the
command under the 1Password CLI (`op run`).

    ghl --account cortex conversations list
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ACTIVE_VAR = "GHL_ACCOUNT_ACTIVE"
DEFAULT_RUNNER = "op"  # the 1Password CLI, found on the PATH


class AccountError(Exception):
    pass


def accounts_file() -> Path | None:
    override = os.environ.get("GHL_ACCOUNTS_FILE")
    if override:
        return Path(override).expanduser()
    from cli_anything.gohighlevel.utils.settings import settings_home
    return settings_home() / "accounts.json"


def load() -> dict:
    path = accounts_file()
    if not path or not path.is_file():
        return {"accounts": {}}
    try:
        return json.loads(path.read_text())
    except ValueError as e:
        raise AccountError(f"{path} is not valid JSON: {e}")


def get(name: str) -> dict:
    data = load()
    accounts = data.get("accounts", {})
    if name not in accounts:
        known = ", ".join(sorted(accounts)) or "none"
        raise AccountError(
            f"No account called {name!r} in {accounts_file()}. Known: {known}.")
    account = dict(accounts[name])
    if not account.get("location_id"):
        raise AccountError(f"Account {name!r} has no location_id.")
    account.setdefault("op_runner", data.get("op_runner", DEFAULT_RUNNER))
    return account


def activate(name: str, argv: list[str]) -> dict:
    """Point this process at the account. May replace the process (op:// keys)."""
    account = get(name)
    os.environ["GHL_LOCATION_ID"] = account["location_id"]
    if account.get("company_id"):
        os.environ.setdefault("GHL_COMPANY_ID", account["company_id"])
    key = account.get("key")
    if not key:
        return account
    if key.startswith("env:"):
        value = os.environ.get(key[4:], "").strip()
        if not value:
            raise AccountError(f"Account {name!r} reads its key from {key[4:]}, which is not set.")
        os.environ["GHL_API_KEY"] = value
        return account
    if key.startswith("op://"):
        if os.environ.get(ACTIVE_VAR) == name:
            return account  # already running under the runner with the key resolved
        runner = account["op_runner"]
        runner = (shutil.which(runner) or "") if "/" not in runner else str(Path(runner).expanduser())
        if not runner or not Path(runner).is_file():
            raise AccountError(
                f"Account {name!r} keeps its key in 1Password, but the 1Password CLI ({account['op_runner']}) is not installed.")
        env = dict(os.environ, GHL_API_KEY=key, **{ACTIVE_VAR: name})
        os.execvpe(runner, [runner, "run", "--", sys.executable, "-m",
                            "cli_anything.gohighlevel", *argv], env)
    raise AccountError(
        f"Account {name!r} has a key this CLI cannot read. Use env:NAME or an op:// reference.")
