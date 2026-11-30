#!/usr/bin/env python3
"""Manage internal Unleash experiments through a trusted local policy socket."""

import argparse
from datetime import date, datetime, timedelta, UTC
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

PROJECT = "default"
PRODUCTION = "production"
FEATURES = f"/api/admin/projects/{PROJECT}/features"
STRATEGY_TITLE = "Nix internal users"
TAG_TYPES = ("owner", "venture", "expiry")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{2,49}")
FLAG_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}")
USER_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,63}")
MAX_USERS = 30
MAX_REQUEST = 8192
MAX_RESPONSE = 8 * 1024 * 1024
DEFAULT_SOCKET = "/run/nix-flags/flags.sock"


class Refused(Exception):
    def __init__(self, message, request=None):
        super().__init__(message)
        self.request = request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Unleash:
    def __init__(self, url, token):
        self.url = url.rstrip("/")
        self.token = token
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, method, path, payload=None, *, existing_ok=False):
        data = None if payload is None else json.dumps(payload).encode()
        headers = {"Authorization": self.token, "Accept": "application/json",
                   "Content-Type": "application/json"}
        try:
            with self.opener.open(Request(self.url + path, data, headers, method=method),
                                  timeout=5) as response:
                body = response.read(MAX_RESPONSE + 1)
        except HTTPError as error:
            with error:
                if existing_ok and error.code == 409:
                    return None
                raise Refused(f"Unleash rejected the operation (HTTP {error.code}).") from None
        except (URLError, OSError):
            raise Refused("Unleash is unavailable. Read back current state before retrying.") from None
        if len(body) > MAX_RESPONSE:
            raise Refused("Unleash response is too large.")
        return json.loads(body) if body else None


def validate(pattern, value, label):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Refused(f"Invalid {label}.")
    return value


