#!/usr/bin/env bash
# scripts/stigman-api-client.sh against a real STIG Manager + its Keycloak (stig-manager-auth, realm stigman) - not in CI:
# needs podman and the images docker.io/library/mysql:8.4, docker.io/nuwcdivnpt/stig-manager:latest and
# docker.io/nuwcdivnpt/stig-manager-auth:latest already pulled (it never pulls). Plain http on 127.0.0.1 only (lab switch).
set -u
cd "$(dirname "$0")/../.." || exit 1
eng=podman; pod=sa-smclient-test; kc=${KC_PORT:-18381}; sm=${SM_PORT:-18382}; fails=0
ok() { echo "ok   - $1"; }
bad() { echo "FAIL - $1"; fails=$((fails + 1)); }
for img in docker.io/library/mysql:8.4 docker.io/nuwcdivnpt/stig-manager:latest docker.io/nuwcdivnpt/stig-manager-auth:latest; do
    $eng image exists "$img" || { echo "SKIP - the image $img is not here (this test never pulls)"; exit 0; }
done
cleanup() { $eng pod rm -f "$pod" >/dev/null 2>&1; }
trap cleanup EXIT
cleanup
$eng pod create --name "$pod" -p "127.0.0.1:$kc:$kc" -p "127.0.0.1:$sm:$sm" >/dev/null || { echo "ABORT - no pod"; exit 1; }
$eng run -d --pull=never --pod "$pod" --name "$pod-db" -e MYSQL_ROOT_PASSWORD=rootpw -e MYSQL_DATABASE=stigman \
    -e MYSQL_USER=stigman -e MYSQL_PASSWORD=stigmanpw docker.io/library/mysql:8.4 >/dev/null
$eng run -d --pull=never --pod "$pod" --name "$pod-auth" docker.io/nuwcdivnpt/stig-manager-auth:latest start-dev --import-realm \
    --http-port="$kc" >/dev/null
$eng run -d --pull=never --pod "$pod" --name "$pod-api" -e STIGMAN_API_PORT="$sm" -e STIGMAN_DB_HOST=127.0.0.1 -e STIGMAN_DB_PORT=3306 \
    -e STIGMAN_DB_USER=stigman -e STIGMAN_DB_PASSWORD=stigmanpw -e STIGMAN_OIDC_PROVIDER="http://localhost:$kc/realms/stigman" \
    -e STIGMAN_CLIENT_OIDC_PROVIDER="http://localhost:$kc/realms/stigman" docker.io/nuwcdivnpt/stig-manager:latest >/dev/null
for i in $(seq 1 90); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$sm/api/op/configuration")" = 200 ] && break; sleep 2
done
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$sm/api/op/configuration")" = 200 ] && ok "STIG Manager is up" \
    || { bad "STIG Manager did not start"; $eng logs --tail 20 "$pod-api"; exit 1; }
# the operator's step from the guide: log kcadm in inside the Keycloak container
$eng exec "$pod-auth" /opt/keycloak/bin/kcadm.sh config credentials --server "http://localhost:$kc" --realm master \
    --user admin --password Pa55w0rd >/dev/null 2>&1 && ok "kcadm logged in" || { bad "kcadm login"; exit 1; }
args=(--container "$pod-auth" --keycloak-url "http://localhost:$kc" --api-url "http://127.0.0.1:$sm/api")
export STIGMAN_CLIENT_LAB_HTTP=1
out=$(bash scripts/stigman-api-client.sh "${args[@]}" 2>&1); rc=$?
[ $rc -eq 0 ] && ok "client created" || { bad "create rc=$rc: $(echo "$out" | tail -3)"; }
echo "$out" | command grep -q "Token OK" && ok "its token works on the STIG Manager API" || bad "no working token: $(echo "$out" | tail -2)"
secret=$(echo "$out" | sed -n 's/^Client secret (client_secret): //p')
[ -n "$secret" ] && ok "secret printed once" || bad "no secret printed"
out2=$(bash scripts/stigman-api-client.sh "${args[@]}" 2>&1); rc=$?
[ $rc -eq 0 ] && [ "$(echo "$out2" | sed -n 's/^Client secret (client_secret): //p')" = "$secret" ] \
    && ok "second run: same client, same secret (idempotent)" || bad "second run rc=$rc changed the secret or failed"
out3=$(bash scripts/stigman-api-client.sh "${args[@]}" --check 2>&1); rc=$?
[ $rc -eq 0 ] && ! echo "$out3" | command grep -q "client_secret" && ok "--check works and prints no secret" || bad "--check rc=$rc"
tok=$(curl -s "http://localhost:$kc/realms/stigman/protocol/openid-connect/token" -d grant_type=client_credentials \
    -d client_id=site-automation -d "client_secret=$secret" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("scope",""))')
for s in stig-manager:collection stig-manager:collection:read stig-manager:stig:read stig-manager:user:read; do
    case " $tok " in *" $s "*) ok "scope $s in the token";; *) bad "scope $s missing (token scopes: $tok)";; esac
done
user=$(curl -s -H "Authorization: Bearer $(curl -s "http://localhost:$kc/realms/stigman/protocol/openid-connect/token" -d grant_type=client_credentials -d client_id=site-automation -d "client_secret=$secret" | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')" "http://127.0.0.1:$sm/api/user" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("username",""))')
[ -n "$user" ] && ok "STIG Manager knows the service account user ($user) - ready for grants" || bad "no STIG Manager user"
[ $fails -eq 0 ] && echo "passed." || { echo "FAIL: $fails"; exit 1; }
