#!/usr/bin/env bash
# Offline tests of setup's e2e runner (no Docker, no database, no network): docker/autotest (make autotest-prepare,
# make autotest-e2e), docker/runtime/e2e (run-e2e.sh in the Playwright container) and the autotest overlay.
#   bash tests/autotest/test-scripts.sh          (tests/test_autotest.py runs it in tests/run)
# The scripts are RUN against fakes (tests/autotest/fakes: docker, curl, make, node, playwright on PATH),
# never grepped: every refusal is proven by the script stopping before its first write. Plus the
# library functions and the compose egress rule (offline merge of setup's files). A live probe of a
# running stack: make autotest-egress-probe. Exit 0 = all passed.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
LIB="$ROOT/docker/autotest"
RT="$ROOT/docker/runtime/e2e"
OVERLAY="$ROOT/docker/docker/playwright/autotest.yml"
FIX="$ROOT/tests/autotest/fixtures"
# shellcheck source=../../docker/autotest/autotest-lib.sh
. "$LIB/autotest-lib.sh"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
pass=0 fail=0
ok() { pass=$((pass + 1)); }
no() { fail=$((fail + 1)); echo "FAIL: $*"; }
check() { local name="$1"; shift; if "$@"; then ok; else no "$name"; fi; }
eq() { if [ "$2" = "$3" ]; then ok; else no "$1: expected [$3], got [$2]"; fi; }
FAKES="$ROOT/tests/autotest/fakes"

# ── library: anchored @example.test accounts ──
check "dev e-mail" is_dev_email 'qa.admin+1@example.test'
for bad in 'x@example.test.other.lt' 'x@example.testx' 'a@example.test@x.lt' '@example.test' '' 'x@EXAMPLE.TEST.lt' 'x@example.test
y@alpha.lt'; do
  if is_dev_email "$bad"; then no "is_dev_email accepted [$bad]"; else ok; fi
done

# ── library: whitelist prefixes for any private subnet size ──
eq "/16" "$(whitelist_prefixes 172.18.0.0/16)" "172.18."
eq "/24" "$(whitelist_prefixes 172.18.5.0/24)" "172.18.5."
eq "/25" "$(whitelist_prefixes 192.168.1.128/25)" "192.168.1."
eq "/20" "$(whitelist_prefixes 172.18.16.0/20)" "$(printf '172.18.%s.;' $(seq 16 31) | sed 's/;$//')"
eq "/23 not aligned" "$(whitelist_prefixes 10.1.3.0/23)" "10.1.2.;10.1.3."
eq "/12" "$(whitelist_prefixes 172.16.0.0/12)" "$(printf '172.%s.;' $(seq 16 31) | sed 's/;$//')"
eq "/8" "$(whitelist_prefixes 10.0.0.0/8)" "10."
for bad in 8.8.0.0/16 172.32.0.0/16 192.169.0.0/16 '' 172.18.0.0 172.18.0.0/7 'x/16'; do
  if whitelist_prefixes "$bad" >/dev/null; then no "whitelist_prefixes accepted [$bad]"; else ok; fi
done

# ── library: random values without a SIGPIPE under pipefail (C6) ──
r="$(bash -c 'set -euo pipefail; . "$1"; for i in $(seq 200); do rand_chars 24 >/dev/null; done; rand_chars 24' _ "$LIB/autotest-lib.sh")"; rc=$?
eq "rand_chars survives 200 calls under set -euo pipefail" "$rc" "0"
check "rand_chars length + class" test "$(printf '%s' "$r" | tr -dc 'A-Za-z0-9' | wc -c)" = 24
check "rand_chars letters only" test -z "$(rand_chars 16 a-z | tr -d 'a-z')"
check "two values differ" test "$(rand_chars 24)" != "$(rand_chars 24)"

# ── library: KEY=VALUE written atomically 0600, PARSED (never sourced) by run-e2e.sh ──
NASTY='a$b c;d#e`f'"'"'g"h=i $(touch '"$T"'/PWNED) \n'
printf 'old\n' > "$T/autotest.env"; chmod 644 "$T/autotest.env"
check "write" write_env_atomic "$T/autotest.env" AUTOTEST_DB_PASSWORD "$NASTY" BO_PATH 'admintestas'
eq "mode narrowed to 0600" "$(stat -c %a "$T/autotest.env")" "600"
got="$(sh -c '. "$1"; load_autotest_env "$2" && printf %s "$AUTOTEST_DB_PASSWORD"' sh "$RT/e2e-lib.sh" "$T/autotest.env")"
eq "nasty password survives the round trip" "$got" "$NASTY"
check "nothing executed" test ! -e "$T/PWNED"
if write_env_atomic "$T/autotest.env" BO_PASSWORD $'two\nlines'; then no "line break accepted"; else ok; fi
if write_env_atomic "$T/autotest.env" 'bad key' x; then no "bad key accepted"; else ok; fi
eq "a refused write leaves the old file" "$(grep -c '' "$T/autotest.env")" "2"
check "no temp files left" test -z "$(find "$T" -name '.autotest.env.*')"
printf 'NODE_OPTIONS=--require /tmp/x.js\n' > "$T/inject.env"
if sh -c '. "$1"; load_autotest_env "$2"' sh "$RT/e2e-lib.sh" "$T/inject.env" 2>/dev/null; then no "unknown key accepted"; else ok; fi
printf 'INTEGRATIONS_ENABLED=""\n' > "$T/i1.env"; printf 'INTEGRATIONS_ENABLED="couriers"\n' > "$T/i2.env"
check "empty integrations" integrations_enabled_in "$T/i1.env" "$T/missing.env"
if integrations_enabled_in "$T/i1.env" "$T/i2.env" >/dev/null; then no "couriers kept on accepted"; else ok; fi

# ── library: plain shop key and path containment (C5) ──
for s in alpha a_b 9; do check "valid shop $s" sh -c '. "$1"; valid_shop "$2"' sh "$RT/e2e-lib.sh" "$s"; done
for s in '' '../x' 'a/b' '.' 'A' 'x y' '*'; do
  if sh -c '. "$1"; valid_shop "$2"' sh "$RT/e2e-lib.sh" "$s"; then no "valid_shop accepted [$s]"; else ok; fi
done
check "inside: child" sh -c '. "$1"; inside /e2e/data /e2e/data/work' sh "$RT/e2e-lib.sh"
for p in /e2e/data/../x /e2e /e2e/datax /tmp; do
  if sh -c '. "$1"; inside /e2e/data "$2"' sh "$RT/e2e-lib.sh" "$p"; then no "inside accepted [$p]"; else ok; fi
done

# ══ make autotest-prepare against fakes ═══════════════════════════════════════════════════════════
P="$T/proj"
# The project is a bare environment repository: setup's scripts run on it (AUTOTEST_PROJECT_ROOT), nothing is copied in.
mkdir -p "$P/env" "$P/tests/playwright" "$P/tests/test-framework/runner" "$T/setup/docker" "$T/bin"
cp "$FIX/package.json" "$FIX/package-lock.json" "$P/tests/playwright/"
cp "$FIX/tf-contract.json" "$P/tests/test-framework/runner/contract.json"
cp "$FAKES/tf" "$P/tests/test-framework/runner/tf"
printf 'PROJECT_NAME=alpha\nPS_ADMIN_DIR=admintestas\n' > "$P/env/common.env"
printf 'PLAYWRIGHT_VERSION=1.61.1 # must match @playwright/test\n' > "$T/setup/docker/.env"
SOCK="$T/docker.sock"
# bound by a RELATIVE name: a unix socket path is limited to ~107 bytes, a long TMPDIR is not (item 11)
(cd "$T" && python3 -c 'import socket; socket.socket(socket.AF_UNIX).bind("docker.sock")')
ln -s "$FAKES/docker" "$T/bin/docker"; ln -s "$FAKES/curl" "$T/bin/curl"; ln -s "$FAKES/make" "$T/bin/make"
write_test_env() { printf 'DATABASE_NAME=alpha_test\nDATABASE_USER=alpha\nDATABASE_PASSWORD=pw-$x\nDOMAIN=alpha.test.local\nLOCALHOST_PORT_SSL=8443\n%s' "${1:-}" > "$P/env/test.env"; }
# prepare [VAR=value ...]: run with a clean environment; result in $out / $rc, logs in $T/log*
prepare() {
  : > "$T/log"; : > "$T/sql"; : > "$T/log.curl"; : > "$T/log.tf"; : > "$T/log.bcrypt"; : > "$T/log.shoplog"; : > "$T/log.ratelimit"
  out="$(env -i PATH="$T/bin:/usr/bin:/bin" HOME="$T" SETUP_DIRECTORY="$T/setup" FAKE_LOG="$T/log" FAKE_SQL="$T/sql" FAKE_SOCK="$SOCK" AUTOTEST_PROJECT_ROOT="$P" "$@" bash "$LIB/autotest-prepare" 2>&1)"
  rc=$?
}
updates() { grep -c 'UPDATE' "$T/sql"; }
write_test_env

prepare
eq "prepare: happy path exit" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
ENVF="$P/.generated/test/data/playwright/autotest.env"
eq "env file 0600" "$(stat -c %a "$ENVF" 2>/dev/null)" "600"
check "web container address written" grep -qx 'AUTOTEST_WEB_ADDRESSES=172.30.0.7' "$ENVF"
check "tie marker written" grep -qE '^AUTOTEST_TIE_MARKER=Autotest[a-z]{16}$' "$ENVF"
check "marker is the FO customer's lastname, in the transaction" grep -qE "lastname='Autotest[a-z]{16}'" "$T/sql"
check "one transaction" grep -q 'START TRANSACTION' "$T/sql"
check "whitelist prefix added" grep -q "';172.30.'" "$T/sql"
docker_calls="$(grep -v '^context ' "$T/log")"
check "every docker call after the endpoint check carries -H unix://<verified socket>" test -z "$(grep -v "^-H unix://$SOCK " <<<"$docker_calls")"
check "no docker call inherits DOCKER_HOST/DOCKER_CONTEXT" test -z "$(grep -v '|DOCKER_HOST=|DOCKER_CONTEXT=$' "$T/log")"
check "npm packages installed by a one-off container on the bridge network" grep -q 'run --rm --network bridge' "$T/log"
check "warm-up through the published port, name pinned to loopback" grep -q -- '--resolve alpha.test.local:8443:127.0.0.1 .*https://alpha.test.local:8443/' "$T/log.curl"
check "  ... its answer kept (-o -, the code on the last line), and a successful one reads no shop log" \
  test -n "$(grep -F -- "-o - -w \\n%{http_code}" "$T/log.curl")" -a ! -s "$T/log.shoplog"
check "no password in any docker argument" test -z "$(grep -E 'Bo[A-Za-z0-9]{24}1|Fo[A-Za-z0-9]{24}1|pw-' "$T/log")"
check "a developer's prepare: fresh random passwords" test "$(grep -cE '^(Bo|Fo)[A-Za-z0-9]{24}1$' "$T/log.bcrypt")" = 2
# test-framework-v2: the framework's tf facts measures the test copy read-only - the SELECT-only account autotest_gate
# (no password), through the verified socket and the containers the checks found, never tf's own container lookup
DKV="env -u DOCKER_HOST -u DOCKER_CONTEXT docker -H unix://$SOCK"
eq "tf facts: once, on the project, through the verified socket, as autotest_gate" "$(cat "$T/log.tf")" "facts
--project
$P
--db-command
$DKV exec -i alpha-test-database sh -c 'exec \"\$(command -v mariadb || command -v mysql)\" \"\$@\"' sh --batch --default-character-set=utf8mb4 --user=autotest_gate alpha_test
--php-command
$DKV exec alpha-test-php-fpm php -r 'echo PHP_VERSION;'
--"
FACTS="$P/.generated/test/data/playwright/facts.json"
check "tf's own output stays where tf resolve reads it (.generated/test/facts.json)" test -s "$P/.generated/test/facts.json"
check "and a copy for the container next to autotest.env" cmp -s "$P/.generated/test/facts.json" "$FACTS"
eq "facts.json for the container is 0600" "$(stat -c %a "$FACTS" 2>/dev/null)" "600"
check "no temporary facts file left" test ! -e "$FACTS.tmp"
check "the shop's rate-limit counters cleared once, in php-fpm, only var/cache/<env>/ratelimit directories" \
  test "$(grep -c '' "$T/log.ratelimit")" = 1 -a -n "$(grep -F 'find "$d" -mindepth 2 -maxdepth 2 -type d -name ratelimit -prune' "$T/log.ratelimit")"
check "  ... the same command make e2e runs before every ENV=test run (project_e2e.CLEAR_RATE_LIMITS)" \
  test "$(sed 's/^sh -c //' "$T/log.ratelimit")" = "$(cd "$ROOT/docker" && python3 -c 'import project_e2e; print(project_e2e.CLEAR_RATE_LIMITS)')"
first_fo="$(grep '^FO_PASSWORD=' "$ENVF")"
prepare
check "passwords are new on every run (C6/B1)" test "$(grep '^FO_PASSWORD=' "$ENVF")" != "$first_fo"
check "no npm reinstall for an unchanged lockfile" test -z "$(grep 'run --rm' "$T/log")"

# C4: DOCKER_CONTEXT=local (a local context) - verified, then NOT inherited by any docker call
prepare DOCKER_CONTEXT=local
eq "prepare with DOCKER_CONTEXT=local" "$rc" "0"
check "context inspected by name" grep -q '^context inspect --format .* local|' "$T/log"
check "DOCKER_CONTEXT removed from every docker call" test -z "$(grep -v '^context ' "$T/log" | grep -v '|DOCKER_HOST=|DOCKER_CONTEXT=$')"
check "and every one goes to the verified socket" test -z "$(grep -v '^context ' "$T/log" | grep -v "^-H unix://$SOCK ")"

# C4: refusals before ANY docker call that touches a container
prepare DOCKER_HOST="unix://$SOCK" DOCKER_CONTEXT=remote
check "both DOCKER_HOST and DOCKER_CONTEXT => refused" test "$rc" != 0 -a -z "$(cat "$T/log")"
check "  ... with the reason" grep -q 'both DOCKER_HOST and DOCKER_CONTEXT' <<<"$out"
prepare DOCKER_CONTEXT=remote
check "remote context => refused, nothing but the context lookup" test "$rc" != 0 -a -z "$(grep -v '^context ' "$T/log")"
prepare DOCKER_HOST=tcp://10.9.9.9:2376
check "tcp DOCKER_HOST => refused, no docker call" test "$rc" != 0 -a -z "$(cat "$T/log")"
prepare DOCKER_HOST="unix://$T/not-a-socket"
check "a unix path that is not a socket => refused" test "$rc" != 0 -a -z "$(cat "$T/log")"

