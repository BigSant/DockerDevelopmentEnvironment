#!/usr/bin/env bash
# LIVE proof of the stack layer on a running ENV=test stack (needs Docker; read-only, no writes):
#   make autotest-egress-probe
# 1. the RESOLVED compose configuration (setup's `make config ENV=test` -> .generated/compose.test.yaml)
#    gives no service but nginx-proxy a network with a way out (check_compose_egress.py);
# 2. stack_check: exact networks by id for every container (nginx-proxy: + edge), exact members, config hashes;
# 3. php-fpm cannot open a TCP connection to a public address.
# Docker not answering within 5 s => "SKIP" and exit 0 (setup's offline tests still hold).
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="${AUTOTEST_PROJECT_ROOT:-$PWD}"
[ -f "$ROOT/env/common.env" ] || { echo "FAIL: $ROOT is not an environment repository (no env/common.env)"; exit 2; }
cd "$ROOT"
. "$HERE/autotest-lib.sh"
if ! timeout 5 docker version >/dev/null 2>&1; then echo "SKIP live egress probe: Docker does not answer within 5 s"; exit 0; fi
ENDPOINT="$(docker_endpoint)" || { echo "FAIL: no verified local Docker endpoint"; exit 1; }
dk() { env -u DOCKER_HOST -u DOCKER_CONTEXT docker -H "$ENDPOINT" "$@"; }
PROJECT="$(get PROJECT_NAME env/common.env)"
NET="${PROJECT}-test-network"
fail=0
if timeout 120 make -s config ENV=test >/dev/null 2>&1 && [ -f .generated/compose.test.yaml ]; then
  python3 "$HERE/check_compose_egress.py" --config-json .generated/compose.test.yaml || fail=1
else
  echo "FAIL: could not render the ENV=test compose configuration (make config ENV=test)"; fail=1
fi
[ "$(dk network inspect --format '{{.Internal}}' "$NET" 2>/dev/null)" = true ] || { echo "FAIL: $NET is not internal (or not running)"; fail=1; }
COMPOSE="${PROJECT}-test"
EDGE="${PROJECT}-test-edge"
hashes="$(compose_hashes)" || { echo "FAIL: compose_hashes"; fail=1; }
stack="$(stack_check "${hashes:-}")" || { echo "FAIL: stack_check (exact networks, members and config hashes of every container)"; fail=1; }
c="$(awk '$1 == "php-fpm" { print $2; exit }' <<<"${stack:-}")"
if [ -n "$c" ]; then
  r="$(dk exec -i "$c" php -r '$s = @fsockopen("1.1.1.1", 443, $e, $m, 5); echo $s ? "OPEN" : "CLOSED";' 2>/dev/null)"
  [ "$r" = CLOSED ] || { echo "FAIL: php-fpm can connect out ($r)"; fail=1; }
fi
[ "$fail" = 0 ] && echo "live egress probe: no way out"
exit "$fail"
