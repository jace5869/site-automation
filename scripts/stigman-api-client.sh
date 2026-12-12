#!/usr/bin/env bash
# Use the container user's authenticated kcadm session. Keep all API data in memory.
set -euo pipefail
ulimit -c 0
exec python3 -B - "$@" <<'PY'
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

parser = argparse.ArgumentParser(prog="stigman-api-client.sh",
    description="Use a logged-in kcadm inside Keycloak. Run on a private terminal without logging.")
parser.add_argument("--container", default=os.getenv("KEYCLOAK_CONTAINER", "keycloak"))
parser.add_argument("--realm", default="stigman")
parser.add_argument("--client-id", default="site-automation")
parser.add_argument("--keycloak-url", default="https://keycloak.corp.example.mil")
parser.add_argument("--api-url", default="https://stigman.corp.example.mil/api")
parser.add_argument("--read-only", action="store_true", help="separate report client, refuses write scope")
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--check", action="store_true")
mode.add_argument("--rotate-secret", action="store_true")
parser.add_argument("--dry-run", action="store_true")
args = parser.parse_args()
for name in (args.container, args.realm, args.client_id):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name):
        parser.error("Use a simple container, realm and client name")
for url in (args.keycloak_url, args.api_url):
    parsed = urllib.parse.urlsplit(url)
    # lab tests only (tests/stig/run_stigman_client_real_test.sh): plain http on 127.0.0.1
    lab = os.getenv("STIGMAN_CLIENT_LAB_HTTP") == "1" and parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")
    if (parsed.scheme != "https" and not lab) or not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment:
        parser.error("Use HTTPS base URLs without credentials, queries or fragments")
token_url = args.keycloak_url.rstrip("/") + "/realms/" + args.realm + "/protocol/openid-connect/token"
scopes = {
    "stig-manager:collection:read": "STIG drift, recheck, scorecard, POAM and health",
    "stig-manager:stig:read": "check_stig and checklist scorecard rule text",
    "stig-manager:user:read": "health and CKL import grant checks (GET /user)",
}
write = "stig-manager:collection"
if not args.read_only:
    scopes[write] = "CKL import, create asset and STIG Manager - update"
print("Check" if args.check else "Create or reconcile", args.client_id, "in", args.realm, "on", args.container)
print("Confidential, service accounts ON, standard flow OFF. Default scopes")
for name, why in scopes.items():
    print(" ", name, "-", why)
print("Optional stig-manager:op:read requires STIG Manager admin for health appinfo. Omitted.")
if args.dry_run:
    print("Dry run. Would test token and read /user and /collections.",
          "Would rotate secret." if args.rotate_secret else "No rotation.")
    sys.exit()

def kc(verb, path, *options, body=None):
    cmd = ["podman", "exec", "-i", args.container, os.getenv("KEYCLOAK_KCADM", "/opt/keycloak/bin/kcadm.sh"),
           verb, path, "-r", args.realm, *options]
    if body is not None:
        cmd.extend(["-f", "-"])
    result = subprocess.run(cmd, input=json.dumps(body) if body is not None else "",
                            capture_output=True, text=True, timeout=60)
    if result.returncode:
        sys.exit("kcadm failed at %s %s. Check container, admin login, realm and permissions." % (verb, path))
    if verb == "get":
        return json.loads(result.stdout)

def client():
    matches = [c for c in kc("get", "clients", "-q", "clientId=" + args.client_id)
               if c["clientId"] == args.client_id]
    if len(matches) > 1:
        sys.exit("Ambiguous client ID")
    return matches[0] if matches else None

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *unused):
        return None

https = urllib.request.build_opener(NoRedirect)
def request(url, data=None, token=None):
    headers = {"Authorization": "Bearer " + token} if token else {}
    req = urllib.request.Request(url, data, headers)
    with https.open(req, timeout=30) as reply:
        return json.load(reply)

def run():
    available = {s["name"]: s["id"] for s in kc("get", "client-scopes")}
    missing = scopes.keys() - available.keys()
    if missing:
        sys.exit("Restore realm client scopes first: " + ", ".join(sorted(missing)))
    config = dict(protocol="openid-connect", enabled=True, publicClient=False, bearerOnly=False,
                  clientAuthenticatorType="client-secret", serviceAccountsEnabled=True,
                  standardFlowEnabled=False, implicitFlowEnabled=False, directAccessGrantsEnabled=False)
    current = client()
    if current is None:
        if args.check:
            sys.exit("Client missing")
        kc("create", "clients", body=dict(config, clientId=args.client_id))
        current = client()
        if current is None:
            sys.exit("Client creation was not visible")
    path = "clients/" + current["id"]
    def assigned(kind):
        return {s["name"] for s in kc("get", path + "/" + kind + "-client-scopes")}
    defaults = assigned("default")
    optional = assigned("optional")
    if args.read_only and write in defaults | optional:
        sys.exit("Use a separate read-only client ID without the collection write scope")
    changes = {key: value for key, value in config.items() if current.get(key) != value}
    if changes:
        if args.check:
            sys.exit("Incorrect client settings: " + ", ".join(changes))
        kc("update", path, "-n", body=changes)
    for name in sorted(scopes.keys() - defaults):
        if args.check:
            sys.exit("Missing default scope: " + name)
        if name in optional:
            kc("delete", path + "/optional-client-scopes/" + available[name])
        kc("update", path + "/default-client-scopes/" + available[name], "-n")
    if args.rotate_secret:
        kc("create", path + "/client-secret", body={})
    secret = kc("get", path + "/client-secret")["value"]
    if not secret:
        sys.exit("Client has no secret. Check client authentication.")
    form = urllib.parse.urlencode(dict(grant_type="client_credentials", client_id=args.client_id,
                                       client_secret=secret)).encode()
    reply = request(token_url, form)
    token = reply["access_token"]
    if not token:
        sys.exit("Empty access token")
    if "scope" in reply and scopes.keys() - set(reply["scope"].split()):
        sys.exit("Token missing scopes. Check Include in token scope in Keycloak.")
    # STIG Manager provisions the user on its first authenticated API request.
    user = request(args.api_url.rstrip("/") + "/user", token=token)
    cols = request(args.api_url.rstrip("/") + "/collections", token=token)
    grants = {str(g["collection"]["collectionId"]): int(g["roleId"]) for g in user["collectionGrants"]}
    print("Token OK. Visible collections:", len(cols))
    for col in cols:
        role = grants.get(str(col["collectionId"]))
        print(json.dumps(col["name"]), {1:"Restricted", 2:"Full", 3:"Manage", 4:"Owner"}.get(role, "unknown"))
    if args.check:
        return
    print("AAP credential type STIG Manager API")
    print("Token URL (token_url):", token_url)
    print("Client ID (client_id):", args.client_id)
    print("Client secret (client_secret):", secret)
    print("Grants, per collection (docs/CKL_IMPORT.md)")
    print("STIG Manager > Collections > select collection > Manage > Grants > Add user")
    print("Choose the user " + json.dumps(user.get("username") or args.client_id) + ", select role and save. Repeat per collection.")
    if args.read_only:
        print("Full on each collection read. Manage on staging only to inspect move grants.")
    else:
        print("Manage on staging and each route destination (create/move). Full on every other collection read.")
    print("Run again with --check to verify.")

try:
    run()
except urllib.error.HTTPError as error:
    sys.exit("HTTP %s at %s. Check endpoint, realm, token audience and scopes." %
             (error.code, urllib.parse.urlsplit(error.url).path))
except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
    sys.exit("Check podman, Keycloak login, HTTPS trust, URLs and API response format.")
PY