# every refusal below happens BEFORE the first write (no UPDATE reached the database)
# ... and it is THIS check that stops it: its message is the last line (no later check took over).
refused() { local name="$1" want="$2"; shift 2; prepare "$@"; if [ "$rc" != 0 ] && [ "$(updates)" = 0 ] && tail -n 1 <<<"$out" | grep -q -- "$want"; then ok; else no "$name (rc=$rc, updates=$(updates)): $out"; fi; }
refused "network not internal" "is not an internal network" FAKE_INTERNAL=false
# stack_check (round 4 item 2): the specific reason is printed, the refusal is the last line
stack_refused() { local name="$1" why="$2"; shift 2; prepare "$@"; if [ "$rc" != 0 ] && [ "$(updates)" = 0 ] && grep -q -- "$why" <<<"$out" && tail -n 1 <<<"$out" | grep -q 'not proven to have no way out'; then ok; else no "$name (rc=$rc, updates=$(updates)): $out"; fi; }
stack_refused "php-fpm also on the edge network" "php-fpm .* is on networks .*allowed exactly" FAKE_PHP_NETS="alpha-test-network alpha-test-edge"
stack_refused "php-fpm on a SECOND internal network (round 5 P1)" "php-fpm .* is on networks .*allowed exactly" FAKE_PHP_NETS="alpha-test-network other-internal"
stack_refused "a foreign container on the project network (P1)" "is not part of compose project alpha-test" FAKE_FOREIGN_MEMBER=ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff
prepare FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe
eq "a Server OPS session's egress proxy on the project network is allowed" "$rc" "0"
check "... and left out of the attestation" bash -c "! grep -rq fefefefefefe '$P/.generated/test/data/playwright/' 2>/dev/null"
stack_refused "an egress proxy on a third network" "is not part of compose project alpha-test" FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe FAKE_EGRESS_EXTRA_NET=1
stack_refused "a container labelled setup.egress with a wrong value" "is not part of compose project alpha-test" FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe FAKE_EGRESS_TAG=evil
# A real session (ts-3b732d6aee52): every network of the model is internal there, the edge network too, and Server OPS
# joins the proxy to each internal network of the session's compose project - the project network AND the edge network.
prepare FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe FAKE_EGRESS_EDGE=1 FAKE_EDGE_INTERNAL=true
eq "a session's egress proxy on both internal networks of the compose project (project + edge) is allowed" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
check "... and left out of the attestation" bash -c "! grep -rq fefefefefefe '$P/.generated/test/data/playwright/' 2>/dev/null"
check "... which still names both networks and nginx-proxy alone on the edge" test "$(grep -c '^network ' "$P/.generated/test/data/playwright/stack.attest")" = 2
stack_refused "an egress proxy on a developer's edge network (not internal)" "is not part of compose project alpha-test" FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe FAKE_EGRESS_EDGE=1
stack_refused "an egress proxy on the internal edge with a wrong label" "is not part of compose project alpha-test" FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe FAKE_EGRESS_EDGE=1 FAKE_EDGE_INTERNAL=true FAKE_EGRESS_TAG=evil
stack_refused "an egress proxy also on another project's internal network" "is not part of compose project alpha-test" FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe FAKE_EGRESS_EDGE=1 FAKE_EDGE_INTERNAL=true FAKE_EGRESS_EXTRA_NET=1
stack_refused "an egress proxy also on a network of no compose project" "is not part of compose project alpha-test" FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe FAKE_EGRESS_EXTRA_NET=1 FAKE_EXTRA_NET_PROJECT=
stack_refused "an egress proxy also on a NON-internal network of the same project" "is not part of compose project alpha-test" FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe FAKE_EGRESS_EXTRA_NET=1 FAKE_EXTRA_NET_PROJECT=alpha-test FAKE_EXTRA_NET_INTERNAL=false
prepare FAKE_EGRESS_MEMBER=fefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefe FAKE_EGRESS_EXTRA_NET=1 FAKE_EXTRA_NET_PROJECT=alpha-test
eq "an egress proxy on a third INTERNAL network of the same compose project is allowed" "$rc" "0"
stack_refused "a foreign container on a session's internal edge network" "must hold exactly nginx-proxy" FAKE_EDGE_INTERNAL=true FAKE_EDGE_EXTRA=ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff
stack_refused "a second member of the edge network (P1)" "must hold exactly nginx-proxy" FAKE_EDGE_EXTRA=ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff
stack_refused "php-fpm created from another configuration (P1)" "php-fpm .* was created from another configuration" FAKE_MODEL_PHP_HASH=9999999999999999999999999999999999999999999999999999999999999999
stack_refused "an inspect error is not an empty list" "docker inspect failed for php-fpm" FAKE_INSPECT_FAIL=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
stack_refused "a container without networks" "webserver .* has an empty network list" FAKE_EMPTY_NETS=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
stack_refused "php-fpm missing from the project" "no php-fpm container" FAKE_NO_PHP=1
stack_refused "the model has the mock simulator but no mock container runs" "runs no mock container" FAKE_MODEL_MOCK=1
prepare FAKE_MODEL_MOCK=1 FAKE_MOCK_CT=1
eq "the simulator in the model and running" "$rc" "0"
check "its attested address goes to the container env" grep -qx 'AUTOTEST_MOCK_ADDRESSES=172.30.0.9' "$P/.generated/test/data/playwright/autotest.env"
refused "a mock container without a private address" "the mock container has no private address" FAKE_MODEL_MOCK=1 FAKE_MOCK_CT=1 FAKE_MOCK_IP=8.8.8.8
prepare
check "no simulator: no mock address in the container env" test -z "$(grep AUTOTEST_MOCK "$P/.generated/test/data/playwright/autotest.env")"
# round 5 P6: the RUNNING shop's own database settings (parameters.php), not the container env
refused "the shop uses another schema" "the running shop uses database 'alpha_other_test'" FAKE_APP_DB='database_host=database\ndatabase_port=\ndatabase_name=alpha_other_test\ndatabase_prefix=ps_\n'
refused "the shop connects to another host" "connects to 'db.example.com'" FAKE_APP_DB='database_host=db.example.com\ndatabase_port=\ndatabase_name=alpha_test\ndatabase_prefix=ps_\n'
refused "the shop connects to another port" "connects to port '3307'" FAKE_APP_DB='database_host=database\ndatabase_port=3307\ndatabase_name=alpha_test\ndatabase_prefix=ps_\n'
refused "the shop uses another table prefix" "table prefix is 'xx_'" FAKE_APP_DB='database_host=database\ndatabase_port=\ndatabase_name=alpha_test\ndatabase_prefix=xx_\n'
refused "parameters.php unreadable" "the running shop uses database ''" FAKE_APP_DB=' '
# setup runs e2e only through the shared test framework: without its runner contract nothing is prepared
mv "$P/tests/test-framework/runner/contract.json" "$T/contract.json"
refused "no tests/test-framework (its runner contract)" "this project has no tests/test-framework (git submodule update --init tests/test-framework)"
mv "$T/contract.json" "$P/tests/test-framework/runner/contract.json"
# round 5 P7: a developer's .env / cached sessions in the directories mounted into the container
for dir in playwright test-framework; do
  printf 'BASE_URL=https://alpha.lt\n' > "$P/tests/$dir/.env"
  refused "a developer .env in tests/$dir" "tests/$dir/.env exists - it would be readable inside the e2e container"
  rm "$P/tests/$dir/.env"; mkdir -p "$P/tests/$dir/fixtures/.auth"
  refused "cached login sessions in tests/$dir" "tests/$dir/fixtures/.auth exists"
  rm -r "$P/tests/$dir/fixtures"; touch "$P/tests/$dir/.env.example"
done
prepare
eq "the committed .env.example is not a credential" "$rc" "0"
# the framework's target settings pass to the container env file only when the caller's environment sets them
OUTD="$P/.generated/test/data/playwright"
prepare 'AUTOTEST_MAIL_CHECK_URL=https://mail-check.example.test/{project}' AUTOTEST_STAGE_HOSTS=stage.example.test
eq "prepare with the framework's mail-check setting" "$rc" "0"
check "the stage hosts are E2E_STAGE_HOSTS only: no AUTOTEST_STAGE_HOSTS in autotest.env" test -z "$(grep STAGE_HOSTS "$OUTD/autotest.env")"
check "AUTOTEST_MAIL_CHECK_URL reaches autotest.env when set" grep -qxF 'AUTOTEST_MAIL_CHECK_URL=https://mail-check.example.test/{project}' "$OUTD/autotest.env"
check "an unset AUTOTEST_MAIL_CHECK_KEY is not written (no default)" test -z "$(grep AUTOTEST_MAIL_CHECK_KEY "$OUTD/autotest.env")"
prepare
check "nothing set => no mail-check settings in autotest.env" test -z "$(grep -E 'AUTOTEST_MAIL_CHECK' "$OUTD/autotest.env")"
refused "an active shop_url row on another domain (item 5)" "is not alpha.test.local - not the test copy" FAKE_SHOP_URL_BAD=1
refused "php-fpm can connect out" "can open a connection to the internet" FAKE_EGRESS=OPEN
refused "tf facts failing stops before any write" "tf facts could not measure the test copy" FAKE_TF_FAIL='no database'
check "  ... with tf's reason" grep -q 'tf facts: no database' <<<"$out"
mv "$P/tests/test-framework/runner/tf" "$T/tf.bak"
refused "a framework without runner/tf (older than test-framework-v2)" "tests/test-framework has no runner/tf"
mv "$T/tf.bak" "$P/tests/test-framework/runner/tf"
refused "web container without a private address" "no private address" FAKE_WEB_IP=8.8.8.8
# A server backup loaded as is keeps real addresses: the runner gives its two accounts @example.test ones itself.
prepare FAKE_BO_EMAIL=x@example.test.other.lt FAKE_FO_EMAIL=jonas@alpha.lt
eq "real account addresses are not a refusal" "$rc" "0"
check "the BO account gets employee<id>@example.test in the transaction" grep -q "SET email='employee1@example.test', passwd=" "$T/sql"
check "the FO account gets customer<id>@example.test in the transaction" grep -q "SET email='customer2@example.test', passwd=" "$T/sql"
check "the framework signs in with those addresses" grep -qx 'BO_USER=employee1@example.test' "$P/.generated/test/data/playwright/autotest.env"
check "single customer => no AUTOTEST_SHOPPER_POOL emitted" test -z "$(grep AUTOTEST_SHOPPER_POOL "$P/.generated/test/data/playwright/autotest.env")"
prepare FAKE_FO_IDS='2\n5\n9'
eq "multi-customer prepare: exit" "$rc" "0"
check "multi-customer pool updates extra shoppers with @example.test and FO_HASH" \
  test -n "$(grep "SET email='customer5@example.test', passwd=" "$T/sql")" -a -n "$(grep "SET email='customer9@example.test', passwd=" "$T/sql")"
check "multi-customer pool writes AUTOTEST_SHOPPER_POOL to autotest.env" \
  grep -qx 'AUTOTEST_SHOPPER_POOL=customer2@example.test,customer5@example.test,customer9@example.test' "$P/.generated/test/data/playwright/autotest.env"
got_pool="$(sh -c '. "$1"; load_autotest_env "$2" && printf %s "$AUTOTEST_SHOPPER_POOL"' sh "$RT/e2e-lib.sh" "$P/.generated/test/data/playwright/autotest.env")"
eq "load_autotest_env exports AUTOTEST_SHOPPER_POOL" "$got_pool" "customer2@example.test,customer5@example.test,customer9@example.test"
check "the shopper pool leaves a seeded test customer's own address alone" grep -q "c.email NOT LIKE '%@example.test' OR c.email=CONCAT('customer', c.id_customer, '@example.test') OR c.id_customer=2" "$T/sql"
check "single employee => no AUTOTEST_BO_POOL emitted" test -z "$(grep AUTOTEST_BO_POOL "$P/.generated/test/data/playwright/autotest.env")"
prepare FAKE_BO_IDS='1\n3\n4'
eq "multi-employee prepare: exit" "$rc" "0"
check "multi-employee pool gives extra SuperAdmins @example.test, BO_HASH and the primary's language" \
  test -n "$(grep "SET e.email='employee3@example.test', e.passwd='.*', e.id_lang=p.id_lang, e.default_tab=p.default_tab WHERE e.id_employee=3;" "$T/sql")" -a -n "$(grep "SET e.email='employee4@example.test'" "$T/sql")"
check "the employee pool leaves a seeded test employee's own address alone" grep -q "e.email NOT LIKE '%@example.test' OR e.email=CONCAT('employee', e.id_employee, '@example.test') OR e.id_employee=1" "$T/sql"
check "multi-employee pool writes AUTOTEST_BO_POOL to autotest.env" \
  grep -qx 'AUTOTEST_BO_POOL=employee1@example.test,employee3@example.test,employee4@example.test' "$P/.generated/test/data/playwright/autotest.env"