def iso_date(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except (ValueError, TypeError):
        pass
    raise Refused("Expiry must be a UTC date in YYYY-MM-DD format.")


def instant(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise Refused("Flag history must include timezone-aware timestamps.")
    return parsed


def metadata(feature):
    values = {}
    for tag in feature.get("tags") or []:
        kind = tag["type"]
        if kind in TAG_TYPES:
            if kind in values:
                raise Refused("Flag has ambiguous owner, venture or expiry metadata.")
            values[kind] = tag["value"]
    if set(values) != set(TAG_TYPES):
        raise Refused("Flag is missing an owner, venture or expiry tag.")
    validate(SLUG, values["owner"], "owner slug")
    validate(SLUG, values["venture"], "venture slug")
    iso_date(values["expiry"])
    return values


def validate_days(days):
    if type(days) is not int or not 1 <= days <= 3650:
        raise Refused("Staleness threshold must be between 1 and 3650 days.")


def stale_proposals(features, now, days):
    """Build cards from snapshots enriched with the latest audit event timestamp."""
    validate_days(days)
    now = now.astimezone(UTC)
    cutoff = now - timedelta(days=days)
    proposals = []
    for feature in features:
        if feature.get("archived"):
            continue
        tags = metadata(feature)
        reasons = []
        if iso_date(tags["expiry"]) < now.date():
            reasons.append(f"past its {tags['expiry']} UTC expiry")
        changed = instant(feature.get("lastChangedAt") or feature["createdAt"])
        if changed <= cutoff:
            reasons.append(f"unchanged for at least {days} days (last change {changed.isoformat()})")
        if reasons:
            name = validate(FLAG_NAME, feature["name"], "flag name")
            key = f"flags:{PROJECT}:{name}"
            proposals.append({
                "board": tags["venture"], "title": f"Review stale flag {name}",
                "body": (f"`{name}` is {' and '.join(reasons)}. Owner `{tags['owner']}`. "
                         f"Check SDK callers and evaluation counts, then archive with "
                         f"`flags.py archive {name} --days {days}` when safe.\n\n{key}"),
                "idempotency_key": key,
            })
    return proposals


def approval_request(name, venture, audience, now):
    effect = f"Widen production exposure of {name}."
    preview = (f"In Unleash project {PROJECT}, replace the production activation strategies "
               f"for flag {name} with {audience}, then enable the flag in production.")
    digest = sha256(f"{venture}\n{preview}".encode()).hexdigest()[:32]
    return {
        "action_id": f"flags-{digest}", "venture": venture, "target": "Unleash production",
        "effect": effect, "preview": preview, "cost": "none",
        "expires": (now.date() + timedelta(days=7)).isoformat(), "executor": "founder",
    }


def internal_strategy(users):
    return {
        "name": "default", "title": STRATEGY_TITLE,
        "constraints": [{"contextName": "userId", "operator": "IN", "values": sorted(users),
                         "caseInsensitive": False, "inverted": False}],
    }


def internal_audience(strategies):
    """Recognize only the exact, active built-in strategy shape this tool installs."""
    if len(strategies) != 1:
        return None
    strategy = strategies[0]
    if (strategy.get("name") != "default" or strategy.get("title") != STRATEGY_TITLE
            or strategy.get("disabled") is not False
            or any(strategy.get(key) for key in ("parameters", "segments", "variants"))):
        return None
    constraints = strategy.get("constraints") or []
    if len(constraints) != 1:
        return None
    rule = constraints[0]
    if (rule.get("contextName") != "userId" or rule.get("operator") != "IN"
            or rule.get("inverted") or rule.get("caseInsensitive")):
        return None
    values = rule.get("values")
    return set(values) if isinstance(values, list) and values else None


class Policy:
    def __init__(self, api, allowlist, now=lambda: datetime.now(UTC)):
        self.api = api
        self.allowlist = allowlist
        self.now = now

    def list(self):
        return self.api.request("GET", FEATURES)["features"]

    def read_flag(self, name):
        validate(FLAG_NAME, name, "flag name")
        # The project overview includes tags. The single-flag detail response omits them.
        query = urlencode({"namePrefix": name})
        features = self.api.request("GET", f"{FEATURES}?{query}")["features"]
        for feature in features:
            if feature["name"] == name:
                return feature
        raise Refused("Flag is missing from the default project.")

    def create(self, name, owner, venture, expiry, kind="release"):
        validate(FLAG_NAME, name, "flag name")
        validate(SLUG, owner, "owner slug")
        validate(SLUG, venture, "venture slug")
        if iso_date(expiry) < self.now().date():
            raise Refused("Expiry must be today or a future UTC date.")
        if kind not in ("release", "experiment"):
            raise Refused("Use the release or experiment flag type.")

        tag_types = {tag["name"] for tag in self.api.request("GET", "/api/admin/tag-types")["tagTypes"]}
        tags = []
        for key, value in zip(TAG_TYPES, (owner, venture, expiry), strict=True):
            if key not in tag_types:
                self.api.request("POST", "/api/admin/tag-types", {"name": key}, existing_ok=True)
            tag = {"type": key, "value": value}
            self.api.request("POST", "/api/admin/tags", tag, existing_ok=True)
            tags.append(tag)

        # The project create API connects all environments with enabled=false by default.
        self.api.request("POST", FEATURES, {"name": name, "type": kind, "tags": tags})
        return self.read_flag(name)

    def requested_audience(self, users, all_users, rollout):
        """Return (validated users, wider audience or None); None means internal users only."""
        if type(all_users) is not bool or sum((all_users, rollout is not None, users is not None)) != 1:
            raise Refused("Specify exactly one of an internal user list, all users or a rollout percentage.")
        if rollout is not None:
            if type(rollout) is not int or not 1 <= rollout <= 100:
                raise Refused("Rollout percentage must be between 1 and 100.")
            return users, f"a {rollout}% gradual rollout with userId stickiness and no audience constraint"
        if all_users:
            return users, "an unrestricted strategy for all users"
        if not isinstance(users, list) or not 1 <= len(users) <= MAX_USERS:
            raise Refused(f"Specify between 1 and {MAX_USERS} opaque user IDs.")
        users = {validate(USER_ID, user, "opaque user ID") for user in users}
        if not users <= self.allowlist():
            return users, "a userId allowlist containing exactly " + ", ".join(sorted(users))
        return users, None

    def enable(self, name, users=None, all_users=False, rollout=None):
        users, audience = self.requested_audience(users, all_users, rollout)

        feature = self.read_flag(name)
        tags = metadata(feature)
        if audience:
            request = approval_request(name, tags["venture"], audience, self.now())
            raise Refused("File a founder-approval request for wider exposure.", request)
        if iso_date(tags["expiry"]) < self.now().date():
            raise Refused("Flag has expired.")

        production = next((env for env in feature["environments"] if env["name"] == PRODUCTION), None)
        if not production or type(production["enabled"]) is not bool:
            raise Refused("Cannot verify production enablement.")
        path = f"{FEATURES}/{name}/environments/{PRODUCTION}"
        strategies = self.api.request("GET", path + "/strategies")
        if strategies == [] and not production["enabled"]:
            self.api.request("POST", path + "/strategies", internal_strategy(users))
            strategies = self.api.request("GET", path + "/strategies")
        if internal_audience(strategies) != users:
            raise Refused("Production requires exactly the requested internal strategy. "
                          "Have the operator inspect the existing strategies before activation.")
        if not production["enabled"]:
            self.api.request("POST", path + "/on")
        return {"name": name, "environment": PRODUCTION, "enabled": True, "audience": "internal"}

    def metrics(self, name):
        self.read_flag(name)
        return self.api.request("GET", f"/api/admin/client-metrics/features/{name}/raw")

    def with_history(self, feature):
        query = urlencode({"feature": "IS:" + feature["name"], "project": "IS:" + PROJECT, "limit": 1})
        events = self.api.request("GET", "/api/admin/search/events?" + query)["events"]
        if not events:
            return feature
        return {**feature, "lastChangedAt": events[0]["createdAt"]}

    def stale(self, days=30):
        validate_days(days)
        features = []
        for feature in self.list():
            try:
                metadata(feature)
            except Refused:
                continue
            features.append(self.with_history(feature))
        return stale_proposals(features, self.now(), days)

    def archive(self, name, days=30):
        validate_days(days)
        feature = self.read_flag(name)
        metadata(feature)
        if not stale_proposals([self.with_history(feature)], self.now(), days):
            raise Refused("Flag has neither expired nor reached the unchanged threshold.")
        environments = feature["environments"]
        if not environments or any(type(env["enabled"]) is not bool for env in environments):
            raise Refused("Cannot verify environment enablement.")
        for environment in environments:
            if not environment["enabled"]:
                continue
            if environment["name"] == PRODUCTION:
                strategies = self.api.request("GET", f"{FEATURES}/{name}/environments/{PRODUCTION}/strategies")
                users = internal_audience(strategies)
                if users is not None and users <= self.allowlist():
                    continue
            raise Refused("Flag may affect external users. Ask the founder before archiving.")
        self.api.request("DELETE", f"{FEATURES}/{name}")
        return {"name": name, "archived": True}


def dispatch(policy, payload):
    operations = {
        "list": policy.list, "create": policy.create, "enable": policy.enable, "metrics": policy.metrics,
        "stale": policy.stale, "archive": policy.archive,
    }
    if not isinstance(payload, dict):
        return {"error": "Expected an operation object."}
    command = payload.pop("command", None)
    if not isinstance(command, str) or command not in operations:
        return {"error": "Unknown flag operation."}
    try:
        return {"result": operations[command](**payload)}
    except Refused as error:
        reply = {"error": str(error)}
        if error.request:
            reply["approval_request"] = error.request
        return reply
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return {"error": "Invalid parameters or unexpected Unleash response. Read back before retrying."}


def policy_server(path, policy):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(5)
            try:
                line = self.rfile.readline(MAX_REQUEST + 1)
                if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
                    return
                result = dispatch(policy, json.loads(line))
                self.wfile.write(json.dumps(result).encode() + b"\n")
            except (ValueError, OSError, RecursionError):
                pass

    # The directory is dedicated and operator-controlled. Never remove arbitrary files.
    if path.is_socket():
        path.unlink()
    old_umask = os.umask(0o117)
    try:
        return socketserver.UnixStreamServer(str(path), Handler)
    finally:
        os.umask(old_umask)


def call_policy(path, payload):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(60)
        client.connect(str(path))
        client.sendall(json.dumps(payload).encode() + b"\n")
        with client.makefile("rb") as stream:
            line = stream.readline(MAX_RESPONSE + 1)
        if not line or len(line) > MAX_RESPONSE:
            raise Refused("Missing or oversized flag policy response. Read back before retrying.")
        return json.loads(line)


def serve(path):
    def allowlist():
        try:
            rows = Path("/run/flag-inputs/internal-users").read_text().splitlines()
        except OSError:
            raise Refused("Internal-user roster is unavailable.") from None
        return {validate(USER_ID, value, "allowlisted user ID") for value in rows if value}

    token = Path("/run/flag-inputs/admin-token").read_text().strip()
    if not re.fullmatch(r"\*:\*\.[a-f0-9]{64}", token):
        raise Refused("Invalid bootstrap admin token.")
    with policy_server(path, Policy(Unleash("http://unleash:4242", token), allowlist)) as server:
        server.serve_forever()


def main():
    path = Path(os.environ.get("NIX_FLAGS_SOCKET", DEFAULT_SOCKET))
    if sys.argv[1:] == ["--serve"]:
        serve(path)
        return 0

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    create = commands.add_parser("create")
    create.add_argument("name")
    for tag in TAG_TYPES:
        create.add_argument("--" + tag, required=True)
    create.add_argument("--kind", choices=("release", "experiment"), default="release")
    enable = commands.add_parser("enable")
    enable.add_argument("name")
    audience = enable.add_mutually_exclusive_group(required=True)
    audience.add_argument("--users", nargs="+", metavar="ID")
    audience.add_argument("--all", dest="all_users", action="store_true")
    audience.add_argument("--rollout", type=int, metavar="PERCENT")
    commands.add_parser("metrics").add_argument("name")
    commands.add_parser("stale").add_argument("--days", type=int, default=30)
    archive = commands.add_parser("archive")
    archive.add_argument("name")
    archive.add_argument("--days", type=int, default=30)
    try:
        reply = call_policy(path, vars(parser.parse_args()))
    except (Refused, OSError, ValueError):
        print("Flag policy is unavailable. Check the socket and read back before retrying.", file=sys.stderr)
        return 1
    if "error" in reply:
        print(reply["error"], file=sys.stderr)
        if "approval_request" in reply:
            print(json.dumps(reply["approval_request"], indent=2))
        return 2
    print(json.dumps(reply["result"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