check "without a gatoken column the pool's UPDATE names none" test -z "$(grep "gatoken=''" "$T/sql")"
got_pool="$(sh -c '. "$1"; load_autotest_env "$2" && printf %s "$AUTOTEST_BO_POOL"' sh "$RT/e2e-lib.sh" "$P/.generated/test/data/playwright/autotest.env")"
eq "load_autotest_env exports AUTOTEST_BO_POOL" "$got_pool" "employee1@example.test,employee3@example.test,employee4@example.test"
prepare FAKE_BO_IDS='1\n3' FAKE_GATOKEN=1
check "a shop with the gatoken column: the pool's employees lose their 2FA token" grep -q "e.default_tab=p.default_tab, e.gatoken='' WHERE e.id_employee=3;" "$T/sql"
refused "INTEGRATIONS_ENABLED in the environment" "INTEGRATIONS_ENABLED is set" INTEGRATIONS_ENABLED=couriers
write_test_env 'INTEGRATIONS_ENABLED="couriers"'
refused "INTEGRATIONS_ENABLED in env/test.env" 'INTEGRATIONS_ENABLED="couriers"'
write_test_env; sed -i 's/alpha_test/alpha/' "$P/env/test.env"
refused "not a *_test database" "is not a \*_test database"
write_test_env; sed -i 's/alpha.test.local/alpha.lt/' "$P/env/test.env"
refused "not a *.test.local domain" "is not a \*.test.local domain"
write_test_env
prepare FAKE_RATELIMIT='/var/www/html/var/cache/prod/ratelimit\n/var/www/html/var/cache/test/ratelimit\n'
check "cleared rate-limit counters are named" grep -qF "cleared the shop's rate-limit counters: /var/www/html/var/cache/prod/ratelimit /var/www/html/var/cache/test/ratelimit" <<<"$out"
prepare FAKE_RATELIMIT_FAIL=1
check "a failed clearing is said and stops nothing" test "$rc" = 0 -a -n "$(grep -F "rate-limit counters (var/cache/*/ratelimit) could not be cleared" <<<"$out")"
prepare FAKE_HTTP=000
check "a failing warm-up is reported, not hidden (C6)" test "$rc" = 4 -a -n "$(grep "answered '000'" <<<"$out")"
check "  ... with what the shop said (here: nothing)" grep -q "the shop's answer: (an empty body)" <<<"$out"
# A 500: the body's exception message and the shop's error log lines of the warm-up, trimmed and without secrets (the
# database password env/test.env gives, a token in the log line); the answer's body is a temporary file, removed.
mkdir -p "$T/tmpd"
prepare TMPDIR="$T/tmpd" FAKE_HTTP=500 \
  FAKE_BODY='<html><head><style>h1{}</style></head><body><h1 class="break-long-words exception-message">Access denied for pw-$x &amp; more</h1><p>trace</p></body></html>' \
  FAKE_SHOP_LOG='prod-2026-12-08.log: [2026-12-08] request.CRITICAL: Uncaught PHP Exception Boom: "token=abc123def" at x.php\n'
check "a 500 is refused with exit 4" test "$rc" = 4 -a -n "$(grep "answered '500' - the database is prepared, but the shop is not serving (what it said is above)" <<<"$out")"
check "  ... naming the body's exception message, its HTML and the password gone" \
  grep -qF "the shop's answer: Access denied for [redacted] & more" <<<"$out"
check "  ... and the shop's CRITICAL line of the warm-up, a token in it redacted" \
  grep -qF '  prod-2026-12-08.log: [2026-12-08] request.CRITICAL: Uncaught PHP Exception Boom: "token=[redacted]" at x.php' <<<"$out"
check "  ... the log read by php-fpm, from when the warm-up began" grep -qxE '[0-9]{10}' "$T/log.shoplog"
check "  ... no secret in the output" test -z "$(grep -F 'pw-$x' <<<"$out")$(grep -F abc123def <<<"$out")"
check "  ... and the kept body removed" test -z "$(ls -A "$T/tmpd")"
prepare FAKE_HTTP=502 FAKE_BODY='Bad Gateway'
check "a page without an exception: its text, and no log line said so" \
  test -n "$(grep -F "the shop's answer: Bad Gateway" <<<"$out")" -a -n "$(grep -F "the shop's var/logs got no ERROR or CRITICAL line during the warm-up" <<<"$out")"
prepare FAKE_HTTP=200 FAKE_BODY='<html><body><h1>Shop</h1></body></html>'
check "a healthy 200 HTML warm-up passes" test "$rc" = 0
prepare FAKE_HTTP=200 FAKE_BODY='<html><body><b>Fatal error</b>: Uncaught Error: broken pw-$x in /var/www/html/x.php:7</body></html>'
check "a 200 with a PHP Fatal error in the body is refused with exit 4 and redacted" \
  test "$rc" = 4 -a -n "$(grep -F "the shop's answer: Fatal error : Uncaught Error: broken [redacted]" <<<"$out")" -a -z "$(grep -F 'pw-$x' <<<"$out")"
prepare FAKE_HTTP=200 FAKE_BODY='<div>[PrestaShopException] Invalid configuration</div>'
check "a 200 with [PrestaShopException] in the body is refused with exit 4" \
  test "$rc" = 4 -a -n "$(grep -F "the shop's answer: [PrestaShopException] Invalid configuration" <<<"$out")"

# ══ make autotest-prepare in a Server OPS test session (session-autotest-v1) ═══════════════════════════
# setup's reading of ENV=test (make autotest-context) names the session's own specs, trusted framework, state directory
# and project view; nothing is published (TEST_HOST_ROUTE=off).
S="$T/session"; ST="$P/.generated/test/autotest"
mkdir -p "$S/tests" "$S/framework/runner" "$S/view"
cp "$FIX/tf-contract.json" "$S/framework/runner/contract.json"
cp "$FAKES/tf" "$S/framework/runner/tf"
SESSION_VARS=(FAKE_SESSION=on FAKE_HOST_ROUTE=off FAKE_TESTS="$S/tests" FAKE_FRAMEWORK="$S/framework" FAKE_STATE="$ST"
              FAKE_TF_PROJECT="$S/view")
write_test_env; sed -i '/LOCALHOST_PORT_SSL/d' "$P/env/test.env"
rm -f "$OUTD/autotest.env" "$OUTD/facts.json" "$OUTD/stack.attest"
prepare "${SESSION_VARS[@]}"
eq "session prepare: exit" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
eq "session: autotest.env in the host-only state directory, 0600" "$(stat -c %a "$ST/autotest.env" 2>/dev/null)" "600"
check "session: the attestation and the facts there too" test -s "$ST/stack.attest" -a -s "$ST/facts.json"
check "session: nothing in the data directory the Playwright container writes" test ! -e "$OUTD/autotest.env" -a ! -e "$OUTD/facts.json" -a ! -e "$OUTD/stack.attest"
check "session: fresh accounts in the transaction" grep -q "SET email='employee1@example.test', passwd=" "$T/sql"
# The accounts as session-env.cjs reads them (a run without this prepare's results, after a later prepare stopped and
# removed them, ts-3b732d6aee52): the data set's password and a marker of after-import/test 010's shape.
check "session: both accounts keep the data set's password" test "$(sort -u "$T/log.bcrypt")" = dev12345 -a "$(grep -c '' "$T/log.bcrypt")" = 2
check "session: autotest.env gives the same password" test "$(grep -E '^(BO|FO)_PASSWORD=' "$ST/autotest.env" | sort | tr '\n' ' ')" = "BO_PASSWORD=dev12345 FO_PASSWORD=dev12345 "
SESSION_MARKER="$(sed -n "s/.*lastname='\(Autotest[a-z]*\)'.*/\1/p" "$T/sql")"
check "session: a fresh marker of 010's shape (Autotest + 16 of a-p)" grep -qxE 'Autotest[a-p]{16}' <<<"$SESSION_MARKER"
check "session: autotest.env names that marker" grep -qx "AUTOTEST_TIE_MARKER=$SESSION_MARKER" "$ST/autotest.env"
SESSION_PREPARED_ENV="$(grep -E '^(BO_USER|BO_PASSWORD|FO_USER|FO_PASSWORD|AUTOTEST_TIE_MARKER)=' "$ST/autotest.env" | sort)"
check "session: the session's framework measures the session's project view" grep -qx -- "$S/view" "$T/log.tf"
check "session: the shop's rate-limit counters cleared in its php-fpm" test "$(grep -c 'name ratelimit' "$T/log.ratelimit")" = 1
check "session: no npm container (make e2e-install installed the packages)" test -z "$(grep 'run --rm' "$T/log")"
check "session: warm-up inside the network, from php-fpm to nginx-proxy's attested address" \
  grep -q -- '--resolve alpha.test.local:443:172.30.0.7 .*https://alpha.test.local/$' "$T/log.curl"
check "session: the warm-up follows the shop's redirects (/ answers its language page)" grep -q -- '-L --max-redirs 5 --resolve alpha.test.local:443' "$T/log.curl"
check "session: the BO login page warmed up too" grep -q 'https://alpha.test.local/admintestas/login$' "$T/log.curl"
check "session: no curl on the host (nothing is published)" test -z "$(grep -v 'resolve alpha.test.local:443:172.30.0.7' "$T/log.curl")"
prepare "${SESSION_VARS[@]}" FAKE_HTTP=503 FAKE_BODY='<b>Fatal error</b>: Uncaught Error: Class "Foo" not found in /var/www/html/x.php:12'
check "session: a failing warm-up inside the network is reported" test "$rc" = 4 -a -n "$(grep "https://alpha.test.local/ answered '503'" <<<"$out")"
check "session: with the PHP error its body names" grep -qF "the shop's answer: Fatal error : Uncaught Error: Class \"Foo\" not found in /var/www/html/x.php:12" <<<"$out"
prepare "${SESSION_VARS[@]}"
printf 'X=1\n' > "$S/tests/.env"
refused "session: a .env in the session's specs" "$S/tests/.env exists" "${SESSION_VARS[@]}"
rm "$S/tests/.env"
check "session: a refused prepare leaves no earlier state a run would take for proven" test ! -e "$ST/autotest.env" -a ! -e "$ST/stack.attest"
mv "$S/framework/runner/contract.json" "$T/contract.json"
refused "session: the session's framework without its runner contract" "this project has no tests/test-framework" "${SESSION_VARS[@]}"
mv "$T/contract.json" "$S/framework/runner/contract.json"
prepare FAKE_CONTEXT_FAIL='ENV=test: image(s) of the current fingerprint not built on this machine: alpha-php-fpm-local-s1; run make build ENV=test'
check "a missing image stops at once, naming make build ENV=test" test "$rc" = 2 -a -n "$(grep 'run make build ENV=test' <<<"$out")"
check "  ... before any docker call" test -z "$(cat "$T/log")"
write_test_env
prepare FAKE_HOST_ROUTE=off
eq "TEST_HOST_ROUTE=off outside a session: prepared" "$rc" "0"
check "  ... and warmed up inside the network" grep -q -- '--resolve alpha.test.local:443:172.30.0.7' "$T/log.curl"
prepare
eq "back to the developer's prepare" "$rc" "0"

# ══ make autotest-e2e: checked right BEFORE and right AFTER the run (rounds 4-5, P1/P2) ═══════════════
prepare FAKE_ONEOFF=1
eq "a stopped one-off container with NO config-hash label keeps its columns (round 6 B3)" "$rc" "0"
check "  ... and is attested with its empty fields" grep -qE '^playwright e{64} - -$' "$P/.generated/test/data/playwright/stack.attest"
prepare
eq "prepare before the launcher" "$rc" "0"
ATT="$P/.generated/test/data/playwright/stack.attest"
eq "attestation 0600" "$(stat -c %a "$ATT")" "600"
check "attestation: both network ids, then every container INCLUDING nginx-proxy with id + config hash + address" \
  test "$(cut -d' ' -f1 "$ATT" | tr '\n' ' ')" = "network network database nginx-proxy php-fpm webserver " -a -n "$(grep -E '^php-fpm b{64} 6{64} 172\.30\.0\.4$' "$ATT")"
GDIR="$P/tests/playwright/.autotest-run"
launch() {
  : > "$T/log"; : > "$T/log.make"; rm -f "$T/log.state"; rm -rf "$GDIR"; rm -f "$P"/.generated/test/data/playwright/RUN-INVALID-*
  out="$(env -i PATH="$T/bin:/usr/bin:/bin" HOME="$T" FAKE_LOG="$T/log" FAKE_SQL="$T/sql" FAKE_SOCK="$SOCK" AUTOTEST_PROJECT_ROOT="$P" "$@" bash "$LIB/autotest-e2e" --read-only tests/sanity 2>&1)"
  rc=$?
}
launch
eq "launcher: unchanged stack, run, unchanged after => the run's own exit code" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
RID="$(sed -n 's/.*--run-id \([0-9a-f]*\) .*/\1/p' "$T/log.make")"
check "make e2e with a fresh 32-hex run id, the invoking user as owner and the arguments" \
  grep -qxE "make e2e cmd=sh /e2e/config/run-e2e.sh --run-id [0-9a-f]{32} --owner $(id -u):$(id -g) --read-only tests/sanity" "$T/log.make"
check "the run's grant existed while the run started" grep -qx "grant-present $RID" "$T/log.make"
check "and is gone after it (trap)" test -z "$(ls -A "$GDIR" 2>/dev/null)"
check "launcher pins the verified socket too" test -z "$(grep -v '^context ' "$T/log" | grep -v "^-H unix://$SOCK ")"
check "stack_check ran again AFTER the run" test "$(grep -c '^-H unix://[^ ]* ps -a' "$T/log")" = 2
launch
check "a second run gets another run id" test "$(sed -n 's/.*--run-id \([0-9a-f]*\) .*/\1/p' "$T/log.make")" != "$RID"
launch FAKE_E2E_RC=1
eq "a failing run keeps its exit code when nothing changed" "$rc" "1"
launch
check "without report=add make e2e gets no report= (a new report, as before)" test -z "$(grep 'report=' "$T/log.make")"
launch AUTOTEST_REPORT=add
check "report=add: make e2e gets report=add (it checks the report and the framework before Docker)" \
  grep -qxE "make e2e cmd=sh /e2e/config/run-e2e.sh --run-id [0-9a-f]{32} --owner $(id -u):$(id -g) --read-only tests/sanity report=add" "$T/log.make"
check "without workers= make e2e gets no run_env= (the project's default)" test -z "$(grep 'run_env=' "$T/log.make")"
launch AUTOTEST_RUN_WORKERS=3
check "workers=3: make e2e gets the run's AUTOTEST_WORKERS (the container is sized for it)" \
  grep -qxE "make e2e cmd=sh /e2e/config/run-e2e.sh --run-id [0-9a-f]{32} --owner $(id -u):$(id -g) --read-only tests/sanity run_env=AUTOTEST_WORKERS=3" "$T/log.make"
launch FAKE_DURING_RUN='FAKE_PHP_ID=eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee'
check "php-fpm recreated DURING the run => RUN INVALID, exit 3, a marker next to the results" \
  test "$rc" = 3 -a -n "$(grep 'RUN INVALID' <<<"$out")" -a -n "$(ls "$P"/.generated/test/data/playwright/RUN-INVALID-*.txt 2>/dev/null)"
launch FAKE_DURING_RUN='FAKE_PHP_HASH=9999999999999999999999999999999999999999999999999999999999999999'
check "a dependency recreated from another configuration by compose run => RUN INVALID" test "$rc" = 3 -a -n "$(grep 'RUN INVALID' <<<"$out")"
launch FAKE_DURING_RUN='FAKE_PHP_NETS="alpha-test-network other-internal"'
check "php-fpm on a second network after the run => RUN INVALID" test "$rc" = 3
launch_refused() { local name="$1" why="$2"; shift 2; launch "$@"; if [ "$rc" != 0 ] && ! grep -q '^make e2e' "$T/log.make" && [ -z "$(ls -A "$GDIR" 2>/dev/null)" ] && grep -q -- "$why" <<<"$out"; then ok; else no "$name (rc=$rc): $out"; fi; }
launch_refused "php-fpm recreated since prepare (new id)" "changed since make autotest-prepare" FAKE_PHP_ID=eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee
launch_refused "php-fpm moved to another address" "changed since make autotest-prepare" FAKE_PHP_IP=172.30.0.44
launch_refused "php-fpm now also on another internal network" "allowed exactly" FAKE_PHP_NETS="alpha-test-network other-internal"
launch_refused "php-fpm's configuration changed" "created from another configuration" FAKE_PHP_HASH=9999999999999999999999999999999999999999999999999999999999999999
launch_refused "an inspect error at run time" "docker inspect failed" FAKE_INSPECT_FAIL=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
launch_refused "the network is no longer internal" "is not an internal network" FAKE_INTERNAL=false
launch_refused "php-fpm can connect out at run time" "can open a connection" FAKE_EGRESS=OPEN
launch_refused "the remote context at run time" "no verified local Docker endpoint" DOCKER_CONTEXT=remote
launch_refused "report= with another value than add" "is not add" AUTOTEST_REPORT=new
launch_refused "workers= outside 1..8" "is not 1..8" AUTOTEST_RUN_WORKERS=9
mv "$ATT" "$ATT.bak"; launch_refused "no attestation" "run make autotest-prepare first"; mv "$ATT.bak" "$ATT"
printf 'X=1\n' > "$P/tests/playwright/.env"; launch_refused "a developer .env at run time (P7)" "playwright/.env exists"; rm "$P/tests/playwright/.env"
printf 'X=1\n' > "$P/tests/test-framework/.env"
launch_refused "a developer .env in tests/test-framework at run time" "test-framework/.env exists"; rm "$P/tests/test-framework/.env"

# ══ config/playwright/run-e2e.sh against fakes ═══════════════════════════════════════════════════
# /e2e/tests = $E/tests (the project's tests/playwright), /e2e/framework = $F (tests/test-framework with its runner
# contract). The contract is read by tf-contract.cjs with the REAL node (the fake node hands it on); the rest is faked.
REAL_NODE="$(command -v node)" || { echo "autotest scripts: run-e2e.sh needs node (its contract reader)"; exit 1; }
E="$T/e2e"; D="$E/data"; F="$E/framework"
mkdir -p "$E/tests/fixtures/.auth" "$E/tests/node_modules/x" "$D/node_modules/dotenv" "$D/node_modules/mysql2" "$E/bin" "$E/realbin" \
  "$F/runner" "$F/kit/scripts" "$F/kit/fixtures/.auth" "$F/tools/report" "$F/.git" "$F/node_modules/leftpad" "$F/reports"
printf "export const alpha = { key: 'alpha' };\n" > "$E/tests/shop.ts"
printf 'LIVE_SECRET=1\n' > "$E/tests/.env"; printf 'LIVE_SECRET=1\n' > "$F/.env"; printf 'X=1\n' > "$F/kit/.env.local"
cp "$FIX/tf-contract.json" "$F/runner/contract.json"
touch "$F/kit/playwright.config.ts" "$F/kit/playwright.unit.config.ts" "$F/tools/report/playwright-reporter.ts"
cp "$FIX/package-lock.json" "$E/tests/"; sha256sum "$E/tests/package-lock.json" | cut -d' ' -f1 > "$D/node_modules/.autotest-lock.sha256"
printf 'FO_USER=qa@example.test\nFO_PASSWORD=Fo-1\nAUTOTEST_MAIL_CHECK_URL=https://mail-check.example.test/{project}\n' > "$D/autotest.env"
# the attestation as make autotest-prepare writes it, and a grant per run in the READ-ONLY tests dir
printf 'network alpha-test-network %s\nnetwork alpha-test-edge %s\ndatabase %s %s 172.30.0.3\nphp-fpm %s %s 172.30.0.4\nwebserver %s %s 172.30.0.5\n' \
  "$(printf '1%.0s' $(seq 64))" "$(printf '2%.0s' $(seq 64))" "$(printf 'a%.0s' $(seq 64))" "$(printf '5%.0s' $(seq 64))" \
  "$(printf 'b%.0s' $(seq 64))" "$(printf '6%.0s' $(seq 64))" "$(printf 'c%.0s' $(seq 64))" "$(printf '7%.0s' $(seq 64))" > "$D/stack.attest"
ASHA="$(sha256sum "$D/stack.attest" | cut -d' ' -f1)"
GRANT_AGE=0   # seconds; "none" = no grant file
GRANT_FOR=""  # the run id written INTO the grant (default: the run's own)
ln -s "$FAKES/node" "$E/bin/node"; ln -s "$FAKES/playwright" "$E/bin/playwright"; ln -s "$REAL_NODE" "$E/realbin/node"
WP="$D/work/playwright"; TFW="$D/work/test-framework"
CFG="$TFW/kit/playwright.config.ts"; UCFG="$TFW/kit/playwright.unit.config.ts"; REP="$TFW/tools/report/playwright-reporter.ts"
RUNTARGET="$TFW/kit/scripts/run-target.mjs"
# /e2e/manifest = $E/manifest: the manifest make e2e stages (empty: the project has no tests/project.json).
mkdir -p "$E/manifest"
ENVIRON=(E2E_SHOP=alpha E2E_CONFIG_DIR="$RT" E2E_TESTS_DIR="$E/tests" E2E_FRAMEWORK_DIR="$F" E2E_MANIFEST_DIR="$E/manifest"
         PLAYWRIGHT_DATA_DIR="$D" FAKE_LOG="$T/elog")
# e2e [VAR=value ...] [script args ...]: a fresh run id + its grant unless GRANT_AGE=none
e2e() {
  local vars=() args=() a
  for a in "$@"; do if [[ "$a" =~ ^[A-Z_0-9]+= ]]; then vars+=("$a"); else args+=("$a"); fi; done
  : > "$T/elog"; : > "$T/elog.probe"
  mkdir -p "$D/work"; touch "$D/work/SENTINEL"
  RUNID="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
  rm -rf "$E/tests/.autotest-run"; mkdir -p "$E/tests/.autotest-run"
  [ "$GRANT_AGE" = none ] || printf 'run %s\ncreated %s\nattestation %s\n' "${GRANT_FOR:-$RUNID}" "$(( $(date +%s) - GRANT_AGE ))" "$ASHA" > "$E/tests/.autotest-run/$RUNID"
  out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME="$T" "${ENVIRON[@]}" SELENIUM_REMOTE_URL=http://127.0.0.1:9/ "${vars[@]}" sh "$RT/run-e2e.sh" --run-id "$RUNID" "${args[@]}" 2>&1)"
  rc=$?
}
e2e AUTOTEST_READ_ONLY=1 PROJECT_TEST_DIR=/x
eq "run-e2e: full run exit" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
check "isolated gate 1 from the contract: hygiene with its grep, the kit's unit config" \
  grep -qF -- "playwright test --config=$UCFG --reporter=line,$RT/gate-report.cjs --timeout=120000 networkHygiene.unit.spec.ts mailSafety.unit.spec.ts --grep=network hygiene|route.continue|imports a value from @playwright/test|AUTOTEST_TARGET=" "$T/elog"
check "isolated gate 2: the image's own confinement + private-field suites (items 8, F11), the contract's specs in order" \
  grep -qF -- "playwright test --config=$UCFG --reporter=line,$RT/gate-report.cjs --timeout=120000 confinementProxy.unit.spec.ts confinement.browser.unit.spec.ts isolatedWiring.unit.spec.ts isolatedBypass.unit.spec.ts runTarget.unit.spec.ts targetGrant.unit.spec.ts|" "$T/elog"
order="$(grep -E '^playwright test' "$T/elog" | sed -E 's/^playwright test --config=[^ ]* --reporter=line,[^ ]*\/gate-report\.cjs --timeout=120000 ([^ |]+).*/\1/; s/^playwright test --forbid-only --config=[^ ]*kit\/playwright\.config\.ts .*/SUITE/' | tr '\n' ' ')"
eq "the gates in the contract's order, before the suite" "$order" "networkHygiene.unit.spec.ts confinementProxy.unit.spec.ts SUITE "
check "the gates write no unified report (their report goes to the console)" test -z "$(grep 'unit.config.ts' "$T/elog" | grep -v '|TF_REPORT=::|')"
check "the run grant is recorded as consumed" test -e "$D/.consumed-runs/$RUNID"
check "the host attestation for the framework names this run and the attestation hash (F8)" grep -q "\"runId\":\"$RUNID\".*\"attestationSha256\":\"$ASHA\"" "$D/work/.host-attestation.json"
check "SELENIUM_REMOTE_URL never reaches playwright (P7/F4)" test -z "$(grep -F 'SELENIUM=http' "$T/elog")"
check "every attested service is resolved from inside" test "$(grep -c '^probe dns ' "$T/elog.probe")" = 3 -a -n "$(grep -x 'probe dns php-fpm 172.30.0.4' "$T/elog.probe")"
check "egress probed with the FIXED public targets" grep -qx 'probe egress 1.1.1.1:443 8.8.8.8:53 --name example.com' "$T/elog.probe"
check "then the full run: no tf.config.ts => the kit's config, list + the unified reporter, in the framework's cwd" \
  grep -qF "playwright test --forbid-only --config=$CFG --workers=1 --reporter=list,$REP --output=$D/results/test-output --grep-invert=" "$T/elog"
check "developer machine: the workers setup sized the container for (nothing given => 1)" grep -q -- "^playwright test --forbid-only --config=$CFG --workers=1 " "$T/elog"
check "isolated, SHOP_CONFIG_DIR=<work>/playwright, no project spec dir, inherited read-only switch dropped, project packages" \
  grep -q "^playwright test --forbid-only --config=$CFG.*|AUTOTEST_TARGET=test|SHOP_CONFIG_DIR=$WP|AUTOTEST_READ_ONLY=|PROJECT_TEST_DIR=|FO_PASSWORD=Fo-1|.*|NODE_PATH=$D/node_modules|.*|PWD=$TFW|TF_REPORT=$D/report:0:e2e|" "$T/elog"
e2e 'E2E_STAGE_HOSTS=*.hosting.example shop.other.example'
check "developer run: the project's E2E_STAGE_HOSTS (from the autotest overlay) reaches the suite unchanged" \
  grep -q "^playwright test --forbid-only --config=$CFG.*|E2E_STAGE_HOSTS=\*.hosting.example shop.other.example|TF_RESOLVED=$" "$T/elog"
printf 'AUTOTEST_STAGE_HOSTS=stage.example.test\n' >> "$D/autotest.env"; e2e
check "AUTOTEST_STAGE_HOSTS is not a known autotest.env key any more (E2E_STAGE_HOSTS only)" test "$rc" != 0 -a -n "$(grep "unexpected key 'AUTOTEST_STAGE_HOSTS'" <<<"$out")"
sed -i '/^AUTOTEST_STAGE_HOSTS=/d' "$D/autotest.env"
check "work copy: <work>/playwright (the project's tests) next to <work>/test-framework" \
  test -f "$WP/shop.ts" -a -f "$TFW/runner/contract.json" -a -f "$CFG" -a ! -e "$D/work/shop.ts" -a ! -e "$D/work/framework"
check "no .git, node_modules, reports, .autotest-run in the work copy" \
  test ! -e "$TFW/.git" -a ! -e "$TFW/node_modules" -a ! -e "$TFW/reports" -a ! -e "$WP/node_modules" -a ! -e "$WP/.autotest-run"
check "no developer .env / sessions from either tree in the work copy" \
  test -z "$(find "$D/work" \( -name '.env*' -o -name .auth \) -print)"
eq "results directory is private (umask 077)" "$(stat -c %a "$D/results")" "700"
e2e
check "no manifest staged, no facts: no <work>/project.json, no TF_FACTS" \
  test ! -e "$D/work/project.json" -a ! -e "$D/work/facts.json" -a -n "$(grep "^playwright test --forbid-only --config=$CFG.*|TF_FACTS=|MANIFEST=|" "$T/elog")"
# test-framework-v2: the staged manifest next to the tests, where the kit reads it (<SHOP_CONFIG_DIR>/../project.json);
# a developer's facts (make autotest-prepare's tf facts, in the data dir) as TF_FACTS - never the caller's value
MANI='{"schema": 1, "seeds": ["core"]}'
printf '%s\n' "$MANI" > "$E/manifest/project.json"
printf '{"prestashop": {"version": "9.0.2"}}\n' > "$D/facts.json"
e2e TF_FACTS=/elsewhere/facts.json
eq "a run with a staged manifest and facts" "$rc" "0"
check "<work>/project.json is the staged manifest, byte for byte" cmp -s "$E/manifest/project.json" "$D/work/project.json"
check "<work>/facts.json is make autotest-prepare's facts" cmp -s "$D/facts.json" "$D/work/facts.json"
check "the suite: TF_FACTS = the work copy's facts (not the caller's), the manifest at <SHOP_CONFIG_DIR>/../project.json" \
  test -n "$(grep "^playwright test --forbid-only --config=$CFG.*|SHOP_CONFIG_DIR=$WP|" "$T/elog" | grep -F "|TF_FACTS=$D/work/facts.json|MANIFEST=$MANI|")"
check "the unit gates see the same" test -n "$(grep "^playwright test --config=$UCFG" "$T/elog" | grep -F "|TF_FACTS=$D/work/facts.json|MANIFEST=$MANI|")"
check "the work copy's files are private (umask 077)" test "$(stat -c %a "$D/work/project.json")$(stat -c %a "$D/work/facts.json")" = 600600
e2e --read-only
check "  ... in the read-only check too" test -n "$(grep "^node $RUNTARGET @deploy" "$T/elog" | grep -F "|TF_FACTS=$D/work/facts.json|MANIFEST=$MANI|")"
mv "$E/manifest/project.json" "$T/manifest.json"; ln -s "$T/manifest.json" "$E/manifest/project.json"; e2e
check "a staged manifest that is a link => refused" test "$rc" = 2 -a -n "$(grep 'manifest/project.json is a link - refusing' <<<"$out")" -a -z "$(grep -- "--config=$CFG" "$T/elog")"
rm "$E/manifest/project.json"; mkdir "$E/manifest/project.json"; e2e
check "a staged manifest that is not a regular file => refused" test "$rc" = 2 -a -n "$(grep 'is not a regular file - refusing' <<<"$out")"
rmdir "$E/manifest/project.json"; mv "$T/manifest.json" "$E/manifest/project.json"
mv "$D/facts.json" "$T/facts.json"; ln -s "$T/facts.json" "$D/facts.json"; e2e
check "facts that are a link => refused" test "$rc" = 2 -a -n "$(grep 'facts.json is a link - refusing' <<<"$out")"
rm "$D/facts.json"; mv "$T/facts.json" "$D/facts.json"
# test-framework-v3: the shared suites tf resolve selected on the host (make e2e, in the data dir) as TF_RESOLVED - never
# the caller's value; none in the data dir: none in the work copy, no TF_RESOLVED (the kit then runs no shared suite)
e2e
check "no resolution in the data dir: no <work>/resolved.json, no TF_RESOLVED" \
  test ! -e "$D/work/resolved.json" -a -n "$(grep "^playwright test --forbid-only --config=$CFG" "$T/elog" | grep -E '[|]TF_RESOLVED=$')"
printf '{"schema": 1, "cases": []}\n' > "$D/resolved.json"
e2e TF_RESOLVED=/elsewhere/resolved.json
eq "a run with a resolution" "$rc" "0"
check "<work>/resolved.json is make e2e's resolution, private" test "$(cmp -s "$D/resolved.json" "$D/work/resolved.json" && stat -c %a "$D/work/resolved.json")" = 600
check "the suite: TF_RESOLVED = the work copy's resolution (not the caller's)" \
  test -n "$(grep "^playwright test --forbid-only --config=$CFG" "$T/elog" | grep -F "|TF_RESOLVED=$D/work/resolved.json")"
mv "$D/resolved.json" "$T/resolved.json"; ln -s "$T/resolved.json" "$D/resolved.json"; e2e
check "a resolution that is a link => refused" test "$rc" = 2 -a -n "$(grep 'resolved.json is a link - refusing' <<<"$out")"
rm "$D/resolved.json"; mv "$T/resolved.json" "$D/resolved.json"
e2e E2E_MANIFEST_DIR="$E/not-mounted"
check "no manifest mount => refused before anything is deleted (the kit would check fewer sentinels)" \
  test "$rc" = 2 -a -e "$D/work/SENTINEL" -a ! -s "$T/elog" -a -n "$(grep 'not-mounted is not mounted' <<<"$out")"
e2e --read-only
check "read-only goes through the contract's run-target with the declared @deploy tag and the unified reporter" \
  grep -qF "node $RUNTARGET @deploy --read-only -- --forbid-only --config=$CFG --workers=1 --reporter=list,$REP --output=$D/results/test-output|" "$T/elog"
mkdir -p "$E/tests/specs/checkout"; printf 'import { test } from "@tf/kit/fixtures";\n' > "$E/tests/specs/checkout/pay.spec.ts"
e2e files=specs/checkout/pay.spec.ts
check "the project's own specs (tests/playwright/specs/**/*.spec.ts) run as the framework's project, from the work copy" \
  grep -q "^playwright test --forbid-only --config=$CFG.*specs/checkout/pay.spec.ts|AUTOTEST_TARGET=test|SHOP_CONFIG_DIR=$WP|AUTOTEST_READ_ONLY=|PROJECT_TEST_DIR=$WP/specs|" "$T/elog"
e2e --read-only
check "  ... in the read-only check too" grep -q "^node $RUNTARGET @deploy.*|PROJECT_TEST_DIR=$WP/specs|" "$T/elog"
rm -r "$E/tests/specs"
printf 'export default {};\n' > "$E/tests/tf.config.ts"
e2e
check "the project's tf.config.ts (e2e.projectConfig) wins over the kit's config" grep -qF "playwright test --forbid-only --config=$WP/tf.config.ts --workers=1 --reporter=list,$REP " "$T/elog"
# A developer's run: make autotest-e2e workers=N reaches the container as AUTOTEST_WORKERS; the project default else.
e2e AUTOTEST_WORKERS=3
check "developer machine: the run's AUTOTEST_WORKERS=3 => --workers=3" grep -q -- "^playwright test --forbid-only --config=$WP/tf.config.ts --workers=3 " "$T/elog"
e2e AUTOTEST_WORKERS_DEFAULT=2
check "developer machine: the project default AUTOTEST_WORKERS_DEFAULT=2 => --workers=2" grep -q -- "^playwright test --forbid-only --config=$WP/tf.config.ts --workers=2 " "$T/elog"
# The container is sized for AUTOTEST_WORKERS: the specs' own --workers / -j would outgrow it.
for a in --workers=4 --workers -j2 -j; do
  e2e "$a" 4
  if [ "$rc" = 2 ] && [ ! -s "$T/elog" ] && grep -q "refusing $a: the workers are AUTOTEST_WORKERS" <<<"$out"; then ok; else no "a spec argument $a was accepted (rc=$rc): $out"; fi
done
e2e --read-only
check "  ... in the read-only check too" grep -qF "node $RUNTARGET @deploy --read-only -- --forbid-only --config=$WP/tf.config.ts " "$T/elog"
rm "$E/tests/tf.config.ts"
rm "$E/tests/shop.ts"; mkdir -p "$E/tests/alpha"; touch "$E/tests/alpha/alpha.ts"
e2e
check "no tests/playwright/shop.ts => refused (the older <shop>/<shop>.ts is not read)" test "$rc" = 2 -a -n "$(grep 'no shop config' <<<"$out")"
rm -r "$E/tests/alpha"; printf "export const alpha = { key: 'alpha' };\n" > "$E/tests/shop.ts"
mv "$F/runner/contract.json" "$T/contract.json"; e2e; mv "$T/contract.json" "$F/runner/contract.json"
check "no tests/test-framework (its runner contract) => refused before anything is deleted" \
  test "$rc" = 2 -a -e "$D/work/SENTINEL" -a ! -s "$T/elog" -a -n "$(grep 'this project has no tests/test-framework (git submodule update --init tests/test-framework); setup runs e2e only through the shared test framework' <<<"$out")"
# contracts this setup does not run: refused before anything is deleted or run
tf_contract() { python3 -c 'import json, sys; c = json.load(open(sys.argv[1])); exec(sys.argv[2]); json.dump(c, open(sys.argv[3], "w"))' "$FIX/tf-contract.json" "$1" "$F/runner/contract.json"; }
for change in 'c["contract"] = "tf-runner/2"' 'c["setupCapability"] = "test-framework-v1"' 'c["e2e"]["config"] = "../x/playwright.config.ts"' \
              'c["e2e"]["unitGates"]["isolated"] = []' 'c["e2e"]["unitGates"]["external"][0]["specs"] = ["a b"]' \
              'c["e2e"]["unitGates"]["isolated"][0]["grep"] = "a\nb"' 'c["dependencies"]["required"] = ["$(id)"]'; do
  tf_contract "$change"; e2e
  if [ "$rc" = 2 ] && [ -e "$D/work/SENTINEL" ] && grep -q 'is not a contract this setup runs' <<<"$out" && [ ! -s "$T/elog" ]; then ok; else no "contract change accepted [$change] (rc=$rc): $out"; fi
done
printf '{not json' > "$F/runner/contract.json"; e2e
check "an unreadable contract => refused" test "$rc" = 2 -a -n "$(grep 'not readable JSON' <<<"$out")"
tf_contract 'c["dependencies"]["lock"] = "runner/package-lock.json"'; e2e
eq "a contract that still names a dependencies.lock runs (nothing requires it)" "$rc" "0"
cp "$FIX/tf-contract.json" "$F/runner/contract.json"
e2e SHOP=../x
check "SHOP '../x' refused before anything is deleted (C5)" test "$rc" = 2 -a -e "$D/work/SENTINEL" -a -n "$(grep "SHOP '../x' is not a plain shop key" <<<"$out")"
e2e FAKE_PROBE='OPEN:1.1.1.1:443'
check "a container with a way out is refused before anything is deleted" test "$rc" = 3 -a -e "$D/work/SENTINEL" -a -n "$(grep 'can reach the outside' <<<"$out")"
e2e FAKE_PW_FAIL=confinement.browser
check "the image's confinement tests failing stop the run (item 8)" test "$rc" = 3 -a -z "$(grep -- "--config=$CFG" "$T/elog")" -a -n "$(grep 'confinement does not hold' <<<"$out")"
e2e FAKE_PW_FAIL=networkHygiene
check "a failing first gate stops the run before the second" test "$rc" = 3 -a "$(grep -c 'unit.config.ts' "$T/elog")" = 1
# Plan 4.3: a spec that breaks the kit's hygiene rules is left out, not the run. The gate's JSON report names a shared
# spec (relative to kit/, as the route.continue rule lists it) and a project spec (with its line, as networkHygiene does).
mkdir -p "$F/modules/zz" "$E/tests/specs/x"
for f in "$F/modules/zz/w.spec.ts" "$E/tests/specs/x/bad.spec.ts" "$E/tests/specs/x/good.spec.ts"; do printf 'export {};\n' > "$f"; done
OFFENDERS=$'../modules/zz/w.spec.ts\n../../playwright/specs/x/bad.spec.ts:2 a bare Node fetch() (use outboundFetch)'
rm -rf "$D/report"
e2e FAKE_GATE_OFFENDERS="$OFFENDERS"
eq "hygiene offenders: the run goes on without them" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
check "  ... the gate ran again without them, then the second gate and the suite" \
  test "$(grep -c 'networkHygiene.unit.spec.ts' "$T/elog")" = 2 -a -n "$(grep -- "confinementProxy.unit.spec.ts" "$T/elog")" -a -n "$(grep -- "^playwright test --forbid-only --config=$CFG" "$T/elog")"
check "  ... only the two specs left the work copy; the read-only trees keep them" \
  test ! -e "$TFW/modules/zz/w.spec.ts" -a ! -e "$WP/specs/x/bad.spec.ts" -a -e "$WP/specs/x/good.spec.ts" -a -e "$F/modules/zz/w.spec.ts" -a -e "$E/tests/specs/x/bad.spec.ts"
check "  ... each named in the output with its rule" \
  test -n "$(grep -F 'left out of this run: test-framework/modules/zz/w.spec.ts - network hygiene: no browser' <<<"$out")" \
    -a -n "$(grep -F 'left out of this run: playwright/specs/x/bad.spec.ts - network hygiene: no browser, API context or Node request outside the confined wrappers (line 2: a bare Node fetch() (use outboundFetch))' <<<"$out")"
check "  ... and summed up before the suite" grep -qF "run-e2e: 2 spec file(s) break the kit's hygiene rules and are left out of this run (fix them; the rest runs):" <<<"$out"
check "  ... and in the unified report's inbox as excluded, with the reason (0600)" \
  test "$(stat -c %a "$D/report/inbox/e2e/excluded-1.json" "$D/report/inbox/e2e/excluded-2.json" 2>/dev/null | tr '\n' ' ')" = "600 600 "
check "  ... the framework's playwright-test record: file, outcome excluded, reason" \
  python3 -c 'import json, sys
r = [json.load(open(f)) for f in sys.argv[1:]]
assert [x["file"] for x in r] == ["test-framework/modules/zz/w.spec.ts", "playwright/specs/x/bad.spec.ts"], r
assert all(x["results"][0]["status"] == "skipped" and x["annotations"][0]["type"] == "excluded" for x in r), r
assert r[1]["annotations"][0]["description"].startswith("left out of this run by the kit hygiene gate: network hygiene"), r' \
    "$D/report/inbox/e2e/excluded-1.json" "$D/report/inbox/e2e/excluded-2.json"
rm -rf "$D/report"
e2e FAKE_GATE_OFFENDERS="$OFFENDERS" FAKE_GATE_STICKY=1
check "a gate that still fails without the specs it named stops the run" test "$rc" = 3 -a -z "$(grep -- "--config=$CFG" "$T/elog")" -a ! -e "$D/report/inbox"
# Not a spec of the work copy's suites: a kit helper, the shop config, a file that is not there, a spec outside them.
mkdir -p "$F/kit/helpers"; printf 'export {};\n' > "$F/kit/helpers/zz.ts"; printf 'export {};\n' > "$D/outside.spec.ts"
for named in 'helpers/zz.ts:1 a bare Node fetch()' '../../playwright/shop.ts:1 a bare Node fetch()' '../modules/zz/missing.spec.ts' \
             "$OFFENDERS"$'\n../../playwright/specs/x/../../../../outside.spec.ts'; do
  e2e FAKE_GATE_OFFENDERS="$named" FAKE_GATE_STICKY=1
  if [ "$rc" = 3 ] && [ -z "$(grep -- "--config=$CFG" "$T/elog")" ] && [ -e "$WP/specs/x/bad.spec.ts" ] && grep -q 'not a spec file of the shared suites or the project' <<<"$out"; then ok
  else no "a gate naming [$named] did not stop the run (rc=$rc): $out"; fi
done
rm -r "$F/modules/zz" "$F/kit/helpers/zz.ts" "$E/tests/specs" "$D/outside.spec.ts"
# a consumed grant cannot be used again (same run id, grant still present)
printf 'run %s\ncreated %s\nattestation %s\n' "$RUNID" "$(date +%s)" "$ASHA" > "$E/tests/.autotest-run/$RUNID"
out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME="$T" "${ENVIRON[@]}" sh "$RT/run-e2e.sh" --run-id "$RUNID" 2>&1)"; rc=$?
check "a grant is consumed exactly once" test "$rc" = 2 -a -n "$(grep 'already consumed' <<<"$out")"
GRANT_FOR=0123456789abcdef0123456789abcdef; e2e; GRANT_FOR=""
check "a grant naming another run id => refused" test "$rc" = 2 -a -n "$(grep 'names another run' <<<"$out")"
cp "$D/stack.attest" "$D/stack.attest.bak"; echo "php-fpm eeee x 10.0.0.9" >> "$D/stack.attest"; e2e; mv "$D/stack.attest.bak" "$D/stack.attest"
check "an attestation altered inside the data dir => refused (sha in the read-only grant)" test "$rc" = 2 -a -n "$(grep 'not the attestation the host checked' <<<"$out")"
out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME="$T" "${ENVIRON[@]}" sh "$RT/run-e2e.sh" 2>&1)"; rc=$?
check "a bare make e2e (no --run-id) => refused" test "$rc" = 2 -a -n "$(grep 'no or malformed --run-id' <<<"$out")"
e2e --owner 'root;id'
check "a malformed --owner => refused" test "$rc" = 2
GRANT_AGE=none; e2e
check "no run grant (started without make autotest-e2e) => refused before anything is deleted" test "$rc" = 2 -a -e "$D/work/SENTINEL" -a -n "$(grep 'start the run with make autotest-e2e' <<<"$out")"
GRANT_AGE=121; e2e
check "a run grant older than 120 s => refused (P2)" test "$rc" = 2 -a -n "$(grep 'stale run grant' <<<"$out")"
GRANT_AGE=-30; e2e
check "a grant from the future (clock drift) => refused, never passed" test "$rc" = 2 -a -n "$(grep 'stale run grant' <<<"$out")"
GRANT_AGE=0; e2e FAKE_DNS_MISMATCH=php-fpm
check "php-fpm resolves elsewhere than attested => refused (item 2)" test "$rc" = 3 -a -e "$D/work/SENTINEL" -a -n "$(grep 'php-fpm resolves to 10.9.9.9, attested 172.30.0.4' <<<"$out")"
echo stale > "$D/node_modules/.autotest-lock.sha256"
e2e
check "packages not installed for this lockfile => refused" test "$rc" = 2 -a -n "$(grep 'run make autotest-prepare' <<<"$out")"
sha256sum "$E/tests/package-lock.json" | cut -d' ' -f1 > "$D/node_modules/.autotest-lock.sha256"
rm -r "$D/node_modules/mysql2"; e2e; mkdir -p "$D/node_modules/mysql2"
check "a package of the contract's dependencies.required missing => refused" test "$rc" = 2 -a -n "$(grep 'mysql2 (the framework' <<<"$out")"

# ── round 6 (B2): a failed hand-over of the results is not a success ──
e2e --owner "$(id -u):$(id -g)"
eq "results owned by the invoking user: the run's own exit code" "$rc" "0"
e2e --owner "99999:99999"
check "results that cannot be handed to the invoking user => exit 4, not success" test "$rc" = 4 -a -n "$(grep 'cannot be handed over' <<<"$out")"

# ══ run-e2e.sh in a SERVER OPS TEST SESSION (round 6, setup v5.10.0 test-session-v4) ═══════════════
# Server OPS: /e2e/config and /e2e/tests read-only, node_modules (make e2e-install) at /e2e/tests/node_modules,
# /e2e/data EMPTIED before the run, setup's selection and reporters appended, the report variables set.
mkdir -p "$E/tests/node_modules/mysql2" "$E/tests/node_modules/dotenv"
session() {
  local vars=() args=() a
  for a in "$@"; do if [[ "$a" =~ ^[A-Z_0-9]+= ]]; then vars+=("$a"); else args+=("$a"); fi; done
  : > "$T/elog"; : > "$T/elog.probe"; rm -rf "$D"; mkdir -p "$D"   # Server OPS empties /e2e/data
  [ -z "${PLANT_FACTS:-}" ] || printf '{}\n' > "$D/facts.json"   # a facts file in the data dir must not be used
  [ -z "${PLANT_FACTS:-}" ] || printf '{"schema": 1, "cases": []}\n' > "$D/resolved.json"   # nor a resolution
  out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME=/tmp "${ENVIRON[@]}" \
    BASE_URL=https://alpha.test.local PLAYWRIGHT_JSON_OUTPUT_FILE="$D/report.json" PLAYWRIGHT_HTML_OUTPUT_DIR="$D/report" PLAYWRIGHT_HTML_OPEN=never \
    "${vars[@]}" sh "$RT/run-e2e.sh" --server-ops-session "${args[@]}" 2>&1)"
  rc=$?
}
session AUTOTEST_SESSION=on --grep=@sanity --grep-invert=@slow tests/sanity --reporter=list,html,json
eq "session: a run without any host step or grant" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
check "session: setup's selection, reporters and report variables reach the suite; its --grep-invert is OR-ed with the @env: rule" \
  grep -qF "playwright test --forbid-only --config=$CFG --workers=1 --output=$D/test-output --grep-invert=(?:@slow)|^(?!.*@env:test\\b).*@env: --grep=@sanity tests/sanity --reporter=list,html,json,$REP|" "$T/elog"
check "session: the report variables reach the suite" grep -q "^playwright test --forbid-only --config=$CFG --workers=1 .*|JSONNAME=|JSONFILE=$D/report.json|" "$T/elog"
check "session: the framework runs in session mode, without a host attestation, modules from the read-only mount" \
  grep -q "^playwright test --forbid-only --config=$CFG.*|ISOLATION=server-ops-session|ATTEST=|.*|NODE_PATH=$E/tests/node_modules|" "$T/elog"
check "session: credentials from the gate account's read (dev set), never from an env file" grep -q "^playwright test --forbid-only --config=$CFG.*|FO_PASSWORD=dev12345|" "$T/elog"
check "session: the caller's reporters + the unified one, its report in \$DATA/tf-report (not the HTML report's dir)" \
  grep -q "^playwright test --forbid-only --config=$CFG.*|SHOP_CONFIG_DIR=$WP|.*|TF_REPORT=$D/tf-report:0:e2e|" "$T/elog"
check "session: the contract's isolated gates run" test "$(grep -c "unit.config.ts" "$T/elog")" = 2
check "session: the egress probe still runs (defence in depth)" grep -qx 'probe egress 1.1.1.1:443 8.8.8.8:53 --name example.com' "$T/elog.probe"
check "session: the unit checks run without PLAYWRIGHT_JSON_OUTPUT_FILE (their nested runs inherit it), the gate's report through TF_GATE_JSON" \
  grep -q "^playwright test --config=$UCFG --reporter=line,$RT/gate-report.cjs --timeout=120000 confinementProxy.*|JSONNAME=|JSONFILE=|GATEJSON=$D/tmp/.tf-gate.json|" "$T/elog"
check "session: only the report stays in /e2e/data (work copy, tmp and session.env removed)" test ! -e "$D/work" -a ! -e "$D/tmp" -a ! -e "$D/session.env"
mkdir -p "$F/modules/zz"; printf 'export {};\n' > "$F/modules/zz/w.spec.ts"
session AUTOTEST_SESSION=on FAKE_GATE_OFFENDERS='../modules/zz/w.spec.ts'
check "session: a hygiene offender is left out, the suite runs, the session's unified report inbox lists it" \
  test "$rc" = 0 -a -s "$D/tf-report/inbox/e2e/excluded-1.json" -a -n "$(grep -- "^playwright test --forbid-only --config=$CFG" "$T/elog")"
session AUTOTEST_SESSION=on AUTOTEST_SESSION_REPORT=1 FAKE_GATE_OFFENDERS='../modules/zz/w.spec.ts'
check "session report=add|new: in data/report's inbox, which the host adds to the run report" test "$rc" = 0 -a -s "$D/report/inbox/e2e/excluded-1.json"
rm -r "$F/modules/zz"
# ── the unit-gate cache: a session's later runs with the same inputs skip the gates that passed ──
gate_rerun() {   # a session run after an earlier one: Server OPS empties $D but keeps .gate-cache (test-session)
  : > "$T/elog"; find "$D" -mindepth 1 -maxdepth 1 ! -name .gate-cache -exec rm -rf {} +
  out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME=/tmp "${ENVIRON[@]}" \
    BASE_URL=https://alpha.test.local PLAYWRIGHT_JSON_OUTPUT_FILE="$D/report.json" PLAYWRIGHT_HTML_OUTPUT_DIR="$D/report" PLAYWRIGHT_HTML_OPEN=never \
    AUTOTEST_SESSION=on "$@" sh "$RT/run-e2e.sh" --server-ops-session 2>&1)"
  rc=$?
}
gates_run() { grep -c "unit.config.ts" "$T/elog"; }
cached() { find "$D/.gate-cache" -type f 2>/dev/null | wc -l; }
session AUTOTEST_SESSION=on
check "gate cache: the first run runs the gates and keeps the clean pass" \
  test "$rc" = 0 -a "$(gates_run)" = 2 -a -n "$(grep -E '\[gate-cache\] stored [0-9a-f]{8}$' <<<"$out")" -a "$(cached)" = 1
gate_rerun
check "gate cache: the same inputs again => [gate-cache] hit <sha8>, no gate runs, the suite does" \
  test "$rc" = 0 -a "$(gates_run)" = 0 -a -n "$(grep -E '\[gate-cache\] hit [0-9a-f]{8} ' <<<"$out")" -a -n "$(grep "^playwright test --forbid-only --config=$CFG" "$T/elog")"
gate_rerun AUTOTEST_GATE_CACHE=off
check "gate cache: AUTOTEST_GATE_CACHE=off runs the gates" test "$rc" = 0 -a "$(gates_run)" = 2 -a -z "$(grep -F '[gate-cache]' <<<"$out")"
gate_rerun TF_SKIP_GATE_CACHE=1
check "gate cache: TF_SKIP_GATE_CACHE=1 runs the gates" test "$rc" = 0 -a "$(gates_run)" = 2 -a -z "$(grep -F '[gate-cache]' <<<"$out")"
gate_rerun AUTOTEST_WORKERS=4
check "gate cache: changing AUTOTEST_WORKERS alone still hits the cache" \
  test "$rc" = 0 -a "$(gates_run)" = 0 -a -n "$(grep -E '\[gate-cache\] hit [0-9a-f]{8} ' <<<"$out")"
gate_rerun AUTOTEST_EGRESS_PROXY=proxy:3128 AUTOTEST_EGRESS_ALLOW=pkg.example.com:443
check "gate cache: another isolation setting => the gates run again and log which input changed" \
  test "$(gates_run)" = 2 -a -z "$(grep -F '[gate-cache] hit' <<<"$out")" -a -n "$(grep -E '\[gate-cache\] miss [0-9a-f]{8} .*env:AUTOTEST_EGRESS_' <<<"$out")"
mkdir -p "$F/modules/zz"; printf 'export {};\n' > "$F/modules/zz/w.spec.ts"
gate_rerun FAKE_PW_FAIL=unit.config.ts
check "gate cache: a failing gate stops the run and is never kept" test "$rc" != 0 -a -z "$(grep -F '[gate-cache] stored' <<<"$out")"
gate_rerun
check "gate cache: ... so the next run with those inputs runs the gates (a changed spec file is another key)" \
  test "$rc" = 0 -a "$(gates_run)" = 2 -a -n "$(grep -F '[gate-cache] stored' <<<"$out")"
printf 'export const x = 1;\n' > "$F/modules/zz/w.spec.ts"
gate_rerun FAKE_GATE_OFFENDERS='../modules/zz/w.spec.ts'
check "gate cache: a pass that left a spec out is not kept" test "$rc" = 0 -a -z "$(grep -F '[gate-cache] stored' <<<"$out")"
printf 'export const x = 1;\n' > "$F/modules/zz/w.spec.ts"
gate_rerun
check "gate cache: ... the next run runs the gates again" test "$rc" = 0 -a "$(gates_run)" = 2
rm -r "$F/modules/zz"
PLANT_FACTS=1 session AUTOTEST_SESSION=on TF_FACTS=/elsewhere/facts.json TF_RESOLVED=/elsewhere/resolved.json
check "session: no caller reporter => list + the unified reporter" grep -qF " --reporter=list,$REP|" "$T/elog"
check "session: the staged manifest where the kit reads it; no facts (none measured there; not the data dir's, not the caller's)" \
  test -n "$(grep "^playwright test --forbid-only --config=$CFG" "$T/elog" | grep -F "|TF_FACTS=|MANIFEST=$MANI|")"
check "session: no resolution either (not the data dir's, not the caller's)" \
  test -n "$(grep "^playwright test --forbid-only --config=$CFG" "$T/elog" | grep -E '[|]TF_RESOLVED=$')"
# session-autotest-v1: a session prepared by make autotest-prepare - its results read-only at /e2e/prepared (make e2e
# mounts the host-only .generated/test/autotest): the fresh accounts, the facts and tf resolve's output, never
# session-env.cjs's dev-set read and never what a run left in the data directory.
PR="$T/prepared"; mkdir -p "$PR"
printf 'FO_USER=customer2@example.test\nFO_PASSWORD=FoFresh1\nAUTOTEST_TIE_MARKER=Autotestabcdefghijklmnop\n' > "$PR/autotest.env"
printf '{"measured": "prepared"}\n' > "$PR/facts.json"; printf '{"schema": 1, "cases": []}\n' > "$PR/resolved.json"
PLANT_FACTS=1 session AUTOTEST_SESSION=on E2E_PREPARED_DIR="$PR" FAKE_SESSION_FAIL='session-env must not run here'
eq "prepared session: a run" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
check "prepared session: the fresh accounts make autotest-prepare wrote" grep -q "^playwright test --forbid-only --config=$CFG.*|FO_PASSWORD=FoFresh1|" "$T/elog"
check "prepared session: its facts and resolution as TF_FACTS / TF_RESOLVED (copies in the work tree)" \
  test -n "$(grep "^playwright test --forbid-only --config=$CFG" "$T/elog" | grep -F "|TF_FACTS=$D/work/facts.json|" | grep -F "|TF_RESOLVED=$D/work/resolved.json")"
check "prepared session: still the session's isolation mode (no host attestation)" grep -q "^playwright test --forbid-only --config=$CFG.*|ISOLATION=server-ops-session|ATTEST=|" "$T/elog"
check "prepared session: without report= the unified reporter's inbox stays in tf-report" grep -q "^playwright test --forbid-only --config=$CFG.*|TF_REPORT=$D/tf-report:0:e2e|" "$T/elog"
session AUTOTEST_SESSION=on E2E_PREPARED_DIR="$PR" AUTOTEST_SESSION_REPORT=1 --reporter=list,html,json
check "report=add|new (AUTOTEST_SESSION_REPORT=1): the inbox in report/, which the host adds to the unified report" \
  grep -q "^playwright test --forbid-only --config=$CFG.*|TF_REPORT=$D/report:0:e2e|" "$T/elog"
mv "$PR/autotest.env" "$PR/real.env"; ln -s real.env "$PR/autotest.env"
session AUTOTEST_SESSION=on E2E_PREPARED_DIR="$PR"
check "prepared session: a linked autotest.env is refused" test "$rc" = 2 -a -n "$(grep 'is not a regular file' <<<"$out")"
rm "$PR/autotest.env"; mv "$PR/real.env" "$PR/autotest.env"
# round 10: Server OPS decides the workers per run (AUTOTEST_WORKERS 1..8); the project default is
# AUTOTEST_WORKERS_DEFAULT; nothing => 1
session AUTOTEST_SESSION=on AUTOTEST_WORKERS=6 --reporter=list,html,json
check "session: the run's AUTOTEST_WORKERS=6 => --workers=6, before setup's own arguments" grep -qF "playwright test --forbid-only --config=$CFG --workers=6 --output=$D/test-output --grep-invert=^(?!.*@env:test\\b).*@env: --reporter=list,html,json,$REP|" "$T/elog"
session AUTOTEST_SESSION=on AUTOTEST_WORKERS_DEFAULT=3
check "session: only the project default AUTOTEST_WORKERS_DEFAULT=3 => --workers=3" grep -q "^playwright test --forbid-only --config=$CFG --workers=3 " "$T/elog"
session AUTOTEST_SESSION=on AUTOTEST_WORKERS=8 AUTOTEST_WORKERS_DEFAULT=3
check "session: the run's value wins over the project default" grep -q "^playwright test --forbid-only --config=$CFG --workers=8 " "$T/elog"
session AUTOTEST_SESSION=on AUTOTEST_WORKERS= AUTOTEST_WORKERS_DEFAULT=
check "session: both empty => --workers=1" grep -q "^playwright test --forbid-only --config=$CFG --workers=1 " "$T/elog"
for w in 0 9 12 x '1 --ui' -1; do
  session AUTOTEST_SESSION=on "AUTOTEST_WORKERS=$w"
  if [ "$rc" = 2 ] && [ -z "$(grep -- "--config=$CFG" "$T/elog")" ]; then ok; else no "session accepted AUTOTEST_WORKERS='$w'"; fi
done
session AUTOTEST_SESSION=on AUTOTEST_WORKERS_DEFAULT=9
check "session: an invalid project default => refused" test "$rc" = 2
# round 10: the outbound allowlist reaches the framework unchanged; a list without the egress proxy is refused
session AUTOTEST_SESSION=on "AUTOTEST_EGRESS_PROXY=http://ops-egress:3128" "AUTOTEST_EGRESS_ALLOW=fonts.googleapis.com:443,*.gstatic.com:443"
check "session: AUTOTEST_EGRESS_PROXY / _ALLOW reach the suite unchanged" grep -q "^playwright test --forbid-only --config=$CFG .*|EGRESS_PROXY=http://ops-egress:3128|EGRESS_ALLOW=fonts.googleapis.com:443,\*.gstatic.com:443|" "$T/elog"
# round 12: the admin folder (the deployment's PS_ADMIN_DIR via compose/test.yaml) and the shop source
session AUTOTEST_SESSION=on AUTOTEST_BO_PATH=admintestas
check "session: AUTOTEST_BO_PATH => BO_PATH=/admintestas; no mounted shop source => SOURCE_REPO is a path that does not exist" \
  grep -q "^playwright test --forbid-only --config=$CFG .*|BO_PATH=/admintestas|SOURCE_REPO=$D/no-shop-source-in-this-container|" "$T/elog"
mkdir -p "$T/shopsrc"; session AUTOTEST_SESSION=on "AUTOTEST_SHOP_SOURCE=$T/shopsrc"
check "session: a mounted shop source (AUTOTEST_SHOP_SOURCE) becomes SOURCE_REPO" grep -q "^playwright test --forbid-only --config=$CFG .*|SOURCE_REPO=$T/shopsrc|" "$T/elog"
session AUTOTEST_SESSION=on "AUTOTEST_SHOP_SOURCE=$T/not-mounted"
check "session: AUTOTEST_SHOP_SOURCE set but missing => refused (an error, not a skip)" test "$rc" = 2 -a -n "$(grep 'is not mounted as setup says' <<<"$out")"
check "the autotest overlay does not set AUTOTEST_SHOP_SOURCE (it would replace setup's /e2e/shop)" test -z "$(grep -E '^\s+AUTOTEST_SHOP_SOURCE:' "$OVERLAY")"
session AUTOTEST_SESSION=on "AUTOTEST_BO_PATH=../x"
check "session: an admin folder that is not a plain name => refused" test "$rc" = 2
check "the autotest overlay passes the deployment's PS_ADMIN_DIR" grep -qF '      AUTOTEST_BO_PATH: ${PS_ADMIN_DIR:-}' "$OVERLAY"
check "the autotest overlay passes the project's E2E_STAGE_HOSTS (developer and session runs)" grep -qF '      E2E_STAGE_HOSTS: ${E2E_STAGE_HOSTS:-}' "$OVERLAY"
session AUTOTEST_SESSION=on 'E2E_STAGE_HOSTS=*.hosting.example'
check "session: E2E_STAGE_HOSTS reaches the suite" grep -q "^playwright test --forbid-only --config=$CFG .*|E2E_STAGE_HOSTS=\*.hosting.example|TF_RESOLVED=$" "$T/elog"
check "the autotest overlay passes the shop key (E2E_SHOP, default PROJECT_NAME)" grep -qF '      E2E_SHOP: ${E2E_SHOP:-${PROJECT_NAME}}' "$OVERLAY"
session AUTOTEST_SESSION=on SHOP= E2E_SHOP=alpha
check "session: the shop key comes from E2E_SHOP when SHOP is unset" test "$rc" = 0
session AUTOTEST_SESSION=on SHOP= E2E_SHOP=
check "session: no shop key at all => refused" test "$rc" = 2 -a -n "$(grep 'not a plain shop key' <<<"$out")"
session AUTOTEST_SESSION=on
check "session: no egress variables => none reach the suite (as before)" grep -q "^playwright test --forbid-only --config=$CFG .*|EGRESS_PROXY=|EGRESS_ALLOW=|" "$T/elog"
# Server OPS' variables are authoritative (TEST_EGRESS=off unsets them, TEST_EGRESS_DENY narrows them): a list
# that differs from config/autotest/egress-allow.txt runs unchanged - nothing compares the two
session AUTOTEST_SESSION=on "AUTOTEST_EGRESS_PROXY=http://ops-egress:3128" "AUTOTEST_EGRESS_ALLOW=other.example:443"
check "session: an env list that is not the file's runs as given (the env is authoritative)" grep -q "^playwright test --forbid-only --config=$CFG .*|EGRESS_ALLOW=other.example:443|" "$T/elog"
check "nothing at run time reads config/autotest/egress-allow.txt (only Server OPS and the static check do)" \
  test -z "$(grep -rl 'egress-allow' "$RT" "$LIB" "$OVERLAY")"
session AUTOTEST_SESSION=on "AUTOTEST_EGRESS_ALLOW=fonts.googleapis.com:443"
check "session: an allow list without the egress proxy => refused before anything runs" test "$rc" = 2 -a -n "$(grep 'without AUTOTEST_EGRESS_PROXY' <<<"$out")" -a ! -s "$T/elog"

session
check "session flag without AUTOTEST_SESSION=on (a bare make e2e on a developer machine) => refused" test "$rc" = 2 -a -n "$(grep 'only inside a Server OPS test session' <<<"$out")"
session AUTOTEST_SESSION=off
check "AUTOTEST_SESSION=off => refused" test "$rc" = 2
session AUTOTEST_SESSION=on --run-id 0123456789abcdef0123456789abcdef
check "session + a developer grant option => refused" test "$rc" = 2
session AUTOTEST_SESSION=on FAKE_SESSION_FAIL='the FO test customer carries no tie marker'
check "session: the test DB not as 030 leaves it => refused" test "$rc" = 2 -a -n "$(grep 'no tie marker' <<<"$out")" -a -z "$(grep -- "--config=$CFG" "$T/elog")"
session AUTOTEST_SESSION=on FAKE_PROBE='OPEN:1.1.1.1:443'
check "session: a container with a way out => refused" test "$rc" = 3
rm -rf "$E/tests/node_modules/mysql2"; session AUTOTEST_SESSION=on; mkdir -p "$E/tests/node_modules/mysql2"
check "session: make e2e-install did not run => refused" test "$rc" = 2 -a -n "$(grep 'make e2e-install' <<<"$out")"
session AUTOTEST_SESSION=on FAKE_SESSION_ENV='NODE_OPTIONS=--require /tmp/x.js\n'
check "session: an unknown key from the session read => refused (parsed, known keys only)" test "$rc" != 0

# ── the overlay passes Server OPS' per-run values into the Playwright container (round 10) ──
for v in 'AUTOTEST_WORKERS: ${AUTOTEST_WORKERS:-}' 'AUTOTEST_WORKERS_DEFAULT: ${AUTOTEST_WORKERS_DEFAULT}' \
         'AUTOTEST_EGRESS_PROXY: ${AUTOTEST_EGRESS_PROXY:-}' 'AUTOTEST_EGRESS_ALLOW: ${AUTOTEST_EGRESS_ALLOW:-}' \
         'AUTOTEST_SESSION: ${TEST_SESSION:-off}'; do
  check "the autotest overlay passes into the Playwright container: $v" grep -qF "      $v" "$OVERLAY"
done

# ── Server OPS stage/live run: setup's make e2e url= (E2E_EXTERNAL=1, BASE_URL=target), round 7 ──
external() {
  local vars=() args=() a
  for a in "$@"; do if [[ "$a" =~ ^[A-Z_0-9]+= ]]; then vars+=("$a"); else args+=("$a"); fi; done
  : > "$T/elog"; : > "$T/elog.probe"; rm -rf "$D"; mkdir -p "$D"
  [ -z "${PLANT_FACTS:-}" ] || printf '{}\n' > "$D/facts.json"
  [ -z "${PLANT_FACTS:-}" ] || printf '{"schema": 1, "cases": []}\n' > "$D/resolved.json"
  out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME=/tmp "${ENVIRON[@]}" \
    E2E_EXTERNAL=1 BASE_URL=https://stage.alpha.lt PLAYWRIGHT_JSON_OUTPUT_FILE="$D/report.json" PLAYWRIGHT_HTML_OUTPUT_DIR="$D/report" PLAYWRIGHT_HTML_OPEN=never \
    "${vars[@]}" sh "$RT/run-e2e.sh" --server-ops-session "${args[@]}" 2>&1)"
  rc=$?
}
SEL='--grep=^(?=.*(?:(?<![\w@-])@stage(?![\w-])))(?=.*(?:(?<![\w@-])@deploy(?![\w-])))'
external "$SEL" --grep-invert=@stage-write --reporter=list,html,json
eq "external stage: runs without AUTOTEST_SESSION, a grant, a database or an env file" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
check "external stage: run-target @stage, read-only, not @stage-write, with setup's grep/invert/reporters, AUTOTEST_TARGET=stage, the project's shop config (SHOP_CONFIG_DIR=<work>/playwright)" \
  grep -qF "node $RUNTARGET @stage --exclude @stage-write --read-only -- --forbid-only --config=$CFG --workers=1 --output=$D/test-output $SEL --grep-invert=@stage-write --reporter=list,html,json|AUTOTEST_TARGET=stage|SHOP_CONFIG_DIR=$WP|" "$T/elog"
check "external: no egress probe and no session read (the target is outside)" test ! -s "$T/elog.probe"
check "external: no direct full-suite playwright run (only run-target starts the suite)" test -z "$(grep '^playwright test --forbid-only --config=$CFG' "$T/elog")"
check "external: the contract's external gate (hygiene + target/grant/base-URL rules) runs first, without writing report.json" \
  grep -q "^playwright test --config=$UCFG --reporter=line,$RT/gate-report.cjs --timeout=120000 networkHygiene.unit.spec.ts mailSafety.unit.spec.ts runTarget.unit.spec.ts targetGrant.unit.spec.ts externalTarget.unit.spec.ts|.*|JSONFILE=|" "$T/elog"
check "external: only the external gate" test "$(grep -c "unit.config.ts" "$T/elog")" = 1
mkdir -p "$F/modules/zz"; printf 'export {};\n' > "$F/modules/zz/w.spec.ts"
external "$SEL" FAKE_GATE_OFFENDERS='../modules/zz/w.spec.ts'
check "external: a hygiene offender is left out (named in the output), run-target runs the rest" \
  test "$rc" = 0 -a -n "$(grep -F 'left out of this run: test-framework/modules/zz/w.spec.ts' <<<"$out")" -a -n "$(grep "^node $RUNTARGET" "$T/elog")"
rm -r "$F/modules/zz"
check "external: no credentials reach the run" test -z "$(grep -v '|FO_PASSWORD=|' "$T/elog" | grep '^playwright')"
check "external: work copy and tmp removed afterwards" test ! -e "$D/work" -a ! -e "$D/tmp"
PLANT_FACTS=1 external TF_FACTS=/elsewhere/facts.json TF_RESOLVED=/elsewhere/resolved.json
check "external: the staged manifest where the kit reads it; no facts (ENV=test facts say nothing about the target)" \
  test -n "$(grep "^node $RUNTARGET @stage" "$T/elog" | grep -F "|TF_FACTS=|MANIFEST=$MANI|")"
check "external: no resolution (the shared suites are ENV=test suites)" \
  test -n "$(grep "^node $RUNTARGET @stage" "$T/elog" | grep -E '[|]TF_RESOLVED=$')"
external BASE_URL=https://alpha.lt
check "external on the LIVE host: target live, @live AND @deploy, read-only" \
  grep -q "^node $RUNTARGET @live --also @deploy --exclude @stage-write --read-only -- .*|AUTOTEST_TARGET=live|" "$T/elog"
external BASE_URL=https://shop.hosting.example/alpha/
check "external on another host: target live" grep -q "|AUTOTEST_TARGET=live|" "$T/elog"
external BASE_URL=https://shop.hosting.example/alpha/ 'E2E_STAGE_HOSTS=*.other.example *.hosting.example'
check "external on a host E2E_STAGE_HOSTS names: target stage" grep -q "|AUTOTEST_TARGET=stage|" "$T/elog"
check "external: E2E_STAGE_HOSTS reaches run-target (the framework's kit reads it too)" grep -q "^node $RUNTARGET .*|E2E_STAGE_HOSTS=\*.other.example \*.hosting.example|TF_RESOLVED=$" "$T/elog"
external BASE_URL=http://stage.alpha.lt
check "external: a non-https BASE_URL => refused" test "$rc" = 2
external BASE_URL=
check "external: no BASE_URL => refused" test "$rc" = 2
external AUTOTEST_SESSION=on
check "external inside a test session => refused" test "$rc" = 2
external --run-id 0123456789abcdef0123456789abcdef
check "external + a developer grant option => refused" test "$rc" = 2
external FAKE_PW_FAIL=externalTarget
check "external: a failing target-rule unit check stops the run before the suite" test "$rc" = 3 -a -z "$(grep '^node scripts/run-target' "$T/elog")"

mkdir -p "$D/node_modules"; sha256sum "$E/tests/package-lock.json" | cut -d' ' -f1 > "$D/node_modules/.autotest-lock.sha256"

# ── session-env.cjs's OWN code with the real node and a fake mysql2 (round 6) ──
if command -v node >/dev/null; then
  FM="$T/fakemods"; mkdir -p "$FM/node_modules/mysql2"
  cat > "$FM/node_modules/mysql2/package.json" <<'JSON'
{ "name": "mysql2", "version": "0.0.0-fake", "exports": { "./promise": "./promise.js" } }
JSON
  cat > "$FM/node_modules/mysql2/promise.js" <<'JS'
// A fake mysql2 for test-scripts.sh: answers from FAKE_DB (JSON); names resolve by FAKE_DB's FAKE_DNS map, else to 172.30.0.7.
const dnsMap = JSON.parse(process.env.FAKE_DNS || '{}');
require('dns').promises.lookup = async (name) => {
  if (dnsMap[name] === null) { const e = new Error(`getaddrinfo EAI_AGAIN ${name}`); e.code = 'EAI_AGAIN'; throw e; }
  return (dnsMap[name] || ['172.30.0.7']).map((address) => ({ address, family: 4 }));
};
const db = JSON.parse(process.env.FAKE_DB);
exports.createConnection = async (o) => {
  if (o.user !== 'autotest_gate' || o.password !== '' || o.host !== 'database') throw new Error('unexpected connection ' + JSON.stringify(o));
  return {
    end: async () => undefined,
    query: async (sql) => {
      if (/information_schema.COLUMNS/.test(sql)) return [[{ tokenColumn: db.tokenColumn ?? 1, gdprTables: db.gdprTables ?? 3 }]];
      if (db.tokenColumn === 0 && /ps_employee/.test(sql) && !/NULL AS gatoken/.test(sql)) throw new Error('missing column');
      if (db.gdprTables === 0 && /ps_gdpr/.test(sql)) throw new Error('missing tables');
      if (/^SHOW DATABASES/.test(sql)) return [db.schemas.map((n) => ({ Database: n }))];
      if (/ps_employee/.test(sql) && /CONCAT\('employee'/.test(sql)) return [[{ id_employee: 1, email: db.bo, gatoken: db.gatoken ?? '', id_lang: 1 }, ...(db.extraBo || [])]];
      if (/ps_employee/.test(sql)) return [[{ email: db.bo, gatoken: db.gatoken ?? '', id_lang: 1 }]];
      if (/ps_gdpr_approval/.test(sql)) {
        const m = sql.match(/x\.id_customer = (\d+)\)/);
        if (!m || !/is_mandatory = 1 AND ga\.type = 'default'/.test(sql)) throw new Error('unexpected gdpr SQL ' + sql);
        const cid = Number(m[1]);
        const missingById = db.missingById || {};
        return [[{ missing: missingById[cid] ?? (cid === 2 ? (db.missing ?? 0) : 0) }]];
      }
      if (/ps_customer/.test(sql)) {
        const rows = [{ id_customer: 2, email: db.fo, lastname: db.lastname }, ...(db.extraFo || [])];
        return [rows];
      }
      throw new Error('unexpected SQL ' + sql);
    },
  };
};
JS
  senv() { out="$(env -i PATH="$PATH" BASE_URL=https://alpha.test.local FAKE_DB="$1" node "$RT/session-env.cjs" "$FM" 2>&1)"; rc=$?; }
  GOOD='{"schemas":["information_schema","alpha_test"],"bo":"employee1@example.test","fo":"customer2@example.test","lastname":"Autotestabcdefghijklmnop"}'
  senv "${GOOD%\}},\"tokenColumn\":0,\"gdprTables\":0}"
  eq "session-env: a shop without optional columns and tables" "$rc" "0"
  senv "${GOOD%\}},\"gdprTables\":2}"
  check "session-env: a partial optional schema is refused" test "$rc" != "0"
  senv "$GOOD"
  eq "session-env: a 030-prepared test DB" "$rc" "0"
  check "session-env: the gate account, the one *_test schema, dev accounts, the DB's marker, the measured address, Mailpit's API" test "$(LC_ALL=C sort <<<"$out" | tr '\n' ' ')" = \
    "AUTOTEST_DB_HOST=database AUTOTEST_DB_NAME=alpha_test AUTOTEST_DB_PASSWORD= AUTOTEST_DB_PREFIX=ps_ AUTOTEST_DB_USER=autotest_gate AUTOTEST_MAIL_API=mailpit:8025 AUTOTEST_MAIL_API_ADDRESSES=172.30.0.7 AUTOTEST_TIE_MARKER=Autotestabcdefghijklmnop AUTOTEST_WEB_ADDRESSES=172.30.0.7 BO_PASSWORD=dev12345 BO_USER=employee1@example.test FO_PASSWORD=dev12345 FO_USER=customer2@example.test "
  out="$(env -i PATH="$PATH" BASE_URL=https://alpha.test.local FAKE_DB="$GOOD" FAKE_DNS='{"mailpit":null}' node "$RT/session-env.cjs" "$FM" 2>&1)"; rc=$?
  check "session-env: no mailpit on the network => no mail API, still ok" test "$rc" = 0 -a -z "$(grep AUTOTEST_MAIL_API <<<"$out")"
  out="$(env -i PATH="$PATH" BASE_URL=https://alpha.test.local FAKE_DB="$GOOD" FAKE_DNS='{"mailpit":["8.8.8.8"]}' node "$RT/session-env.cjs" "$FM" 2>&1)"; rc=$?
  check "session-env: mailpit on a public address => refused" test "$rc" = 1
  for bad in '{"schemas":["alpha_test","other_test"],"bo":"employee1@example.test","fo":"customer2@example.test","lastname":"Autotestabcdefghijklmnop"}' \
             '{"schemas":["alpha"],"bo":"employee1@example.test","fo":"customer2@example.test","lastname":"Autotestabcdefghijklmnop"}' \
             '{"schemas":["alpha_test"],"bo":"jonas@alpha.lt","fo":"customer2@example.test","lastname":"Autotestabcdefghijklmnop"}' \
             '{"schemas":["alpha_test"],"bo":"employee1@example.test","fo":"customer2@example.test","lastname":"Jonaitis"}' \
             '{"schemas":["alpha_test"],"bo":"employee1@example.test","fo":"customer2@example.test","lastname":"Autotestabcdefghijklmnop","missing":1}' \
             '{"schemas":["alpha_test"],"bo":"employee1@example.test","gatoken":"abc","fo":"customer2@example.test","lastname":"Autotestabcdefghijklmnop"}'; do
    senv "$bad"
    if [ "$rc" = 1 ] && [ -z "$(grep 'PASSWORD=' <<<"$out")" ]; then ok; else no "session-env accepted $bad: $out"; fi
  done
  # the shop's host not resolving (nginx-proxy not running or off the network): the reason, not a database complaint
  out="$(env -i PATH="$PATH" BASE_URL=https://alpha.test.local FAKE_DB="$GOOD" FAKE_DNS='{"alpha.test.local":null}' \
    AUTOTEST_SESSION_DNS_WAIT=0 node "$RT/session-env.cjs" "$FM" 2>&1)"; rc=$?
  check "session-env: an unresolved shop host => refused" test "$rc" = 1
  check "session-env: says the shop's host and nginx-proxy, not the database" grep -q "the shop's host alpha.test.local does not resolve in this container (EAI_AGAIN) after 0s: nginx-proxy" <<<"$out"
  out="$(env -i PATH="$PATH" BASE_URL=https://alpha.lt FAKE_DB="$GOOD" node "$RT/session-env.cjs" "$FM" 2>&1)"; rc=$?
  check "session-env: a BASE_URL that is not *.test.local => refused" test "$rc" = 1
  # the outside-service simulator: the mock's address, attested by every mocked host resolving to exactly it
  msenv() { out="$(env -i PATH="$PATH" BASE_URL=https://alpha.test.local FAKE_DB="$GOOD" AUTOTEST_MOCK_ADMIN=mock:8080 \
    AUTOTEST_MOCK_HOSTS=igw-demo.every-pay.com,esiunta.courier.example FAKE_DNS="$1" node "$RT/session-env.cjs" "$FM" 2>&1)"; rc=$?; }
  msenv '{"mock":["172.30.0.9"],"igw-demo.every-pay.com":["172.30.0.9"],"esiunta.courier.example":["172.30.0.9"]}'
  eq "session-env: the mock simulator" "$rc" "0"
  check "session-env: the mock's attested address" grep -qx 'AUTOTEST_MOCK_ADDRESSES=172.30.0.9' <<<"$out"
  msenv '{"mock":["172.30.0.9"],"igw-demo.every-pay.com":["172.30.0.9"],"esiunta.courier.example":["93.184.216.34"]}'
  check "session-env: a mocked host that is not the mock => refused" test "$rc" = 1 -a -z "$(grep 'PASSWORD=' <<<"$out")"
  msenv '{"mock":["93.184.216.34"],"igw-demo.every-pay.com":["93.184.216.34"],"esiunta.courier.example":["93.184.216.34"]}'
  check "session-env: a mock outside the private ranges => refused" test "$rc" = 1
  senv "$GOOD"
  check "session-env: no simulator => no mock address" test -z "$(grep AUTOTEST_MOCK <<<"$out")"
  # The database as a session's make autotest-prepare leaves it (ts-3b732d6aee52: a later prepare stopped and removed
  # its results, so the next runs read the accounts here): session-env takes it and signs in as the prepare did.
  senv '{"schemas":["alpha_test"],"bo":"employee1@example.test","fo":"customer2@example.test","lastname":"'"$SESSION_MARKER"'"}'
  eq "session-env: a test DB a session's make autotest-prepare wrote" "$rc" "0"
  check "session-env: the same accounts, password and marker as the prepare's autotest.env" \
    test "$(grep -E '^(BO_USER|BO_PASSWORD|FO_USER|FO_PASSWORD|AUTOTEST_TIE_MARKER)=' <<<"$out" | sort)" = "$SESSION_PREPARED_ENV"
  senv '{"schemas":["alpha_test"],"bo":"employee1@example.test","fo":"customer2@example.test","lastname":"Autotestabcdefghijklmnop","extraFo":[{"id_customer":5,"email":"customer5@example.test","lastname":"A"},{"id_customer":6,"email":"real@example.com","lastname":"B"},{"id_customer":7,"email":"customer7@example.test","lastname":"C"},{"id_customer":9,"email":"customer9@example.test","lastname":"D"}],"missingById":{"7":1}}'
  eq "session-env: multi-customer pool" "$rc" "0"
  check "session-env: AUTOTEST_SHOPPER_POOL keeps only dev-set customers with GDPR approvals" \
    grep -qx 'AUTOTEST_SHOPPER_POOL=customer2@example.test,customer5@example.test,customer9@example.test' <<<"$out"
  check "session-env: one employee => no AUTOTEST_BO_POOL" test -z "$(grep AUTOTEST_BO_POOL <<<"$out")"
  senv '{"schemas":["alpha_test"],"bo":"employee1@example.test","fo":"customer2@example.test","lastname":"Autotestabcdefghijklmnop","extraBo":[{"id_employee":3,"email":"employee3@example.test","gatoken":"","id_lang":1},{"id_employee":4,"email":"employee4@example.test","gatoken":"ABC","id_lang":1},{"id_employee":5,"email":"autotest-login@example.test","gatoken":"","id_lang":1},{"id_employee":6,"email":"employee6@example.test","gatoken":"","id_lang":2},{"id_employee":7,"email":"employee7@example.test","gatoken":"","id_lang":1}]}'
  eq "session-env: multi-employee pool" "$rc" "0"
  check "session-env: AUTOTEST_BO_POOL keeps employee<id>@example.test SuperAdmins without 2FA in the primary's language" \
    grep -qx 'AUTOTEST_BO_POOL=employee1@example.test,employee3@example.test,employee7@example.test' <<<"$out"
fi

# ══ the probe's OWN code (config/playwright/e2e-probe.cjs) with the real node, local listeners (item 11) ══
if command -v node >/dev/null; then
  PJS="$RT/e2e-probe.cjs"
  python3 -c 'import socket,time,sys; s=socket.socket(); s.bind(("127.0.0.1",0)); s.listen(); print(s.getsockname()[1], flush=True); time.sleep(60)' > "$T/lport" &
  LPID=$!
  for _ in $(seq 50); do [ -s "$T/lport" ] && break; sleep 0.1; done
  LPORT="$(cat "$T/lport")"
  CPORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"   # closed again at once
  r="$(node "$PJS" egress "127.0.0.1:$LPORT")"; rc=$?
  check "probe: a listening target is OPEN, exit 1" test "$rc" = 1 -a "$r" = "OPEN:127.0.0.1:$LPORT"
  r="$(node "$PJS" egress "127.0.0.1:$CPORT")"; rc=$?
  check "probe: a closed port is CLOSED, exit 0" test "$rc" = 0 -a "$r" = CLOSED
  r="$(node "$PJS" egress "127.0.0.1:$CPORT" --name 127.0.0.1)"; rc=$?
  check "probe: a resolvable name is OPEN" test "$rc" = 1 -a "$r" = "OPEN:dns 127.0.0.1"
  r="$(node "$PJS" egress "127.0.0.1:$CPORT" --name autotest-probe.invalid)"; rc=$?
  check "probe: an unresolvable name is CLOSED" test "$rc" = 0 -a "$r" = CLOSED
  r="$(node "$PJS" dns 127.0.0.1 127.0.0.1)"; rc=$?
  check "probe dns: exact address MATCH" test "$rc" = 0 -a "$r" = MATCH
  r="$(node "$PJS" dns 127.0.0.1 127.0.0.2)"; rc=$?
  check "probe dns: another address MISMATCH" test "$rc" = 1 -a "$r" = "MISMATCH:127.0.0.1"
  r="$(node "$PJS" dns autotest-probe.invalid 10.0.0.1)"; rc=$?
  check "probe dns: unresolvable MISMATCH" test "$rc" = 1 -a "${r%%:*}" = MISMATCH
  r="$(node "$PJS" egress)"; rc=$?
  check "probe: nothing to probe is an error, not CLOSED" test "$rc" = 2
  kill "$LPID" 2>/dev/null
else
  echo "SKIP e2e-probe.cjs: no node on this machine"
fi

# ══ the stack layer: setup's autotest overlay gives no service but nginx-proxy a way out ═════════════
mkdir -p "$T/stack/env" && printf 'PROJECT_NAME=alpha\nSERVICES="pma mailpit playwright"\n' > "$T/stack/env/common.env"
check "egress rule holds for setup's ENV=test files with the autotest overlay" python3 "$LIB/check_compose_egress.py" --sources "$ROOT" "$T/stack"
mkdir -p "$T/stack/config/playwright" && touch "$T/stack/config/playwright/playwright.config.ts"
if python3 "$LIB/check_compose_egress.py" --sources "$ROOT" "$T/stack" >/dev/null; then no "egress rule passed for a project runner (no overlay)"; else ok; fi
printf '{"networks":{"n":{"internal":true},"e":{}},"services":{"php-fpm":{"networks":{"n":{}}},"nginx-proxy":{"networks":{"n":{},"e":{}}}}}' > "$T/good.json"
check "resolved config: internal + edge proxy passes" python3 "$LIB/check_compose_egress.py" --config-json "$T/good.json"
for bad in '{"networks":{"n":{}},"services":{"php-fpm":{"networks":{"n":{}}}}}' \
           '{"networks":{"n":{"internal":true},"e":{}},"services":{"playwright":{"networks":{"n":{},"e":{}}}}}' \
           '{"networks":{},"services":{"cron":{"network_mode":"host"}}}' \
           '{"networks":{},"services":{"php-fpm":{}}}'; do
  printf '%s' "$bad" > "$T/bad.json"
  if python3 "$LIB/check_compose_egress.py" --config-json "$T/bad.json" >/dev/null; then no "egress rule passed $bad"; else ok; fi
done

echo "autotest scripts: $pass passed, $fail failed"
[ "$fail" = 0 ]
