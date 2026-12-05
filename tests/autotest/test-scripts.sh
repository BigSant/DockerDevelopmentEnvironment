#!/usr/bin/env bash
# Offline tests of setup's e2e runner (no Docker, no database, no network): docker/autotest (make autotest-prepare,
# make autotest-e2e), docker/runtime/e2e (run-e2e.sh in the Playwright container) and the autotest overlay.
#   bash tests/autotest/test-scripts.sh          (tests/test_autotest_scripts.py runs it in tests/run)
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
for bad in 'x@example.test.imone.lt' 'x@example.testx' 'a@example.test@x.lt' '@example.test' '' 'x@EXAMPLE.TEST.lt' 'x@example.test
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
mkdir -p "$P/env" "$P/tests/playwright" "$T/setup/docker" "$T/bin"
cp "$FIX/package.json" "$FIX/package-lock.json" "$P/tests/playwright/"
printf 'PROJECT_NAME=alpha\nPS_ADMIN_DIR=admintestas\n' > "$P/env/common.env"
printf 'PLAYWRIGHT_VERSION=1.61.1 # must match @playwright/test\n' > "$T/setup/docker/.env"
SOCK="$T/docker.sock"
# bound by a RELATIVE name: a unix socket path is limited to ~107 bytes, a long TMPDIR is not (item 11)
(cd "$T" && python3 -c 'import socket; socket.socket(socket.AF_UNIX).bind("docker.sock")')
ln -s "$FAKES/docker" "$T/bin/docker"; ln -s "$FAKES/curl" "$T/bin/curl"; ln -s "$FAKES/make" "$T/bin/make"
write_test_env() { printf 'DATABASE_NAME=alpha_test\nDATABASE_USER=alpha\nDATABASE_PASSWORD=pw-$x\nDOMAIN=alpha.test.local\nLOCALHOST_PORT_SSL=8443\n%s' "${1:-}" > "$P/env/test.env"; }
# prepare [VAR=value ...]: run with a clean environment; result in $out / $rc, logs in $T/log*
prepare() {
  : > "$T/log"; : > "$T/sql"; : > "$T/log.curl"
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
check "no password in any docker argument" test -z "$(grep -E 'Bo[A-Za-z0-9]{24}1|Fo[A-Za-z0-9]{24}1|pw-' "$T/log")"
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
# round 5 P7: a developer's framework .env / sessions in the mounted tests directory
mkdir -p "$P/tests/playwright/framework/fixtures"; printf 'BASE_URL=https://alpha.lt\n' > "$P/tests/playwright/framework/.env"
refused "a developer framework/.env in the checkout" "framework/.env exists - it would be readable inside the e2e container"
rm "$P/tests/playwright/framework/.env"; mkdir "$P/tests/playwright/framework/fixtures/.auth"
refused "cached login sessions in the checkout" "fixtures/.auth exists"
rmdir "$P/tests/playwright/framework/fixtures/.auth"; touch "$P/tests/playwright/framework/.env.example"
prepare
eq "the committed .env.example is not a credential" "$rc" "0"
# the shared test framework (tests/test-framework, mounted at /e2e/framework): a developer .env there is refused too,
# and its own lock file (the contract's dependencies.lock) is installed like tests/playwright's, into tf-deps
mkdir -p "$P/tests/test-framework/runner"; printf 'X=1\n' > "$P/tests/test-framework/.env"
refused "a developer .env in tests/test-framework" "test-framework/.env exists - it would be readable inside the e2e container"
rm "$P/tests/test-framework/.env"
cp "$FIX/tf-contract.json" "$P/tests/test-framework/runner/contract.json"
cp "$FIX/package.json" "$FIX/package-lock.json" "$P/tests/test-framework/runner/"
OUTD="$P/.generated/test/data/playwright"
prepare AUTOTEST_STAGE_HOSTS=stage.example.test,.stage.example.test 'AUTOTEST_MAIL_CHECK_URL=https://mail-check.example.test/{project}'
eq "tf: prepare with the shared framework's contract" "$rc" "0"
check "tf: its lock installed by a one-off container of the image into data/playwright/tf-deps" \
  grep -qF -- "-v $P/tests/test-framework/runner:/cfg:ro -v $P/.generated/test/data/playwright/tf-deps:/deps" "$T/log"
check "tf: ... marked with its own lock hash" \
  test "$(cat "$OUTD/tf-deps/node_modules/.autotest-lock.sha256" 2>/dev/null)" = "$(sha256sum "$P/tests/test-framework/runner/package-lock.json" | cut -d' ' -f1)"
check "tf: AUTOTEST_STAGE_HOSTS reaches autotest.env when set" grep -qx 'AUTOTEST_STAGE_HOSTS=stage.example.test,.stage.example.test' "$OUTD/autotest.env"
check "tf: AUTOTEST_MAIL_CHECK_URL reaches autotest.env when set" grep -qxF 'AUTOTEST_MAIL_CHECK_URL=https://mail-check.example.test/{project}' "$OUTD/autotest.env"
check "tf: an unset AUTOTEST_MAIL_CHECK_KEY is not written (no default)" test -z "$(grep AUTOTEST_MAIL_CHECK_KEY "$OUTD/autotest.env")"
prepare
check "tf: an unchanged lock is not installed again" test -z "$(grep -F ':/deps' "$T/log")"
check "tf: nothing set => no target settings in autotest.env" test -z "$(grep -E 'AUTOTEST_(STAGE_HOSTS|MAIL_CHECK)' "$OUTD/autotest.env")"
python3 -c 'import json, sys; c = json.load(open(sys.argv[1])); c["dependencies"]["lock"] = "../playwright/package-lock.json"; json.dump(c, open(sys.argv[1], "w"))' "$P/tests/test-framework/runner/contract.json"
refused "tf: a dependencies.lock outside the framework" "is not a package-lock.json inside it"
rm -r "$P/tests/test-framework"
refused "an active shop_url row on another domain (item 5)" "is not alpha.test.local - not the test copy" FAKE_SHOP_URL_BAD=1
refused "php-fpm can connect out" "can open a connection to the internet" FAKE_EGRESS=OPEN
refused "web container without a private address" "no private address" FAKE_WEB_IP=8.8.8.8
# A server backup loaded as is keeps real addresses: the runner gives its two accounts @example.test ones itself.
prepare FAKE_BO_EMAIL=x@example.test.imone.lt FAKE_FO_EMAIL=jonas@alpha.lt
eq "real account addresses are not a refusal" "$rc" "0"
check "the BO account gets employee<id>@example.test in the transaction" grep -q "SET email='employee1@example.test', passwd=" "$T/sql"
check "the FO account gets customer<id>@example.test in the transaction" grep -q "SET email='customer2@example.test', passwd=" "$T/sql"
check "the framework signs in with those addresses" grep -qx 'BO_USER=employee1@example.test' "$P/.generated/test/data/playwright/autotest.env"
refused "INTEGRATIONS_ENABLED in the environment" "INTEGRATIONS_ENABLED is set" INTEGRATIONS_ENABLED=couriers
write_test_env 'INTEGRATIONS_ENABLED="couriers"'
refused "INTEGRATIONS_ENABLED in env/test.env" 'INTEGRATIONS_ENABLED="couriers"'
write_test_env; sed -i 's/alpha_test/alpha/' "$P/env/test.env"
refused "not a *_test database" "is not a \*_test database"
write_test_env; sed -i 's/alpha.test.local/alpha.lt/' "$P/env/test.env"
refused "not a *.test.local domain" "is not a \*.test.local domain"
write_test_env
prepare FAKE_HTTP=000
check "a failing warm-up is reported, not hidden (C6)" test "$rc" = 4 -a -n "$(grep "answered '000'" <<<"$out")"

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
mv "$ATT" "$ATT.bak"; launch_refused "no attestation" "run make autotest-prepare first"; mv "$ATT.bak" "$ATT"
printf 'X=1\n' > "$P/tests/playwright/framework/.env"; launch_refused "a developer .env at run time (P7)" "framework/.env exists"; rm "$P/tests/playwright/framework/.env"
mkdir -p "$P/tests/test-framework"; printf 'X=1\n' > "$P/tests/test-framework/.env"
launch_refused "a developer .env in tests/test-framework at run time" "test-framework/.env exists"; rm -r "$P/tests/test-framework"

# ══ config/playwright/run-e2e.sh against fakes ═══════════════════════════════════════════════════
E="$T/e2e"; D="$E/data"
mkdir -p "$E/tests/framework/fixtures/.auth" "$E/tests/alpha" "$D/node_modules" "$E/bin"
touch "$E/tests/framework/playwright.config.ts" "$E/tests/alpha/alpha.ts"
printf 'LIVE_SECRET=1\n' > "$E/tests/framework/.env"
cp "$FIX/package-lock.json" "$E/tests/"; sha256sum "$E/tests/package-lock.json" | cut -d' ' -f1 > "$D/node_modules/.autotest-lock.sha256"
printf 'FO_USER=qa@example.test\nFO_PASSWORD=Fo-1\n' > "$D/autotest.env"
# the attestation as make autotest-prepare writes it, and a grant per run in the READ-ONLY tests dir
printf 'network alpha-test-network %s\nnetwork alpha-test-edge %s\ndatabase %s %s 172.30.0.3\nphp-fpm %s %s 172.30.0.4\nwebserver %s %s 172.30.0.5\n' \
  "$(printf '1%.0s' $(seq 64))" "$(printf '2%.0s' $(seq 64))" "$(printf 'a%.0s' $(seq 64))" "$(printf '5%.0s' $(seq 64))" \
  "$(printf 'b%.0s' $(seq 64))" "$(printf '6%.0s' $(seq 64))" "$(printf 'c%.0s' $(seq 64))" "$(printf '7%.0s' $(seq 64))" > "$D/stack.attest"
ASHA="$(sha256sum "$D/stack.attest" | cut -d' ' -f1)"
GRANT_AGE=0   # seconds; "none" = no grant file
GRANT_FOR=""  # the run id written INTO the grant (default: the run's own)
ln -s "$FAKES/node" "$E/bin/node"; ln -s "$FAKES/playwright" "$E/bin/playwright"
# e2e [VAR=value ...] [script args ...]: a fresh run id + its grant unless GRANT_AGE=none
e2e() {
  local vars=() args=() a
  for a in "$@"; do if [[ "$a" =~ ^[A-Z_0-9]+= ]]; then vars+=("$a"); else args+=("$a"); fi; done
  : > "$T/elog"; : > "$T/elog.probe"
  mkdir -p "$D/work"; touch "$D/work/SENTINEL"
  RUNID="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
  rm -rf "$E/tests/.autotest-run"; mkdir -p "$E/tests/.autotest-run"
  [ "$GRANT_AGE" = none ] || printf 'run %s\ncreated %s\nattestation %s\n' "${GRANT_FOR:-$RUNID}" "$(( $(date +%s) - GRANT_AGE ))" "$ASHA" > "$E/tests/.autotest-run/$RUNID"
  out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME="$T" E2E_SHOP=alpha E2E_CONFIG_DIR="$RT" E2E_TESTS_DIR="$E/tests" PLAYWRIGHT_DATA_DIR="$D" FAKE_LOG="$T/elog" SELENIUM_REMOTE_URL=http://127.0.0.1:9/ "${vars[@]}" sh "$RT/run-e2e.sh" --run-id "$RUNID" "${args[@]}" 2>&1)"
  rc=$?
}
e2e AUTOTEST_READ_ONLY=1 PROJECT_TEST_DIR=/x
eq "run-e2e: full run exit" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
check "hygiene first (network + import rules)" grep -q '^playwright test --config=playwright.unit.config.ts tests-unit/networkHygiene.unit.spec.ts' "$T/elog"
check "then the image's own confinement + private-field suites (items 8, F11)" grep -q '^playwright test --config=playwright.unit.config.ts tests-unit/confinementProxy.unit.spec.ts tests-unit/confinement.browser.unit.spec.ts tests-unit/isolatedWiring.unit.spec.ts tests-unit/isolatedBypass.unit.spec.ts tests-unit/runTarget.unit.spec.ts tests-unit/targetGrant.unit.spec.ts' "$T/elog"
check "the run grant is recorded as consumed" test -e "$D/.consumed-runs/$RUNID"
check "the host attestation for the framework names this run and the attestation hash (F8)" grep -q "\"runId\":\"$RUNID\".*\"attestationSha256\":\"$ASHA\"" "$D/work/.host-attestation.json"
check "SELENIUM_REMOTE_URL never reaches playwright (P7/F4)" test -z "$(grep -F 'SELENIUM=http' "$T/elog")"
check "every attested service is resolved from inside" test "$(grep -c '^probe dns ' "$T/elog.probe")" = 3 -a -n "$(grep -x 'probe dns php-fpm 172.30.0.4' "$T/elog.probe")"
check "egress probed with the FIXED public targets" grep -qx 'probe egress 1.1.1.1:443 8.8.8.8:53 --name example.com' "$T/elog.probe"
check "then the full run with the framework config" grep -q '^playwright test --config=playwright.config.ts --reporter=list,json,junit,html' "$T/elog"
check "developer machine: the framework's own worker default (no --workers)" test -z "$(grep -- '--workers' "$T/elog")"
check "isolated, project shop config, no project spec dir, inherited read-only switch dropped" grep -q "^playwright test --config=playwright.config.ts.*|AUTOTEST_TARGET=test|SHOP_CONFIG_DIR=$D/work/alpha|AUTOTEST_READ_ONLY=|PROJECT_TEST_DIR=|FO_PASSWORD=Fo-1|" "$T/elog"
check "no developer .env / sessions in the work copy" test ! -e "$D/work/framework/.env" -a ! -e "$D/work/framework/fixtures/.auth"
eq "results directory is private (umask 077)" "$(stat -c %a "$D/results")" "700"
e2e --read-only
check "read-only goes through run-target with the declared @deploy tag" grep -q '^node scripts/run-target.mjs @deploy --read-only -- --config=playwright.config.ts' "$T/elog"
mkdir -p "$E/tests/alpha/checkout"; printf 'x\n' > "$E/tests/alpha/checkout/old.spec.ts"
e2e
check "a spec in the older <shop>/ folder is not a project spec (only tests/playwright/specs/)" grep -q "^playwright test --config=playwright.config.ts.*|PROJECT_TEST_DIR=|" "$T/elog"
rm -r "$E/tests/alpha/checkout"
mkdir -p "$E/tests/specs/checkout"; printf 'import { test } from "../../framework/fixtures";\n' > "$E/tests/specs/checkout/pay.spec.ts"
e2e files=specs/checkout/pay.spec.ts
check "the project's own specs (tests/playwright/specs/**/*.spec.ts) run as the framework's project, from the work copy" grep -q "^playwright test --config=playwright.config.ts.*specs/checkout/pay.spec.ts|AUTOTEST_TARGET=test|SHOP_CONFIG_DIR=$D/work/alpha|AUTOTEST_READ_ONLY=|PROJECT_TEST_DIR=$D/work/specs|" "$T/elog"
e2e --read-only
check "  ... in the read-only check too" grep -q "^node scripts/run-target.mjs @deploy.*|PROJECT_TEST_DIR=$D/work/specs|" "$T/elog"
rm -r "$E/tests/specs"
# tests/playwright/shop.ts (one shop per env repo): the framework reads it through a re-export named for the shop
printf "export default { key: 'alpha' };\n" > "$E/tests/shop.ts"; rm "$E/tests/alpha/alpha.ts"
e2e
eq "run-e2e: the shop.ts layout" "$rc" "0"
check "shop.ts: SHOP_CONFIG_DIR is the work copy of tests/playwright (the framework reads its shop.ts)" grep -q "^playwright test --config=playwright.config.ts.*|SHOP_CONFIG_DIR=$D/work|" "$T/elog"
rm "$E/tests/shop.ts"
e2e
check "neither shop.ts nor <shop>/<shop>.ts => refused" test "$rc" = 2 -a -n "$(grep 'no shop config' <<<"$out")"
touch "$E/tests/alpha/alpha.ts"
e2e SHOP=../x
check "SHOP '../x' refused before anything is deleted (C5)" test "$rc" = 2 -a -e "$D/work/SENTINEL" -a -n "$(grep "SHOP '../x' is not a plain shop key" <<<"$out")"
e2e FAKE_PROBE='OPEN:1.1.1.1:443'
check "a container with a way out is refused before anything is deleted" test "$rc" = 3 -a -e "$D/work/SENTINEL" -a -n "$(grep 'can reach the outside' <<<"$out")"
e2e FAKE_PW_FAIL=confinement.browser
check "the image's confinement tests failing stop the run (item 8)" test "$rc" = 3 -a -z "$(grep -- '--config=playwright.config.ts' "$T/elog")" -a -n "$(grep 'confinement does not hold' <<<"$out")"
# a consumed grant cannot be used again (same run id, grant still present)
printf 'run %s\ncreated %s\nattestation %s\n' "$RUNID" "$(date +%s)" "$ASHA" > "$E/tests/.autotest-run/$RUNID"
out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME="$T" E2E_SHOP=alpha E2E_CONFIG_DIR="$RT" E2E_TESTS_DIR="$E/tests" PLAYWRIGHT_DATA_DIR="$D" FAKE_LOG="$T/elog" sh "$RT/run-e2e.sh" --run-id "$RUNID" 2>&1)"; rc=$?
check "a grant is consumed exactly once" test "$rc" = 2 -a -n "$(grep 'already consumed' <<<"$out")"
GRANT_FOR=0123456789abcdef0123456789abcdef; e2e; GRANT_FOR=""
check "a grant naming another run id => refused" test "$rc" = 2 -a -n "$(grep 'names another run' <<<"$out")"
cp "$D/stack.attest" "$D/stack.attest.bak"; echo "php-fpm eeee x 10.0.0.9" >> "$D/stack.attest"; e2e; mv "$D/stack.attest.bak" "$D/stack.attest"
check "an attestation altered inside the data dir => refused (sha in the read-only grant)" test "$rc" = 2 -a -n "$(grep 'not the attestation the host checked' <<<"$out")"
out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME="$T" E2E_SHOP=alpha E2E_CONFIG_DIR="$RT" E2E_TESTS_DIR="$E/tests" PLAYWRIGHT_DATA_DIR="$D" FAKE_LOG="$T/elog" sh "$RT/run-e2e.sh" 2>&1)"; rc=$?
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
  out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME=/tmp E2E_SHOP=alpha E2E_CONFIG_DIR="$RT" E2E_TESTS_DIR="$E/tests" PLAYWRIGHT_DATA_DIR="$D" \
    BASE_URL=https://alpha.test.local PLAYWRIGHT_JSON_OUTPUT_FILE="$D/report.json" PLAYWRIGHT_HTML_OUTPUT_DIR="$D/report" PLAYWRIGHT_HTML_OPEN=never \
    FAKE_LOG="$T/elog" "${vars[@]}" sh "$RT/run-e2e.sh" --server-ops-session "${args[@]}" 2>&1)"
  rc=$?
}
session AUTOTEST_SESSION=on --grep=@sanity --grep-invert=@slow tests/sanity --reporter=list,html,json
eq "session: a run without any host step or grant" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
check "session: setup's selection, reporters and report variables reach the suite; its --grep-invert is OR-ed with the @env: rule" \
  grep -qF "playwright test --config=playwright.config.ts --workers=1 --output=$D/test-output --grep-invert=(?:@slow)|^(?!.*@env:test\\b).*@env: --grep=@sanity tests/sanity --reporter=list,html,json|" "$T/elog"
check "session: the report variables reach the suite" grep -q "^playwright test --config=playwright.config.ts --workers=1 .*|JSONNAME=|JSONFILE=$D/report.json|" "$T/elog"
check "session: the framework runs in session mode, without a host attestation, modules from the read-only mount" \
  grep -q "^playwright test --config=playwright.config.ts.*|ISOLATION=server-ops-session|ATTEST=|.*|NODE_PATH=$E/tests/node_modules|" "$T/elog"
check "session: credentials from the gate account's read (dev set), never from an env file" grep -q '^playwright test --config=playwright.config.ts.*|FO_PASSWORD=dev12345|' "$T/elog"
check "session: the egress probe still runs (defence in depth)" grep -qx 'probe egress 1.1.1.1:443 8.8.8.8:53 --name example.com' "$T/elog.probe"
check "session: the unit checks do not write the session's report.json" grep -q "^playwright test --config=playwright.unit.config.ts tests-unit/confinementProxy.*|JSONFILE=|" "$T/elog"
check "session: only the report stays in /e2e/data (work copy, tmp and session.env removed)" test ! -e "$D/work" -a ! -e "$D/tmp" -a ! -e "$D/session.env"
# round 10: Server OPS decides the workers per run (AUTOTEST_WORKERS 1..8); the project default is
# AUTOTEST_WORKERS_DEFAULT; nothing => 1
session AUTOTEST_SESSION=on AUTOTEST_WORKERS=6 --reporter=list,html,json
check "session: the run's AUTOTEST_WORKERS=6 => --workers=6, before setup's own arguments" grep -qF "playwright test --config=playwright.config.ts --workers=6 --output=$D/test-output --grep-invert=^(?!.*@env:test\\b).*@env: --reporter=list,html,json|" "$T/elog"
session AUTOTEST_SESSION=on AUTOTEST_WORKERS_DEFAULT=3
check "session: only the project default AUTOTEST_WORKERS_DEFAULT=3 => --workers=3" grep -q "^playwright test --config=playwright.config.ts --workers=3 " "$T/elog"
session AUTOTEST_SESSION=on AUTOTEST_WORKERS=8 AUTOTEST_WORKERS_DEFAULT=3
check "session: the run's value wins over the project default" grep -q "^playwright test --config=playwright.config.ts --workers=8 " "$T/elog"
session AUTOTEST_SESSION=on AUTOTEST_WORKERS= AUTOTEST_WORKERS_DEFAULT=
check "session: both empty => --workers=1" grep -q "^playwright test --config=playwright.config.ts --workers=1 " "$T/elog"
for w in 0 9 12 x '1 --ui' -1; do
  session AUTOTEST_SESSION=on "AUTOTEST_WORKERS=$w"
  if [ "$rc" = 2 ] && [ -z "$(grep -- '--config=playwright.config.ts' "$T/elog")" ]; then ok; else no "session accepted AUTOTEST_WORKERS='$w'"; fi
done
session AUTOTEST_SESSION=on AUTOTEST_WORKERS_DEFAULT=9
check "session: an invalid project default => refused" test "$rc" = 2
# round 10: the outbound allowlist reaches the framework unchanged; a list without the egress proxy is refused
session AUTOTEST_SESSION=on "AUTOTEST_EGRESS_PROXY=http://ops-egress:3128" "AUTOTEST_EGRESS_ALLOW=fonts.googleapis.com:443,*.gstatic.com:443"
check "session: AUTOTEST_EGRESS_PROXY / _ALLOW reach the suite unchanged" grep -q "^playwright test --config=playwright.config.ts .*|EGRESS_PROXY=http://ops-egress:3128|EGRESS_ALLOW=fonts.googleapis.com:443,\*.gstatic.com:443|" "$T/elog"
# round 12: the admin folder (the deployment's PS_ADMIN_DIR via compose/test.yaml) and the shop source
session AUTOTEST_SESSION=on AUTOTEST_BO_PATH=admintestas
check "session: AUTOTEST_BO_PATH => BO_PATH=/admintestas; no mounted shop source => SOURCE_REPO is a path that does not exist" \
  grep -q "^playwright test --config=playwright.config.ts .*|BO_PATH=/admintestas|SOURCE_REPO=$D/no-shop-source-in-this-container|" "$T/elog"
mkdir -p "$T/shopsrc"; session AUTOTEST_SESSION=on "AUTOTEST_SHOP_SOURCE=$T/shopsrc"
check "session: a mounted shop source (AUTOTEST_SHOP_SOURCE) becomes SOURCE_REPO" grep -q "^playwright test --config=playwright.config.ts .*|SOURCE_REPO=$T/shopsrc|" "$T/elog"
session AUTOTEST_SESSION=on "AUTOTEST_SHOP_SOURCE=$T/not-mounted"
check "session: AUTOTEST_SHOP_SOURCE set but missing => refused (an error, not a skip)" test "$rc" = 2 -a -n "$(grep 'is not mounted as setup says' <<<"$out")"
check "the autotest overlay does not set AUTOTEST_SHOP_SOURCE (it would replace setup's /e2e/shop)" test -z "$(grep -E '^\s+AUTOTEST_SHOP_SOURCE:' "$OVERLAY")"
session AUTOTEST_SESSION=on "AUTOTEST_BO_PATH=../x"
check "session: an admin folder that is not a plain name => refused" test "$rc" = 2
check "the autotest overlay passes the deployment's PS_ADMIN_DIR" grep -qF '      AUTOTEST_BO_PATH: ${PS_ADMIN_DIR:-}' "$OVERLAY"
check "the autotest overlay passes the shop key (E2E_SHOP, default PROJECT_NAME)" grep -qF '      E2E_SHOP: ${E2E_SHOP:-${PROJECT_NAME}}' "$OVERLAY"
session AUTOTEST_SESSION=on SHOP= E2E_SHOP=alpha
check "session: the shop key comes from E2E_SHOP when SHOP is unset" test "$rc" = 0
session AUTOTEST_SESSION=on SHOP= E2E_SHOP=
check "session: no shop key at all => refused" test "$rc" = 2 -a -n "$(grep 'not a plain shop key' <<<"$out")"
session AUTOTEST_SESSION=on
check "session: no egress variables => none reach the suite (as before)" grep -q "^playwright test --config=playwright.config.ts .*|EGRESS_PROXY=|EGRESS_ALLOW=|" "$T/elog"
# Server OPS' variables are authoritative (TEST_EGRESS=off unsets them, TEST_EGRESS_DENY narrows them): a list
# that differs from config/autotest/egress-allow.txt runs unchanged - nothing compares the two
session AUTOTEST_SESSION=on "AUTOTEST_EGRESS_PROXY=http://ops-egress:3128" "AUTOTEST_EGRESS_ALLOW=other.example:443"
check "session: an env list that is not the file's runs as given (the env is authoritative)" grep -q "^playwright test --config=playwright.config.ts .*|EGRESS_ALLOW=other.example:443|" "$T/elog"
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
check "session: the test DB not as 030 leaves it => refused" test "$rc" = 2 -a -n "$(grep 'no tie marker' <<<"$out")" -a -z "$(grep -- '--config=playwright.config.ts' "$T/elog")"
session AUTOTEST_SESSION=on FAKE_PROBE='OPEN:1.1.1.1:443'
check "session: a container with a way out => refused" test "$rc" = 3
rm -rf "$E/tests/node_modules/mysql2"; session AUTOTEST_SESSION=on; mkdir -p "$E/tests/node_modules/mysql2"
check "session: make e2e-install did not run => refused" test "$rc" = 2 -a -n "$(grep 'make e2e-install' <<<"$out")"
session AUTOTEST_SESSION=on FAKE_SESSION_ENV='NODE_OPTIONS=--require /tmp/x.js\n'
check "session: an unknown key from the session read => refused (parsed, known keys only)" test "$rc" != 0

# ── the overlay passes Server OPS' per-run values into the Playwright container (round 10) ──
for v in 'AUTOTEST_WORKERS: ${AUTOTEST_WORKERS:-}' 'AUTOTEST_WORKERS_DEFAULT: ${AUTOTEST_WORKERS_DEFAULT:-1}' \
         'AUTOTEST_EGRESS_PROXY: ${AUTOTEST_EGRESS_PROXY:-}' 'AUTOTEST_EGRESS_ALLOW: ${AUTOTEST_EGRESS_ALLOW:-}' \
         'AUTOTEST_SESSION: ${TEST_SESSION:-off}'; do
  check "the autotest overlay passes into the Playwright container: $v" grep -qF "      $v" "$OVERLAY"
done

# ── Server OPS stage/live run: setup's make e2e url= (E2E_EXTERNAL=1, BASE_URL=target), round 7 ──
external() {
  local vars=() args=() a
  for a in "$@"; do if [[ "$a" =~ ^[A-Z_0-9]+= ]]; then vars+=("$a"); else args+=("$a"); fi; done
  : > "$T/elog"; : > "$T/elog.probe"; rm -rf "$D"; mkdir -p "$D"
  out="$(env -i PATH="$E/bin:/usr/bin:/bin" HOME=/tmp E2E_SHOP=alpha E2E_CONFIG_DIR="$RT" E2E_TESTS_DIR="$E/tests" PLAYWRIGHT_DATA_DIR="$D" \
    E2E_EXTERNAL=1 BASE_URL=https://stage.alpha.lt PLAYWRIGHT_JSON_OUTPUT_FILE="$D/report.json" PLAYWRIGHT_HTML_OUTPUT_DIR="$D/report" PLAYWRIGHT_HTML_OPEN=never \
    FAKE_LOG="$T/elog" "${vars[@]}" sh "$RT/run-e2e.sh" --server-ops-session "${args[@]}" 2>&1)"
  rc=$?
}
SEL='--grep=^(?=.*(?:(?<![\w@-])@stage(?![\w-])))(?=.*(?:(?<![\w@-])@deploy(?![\w-])))'
external "$SEL" --grep-invert=@stage-write --reporter=list,html,json
eq "external stage: runs without AUTOTEST_SESSION, a grant, a database or an env file" "$rc" "0"
[ "$rc" = 0 ] || echo "$out"
check "external stage: run-target @stage, read-only, not @stage-write, with setup's grep/invert/reporters, AUTOTEST_TARGET=stage, no project shop config" \
  grep -qF "node scripts/run-target.mjs @stage --exclude @stage-write --read-only -- --config=playwright.config.ts --workers=1 --output=$D/test-output $SEL --grep-invert=@stage-write --reporter=list,html,json|AUTOTEST_TARGET=stage|SHOP_CONFIG_DIR=|" "$T/elog"
check "external: no egress probe and no session read (the target is outside)" test ! -s "$T/elog.probe"
check "external: no direct full-suite playwright run (only run-target starts the suite)" test -z "$(grep '^playwright test --config=playwright.config.ts' "$T/elog")"
check "external: the hygiene + target/grant/base-URL unit checks run first, without writing report.json" \
  grep -q "^playwright test --config=playwright.unit.config.ts .*tests-unit/externalTarget.unit.spec.ts --reporter=line|.*|JSONFILE=|" "$T/elog"
check "external: no credentials reach the run" test -z "$(grep -v '|FO_PASSWORD=|' "$T/elog" | grep '^playwright')"
check "external: work copy and tmp removed afterwards" test ! -e "$D/work" -a ! -e "$D/tmp"
external BASE_URL=https://alpha.lt
check "external on the LIVE host: target live, @live AND @deploy, read-only" \
  grep -q "^node scripts/run-target.mjs @live --also @deploy --exclude @stage-write --read-only -- .*|AUTOTEST_TARGET=live|" "$T/elog"
external BASE_URL=https://presta8.magnusic.lt/alpha/
check "external on *.magnusic.lt: target stage" grep -q "|AUTOTEST_TARGET=stage|" "$T/elog"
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

# ══ run-e2e.sh with the shared test framework (app/tests/test-framework, runner contract tf-runner/1) ═══════════
# The contract is read by tf-contract.cjs with the REAL node (the fake node hands it on); everything else is faked.
if REAL_NODE="$(command -v node)"; then
  mkdir -p "$E/realbin"; ln -sf "$REAL_NODE" "$E/realbin/node"
  F="$E/framework"   # the framework's read-only checkout (/e2e/framework)
  mkdir -p "$F/runner" "$F/kit/scripts" "$F/tools/report" "$F/.git" "$F/node_modules/leftpad" "$F/reports"
  touch "$F/kit/playwright.config.ts" "$F/tools/report/playwright-reporter.ts"
  printf 'SECRET=1\n' > "$F/.env"
  TFW="$D/work/test-framework"; REP="$TFW/tools/report/playwright-reporter.ts"
  # dev_data: what make autotest-prepare leaves in the data directory (the earlier runs emptied it)
  dev_data() {
    mkdir -p "$D/node_modules/dotenv" "$D/node_modules/mysql2"
    sha256sum "$E/tests/package-lock.json" | cut -d' ' -f1 > "$D/node_modules/.autotest-lock.sha256"
    printf 'FO_USER=qa@example.test\nFO_PASSWORD=Fo-1\nAUTOTEST_STAGE_HOSTS=stage.example.test,.stage.example.test\n' > "$D/autotest.env"
    printf 'network alpha-test-network %s\nnetwork alpha-test-edge %s\ndatabase %s %s 172.30.0.3\nphp-fpm %s %s 172.30.0.4\nwebserver %s %s 172.30.0.5\n' \
      "$(printf '1%.0s' $(seq 64))" "$(printf '2%.0s' $(seq 64))" "$(printf 'a%.0s' $(seq 64))" "$(printf '5%.0s' $(seq 64))" \
      "$(printf 'b%.0s' $(seq 64))" "$(printf '6%.0s' $(seq 64))" "$(printf 'c%.0s' $(seq 64))" "$(printf '7%.0s' $(seq 64))" > "$D/stack.attest"
  }
  rm -rf "$D"; mkdir -p "$D"; dev_data
  [ -f "$E/tests/shop.ts" ] || printf "export const alpha = { key: 'alpha' };\n" > "$E/tests/shop.ts"
  # Without the contract: the framework checkout is ignored, the old framework runs as before.
  e2e "E2E_FRAMEWORK_DIR=$F"
  check "tf: no runner/contract.json => the old path (tests/playwright/framework, its own config and unit files)" \
    grep -q '^playwright test --config=playwright.config.ts --reporter=list,json,junit,html' "$T/elog"
  check "tf: ... and no test-framework work copy" test ! -e "$D/work/test-framework" -a -d "$D/work/framework"
  cp "$FIX/tf-contract.json" "$F/runner/contract.json"
  e2e "E2E_FRAMEWORK_DIR=$F"
  eq "tf: a developer run with the contract" "$rc" "0"
  [ "$rc" = 0 ] || echo "$out"
  check "tf: work copy <work>/playwright (the project's tests) next to <work>/test-framework" \
    test -f "$D/work/playwright/shop.ts" -a -f "$TFW/runner/contract.json" -a -f "$TFW/kit/playwright.config.ts" -a ! -e "$D/work/shop.ts"
  check "tf: the framework's .git, node_modules, reports and .env stay out of the work copy" \
    test ! -e "$TFW/.git" -a ! -e "$TFW/node_modules" -a ! -e "$TFW/reports" -a ! -e "$TFW/.env"
  check "tf: the project copy keeps its excludes (no node_modules, no .autotest-run, no old framework credentials)" \
    test ! -e "$D/work/playwright/node_modules" -a ! -e "$D/work/playwright/.autotest-run" -a ! -e "$D/work/playwright/framework/.env"
  check "tf: isolated gate 1 from the contract: hygiene with its grep, the kit's unit config" \
    grep -qF -- "playwright test --config=$TFW/kit/playwright.unit.config.ts --reporter=line networkHygiene.unit.spec.ts mailSafety.unit.spec.ts --grep=network hygiene|route.continue|imports a value from @playwright/test|AUTOTEST_TARGET=" "$T/elog"
  order="$(grep -E '^playwright test' "$T/elog" | sed -E 's/^playwright test --config=[^ ]* --reporter=line ([^ |]+).*/\1/; s/^playwright test --config=[^ ]*kit\/playwright\.config\.ts .*/SUITE/' | tr '\n' ' ')"
  eq "tf: the isolated gates in the contract's order, before the suite" "$order" "networkHygiene.unit.spec.ts confinementProxy.unit.spec.ts SUITE "
  check "tf: gate 2 lists the contract's specs in order" grep -qF -- "--reporter=line confinementProxy.unit.spec.ts confinement.browser.unit.spec.ts isolatedWiring.unit.spec.ts isolatedBypass.unit.spec.ts runTarget.unit.spec.ts targetGrant.unit.spec.ts|" "$T/elog"
  check "tf: no old tests-unit/ paths" test -z "$(grep 'tests-unit/' "$T/elog")"
  check "tf: no tf.config.ts => the kit's config, the unified reporter instead of list,json,junit,html, in the framework's cwd" \
    grep -qF "playwright test --config=$TFW/kit/playwright.config.ts --reporter=list,$REP --output=$D/results/test-output --grep-invert=" "$T/elog"
  check "tf: SHOP_CONFIG_DIR is <work>/playwright, the report goes to \$DATA/report (TF_REPORT_LIVE=0, kind e2e)" \
    grep -q "^playwright test --config=$TFW/kit/playwright.config.ts.*|SHOP_CONFIG_DIR=$D/work/playwright|.*|NODE_PATH=$D/node_modules|.*|PWD=$TFW|TF_REPORT=$D/report:0:e2e|" "$T/elog"
  check "tf: the gates write no unified report (their report goes to the console)" \
    test -z "$(grep 'unit.config.ts' "$T/elog" | grep -v '|TF_REPORT=::|')"
  check "tf: AUTOTEST_STAGE_HOSTS from autotest.env reaches the suite" grep -q "|STAGE_HOSTS=stage.example.test,.stage.example.test$" "$T/elog"
  mkdir -p "$E/tests/specs"; printf 'x\n' > "$E/tests/specs/a.spec.ts"
  e2e "E2E_FRAMEWORK_DIR=$F"
  check "tf: PROJECT_TEST_DIR is <work>/playwright/specs" grep -q "^playwright test --config=$TFW/kit/playwright.config.ts.*|PROJECT_TEST_DIR=$D/work/playwright/specs|" "$T/elog"
  rm -r "$E/tests/specs"
  printf 'export default {};\n' > "$E/tests/tf.config.ts"
  e2e "E2E_FRAMEWORK_DIR=$F"
  check "tf: the project's tf.config.ts (e2e.projectConfig) wins over the kit's config" \
    grep -qF "playwright test --config=$D/work/playwright/tf.config.ts --reporter=list,$REP " "$T/elog"
  e2e "E2E_FRAMEWORK_DIR=$F" --read-only
  check "tf: read-only goes through the contract's run-target with the project config and the unified reporter" \
    grep -qF "node $TFW/kit/scripts/run-target.mjs @deploy --read-only -- --config=$D/work/playwright/tf.config.ts --reporter=list,$REP --output=$D/results/test-output|" "$T/elog"
  rm "$E/tests/tf.config.ts"
  e2e "E2E_FRAMEWORK_DIR=$F" FAKE_PW_FAIL=isolatedBypass
  check "tf: a failing contract gate stops the run before the suite" \
    test "$rc" = 3 -a -z "$(grep -- "--config=$TFW/kit/playwright.config.ts" "$T/elog")" -a -n "$(grep 'confinement does not hold' <<<"$out")"
  # the framework's own packages (dependencies.lock): installed by make autotest-prepare into $DATA/tf-deps
  printf '{"lockfileVersion":3}\n' > "$F/runner/package-lock.json"
  e2e "E2E_FRAMEWORK_DIR=$F"
  check "tf: the framework's lock without its install => refused" test "$rc" = 2 -a -n "$(grep 'tests/test-framework/runner/package-lock.json - run make autotest-prepare' <<<"$out")"
  mkdir -p "$D/tf-deps/node_modules"; sha256sum "$F/runner/package-lock.json" | cut -d' ' -f1 > "$D/tf-deps/node_modules/.autotest-lock.sha256"
  e2e "E2E_FRAMEWORK_DIR=$F"
  check "tf: both installs on NODE_PATH, the project's first" grep -q "^playwright test --config=$TFW/kit/playwright.config.ts.*|NODE_PATH=$D/node_modules:$D/tf-deps/node_modules|" "$T/elog"
  rm -r "$D/node_modules/mysql2"; e2e "E2E_FRAMEWORK_DIR=$F"; mkdir -p "$D/node_modules/mysql2"
  check "tf: a package of dependencies.required in neither install => refused" test "$rc" = 2 -a -n "$(grep 'mysql2 (the framework' <<<"$out")"
  rm "$F/runner/package-lock.json"
  # contracts this setup does not run: refused before anything is deleted
  tf_contract() { python3 -c 'import json, sys; c = json.load(open(sys.argv[1])); exec(sys.argv[2]); json.dump(c, open(sys.argv[3], "w"))' "$FIX/tf-contract.json" "$1" "$F/runner/contract.json"; }
  for change in 'c["contract"] = "tf-runner/2"' 'c["setupCapability"] = "test-framework-v2"' 'c["e2e"]["config"] = "../x/playwright.config.ts"' \
                'c["e2e"]["unitGates"]["isolated"] = []' 'c["e2e"]["unitGates"]["external"][0]["specs"] = ["a b"]' \
                'c["e2e"]["unitGates"]["isolated"][0]["grep"] = "a\nb"' 'c["dependencies"]["required"] = ["$(id)"]'; do
    tf_contract "$change"; e2e "E2E_FRAMEWORK_DIR=$F"
    if [ "$rc" = 2 ] && [ -e "$D/work/SENTINEL" ] && grep -q 'is not a contract this setup runs' <<<"$out" && [ ! -s "$T/elog" ]; then ok; else no "tf: contract change accepted [$change] (rc=$rc): $out"; fi
  done
  printf '{not json' > "$F/runner/contract.json"; e2e "E2E_FRAMEWORK_DIR=$F"
  check "tf: an unreadable contract => refused" test "$rc" = 2 -a -n "$(grep 'not readable JSON' <<<"$out")"
  cp "$FIX/tf-contract.json" "$F/runner/contract.json"

  # Server OPS session: the caller's reporters stay, the unified reporter is added; the gates of the isolated mode
  session AUTOTEST_SESSION=on "E2E_FRAMEWORK_DIR=$F" --grep=@sanity --reporter=list,html,json
  eq "tf session: exit" "$rc" "0"
  [ "$rc" = 0 ] || echo "$out"
  check "tf session: the caller's reporters + the unified one, its report in \$DATA/tf-report (not the HTML report's dir)" \
    grep -qF "playwright test --config=$TFW/kit/playwright.config.ts --workers=1 --output=$D/test-output --grep-invert=^(?!.*@env:test\\b).*@env: --grep=@sanity --reporter=list,html,json,$REP|" "$T/elog"
  check "tf session: report variables" grep -q "^playwright test --config=$TFW/kit/playwright.config.ts.*|SHOP_CONFIG_DIR=$D/work/playwright|.*|JSONFILE=$D/report.json|" "$T/elog"
  check "tf session: ... TF_REPORT_DIR" grep -q "^playwright test --config=$TFW/kit/playwright.config.ts.*|TF_REPORT=$D/tf-report:0:e2e|" "$T/elog"
  check "tf session: the isolated gates run" test "$(grep -c "unit.config.ts" "$T/elog")" = 2
  session AUTOTEST_SESSION=on "E2E_FRAMEWORK_DIR=$F"
  check "tf session: no caller reporter => list + the unified reporter" grep -qF " --reporter=list,$REP|" "$T/elog"
  printf '{"lockfileVersion":3}\n' > "$F/runner/package-lock.json"
  session AUTOTEST_SESSION=on "E2E_FRAMEWORK_DIR=$F" "E2E_FRAMEWORK_MODULES_DIR=$E/tf-modules"
  check "tf session: the framework's lock without its mounted install (make e2e-install) => refused" test "$rc" = 2 -a -n "$(grep 'Server OPS must run make e2e-install' <<<"$out")"
  mkdir -p "$E/tf-modules"
  session AUTOTEST_SESSION=on "E2E_FRAMEWORK_DIR=$F" "E2E_FRAMEWORK_MODULES_DIR=$E/tf-modules"
  check "tf session: the read-only installs on NODE_PATH, the project's first" grep -q "^playwright test --config=$TFW/kit/playwright.config.ts.*|NODE_PATH=$E/tests/node_modules:$E/tf-modules|" "$T/elog"
  rm "$F/runner/package-lock.json"

  # Server OPS stage/live run (url=): the external gates, run-target of the contract, SHOP_CONFIG_DIR set
  external "E2E_FRAMEWORK_DIR=$F" --reporter=list,html,json
  eq "tf external: exit" "$rc" "0"
  [ "$rc" = 0 ] || echo "$out"
  check "tf external: the contract's external gate" grep -qF "playwright test --config=$TFW/kit/playwright.unit.config.ts --reporter=line networkHygiene.unit.spec.ts mailSafety.unit.spec.ts runTarget.unit.spec.ts targetGrant.unit.spec.ts externalTarget.unit.spec.ts|" "$T/elog"
  check "tf external: only the external gate" test "$(grep -c "unit.config.ts" "$T/elog")" = 1
  check "tf external: run-target of the contract, the caller's reporters unchanged, SHOP_CONFIG_DIR=<work>/playwright" \
    grep -qF "node $TFW/kit/scripts/run-target.mjs @stage --exclude @stage-write --read-only -- --config=$TFW/kit/playwright.config.ts --workers=1 --output=$D/test-output --reporter=list,html,json|AUTOTEST_TARGET=stage|SHOP_CONFIG_DIR=$D/work/playwright|" "$T/elog"
  external "E2E_FRAMEWORK_DIR=$F" FAKE_PW_FAIL=externalTarget
  check "tf external: a failing gate stops the run before run-target" test "$rc" = 3 -a -z "$(grep '^node ' "$T/elog")"
  rm -rf "$D"; mkdir -p "$D"; dev_data
else
  echo "SKIP: the shared test framework's runner tests need node"
fi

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
      if (/^SHOW DATABASES/.test(sql)) return [db.schemas.map((n) => ({ Database: n }))];
      if (/ps_employee/.test(sql)) return [[{ email: db.bo, gatoken: db.gatoken ?? '' }]];
      if (/ps_gdpr_approval/.test(sql)) {
        if (!/x\.id_customer = 2\)/.test(sql) || !/is_mandatory = 1 AND ga\.type = 'default'/.test(sql)) throw new Error('unexpected gdpr SQL ' + sql);
        return [[{ missing: db.missing ?? 0 }]];
      }
      if (/ps_customer/.test(sql)) return [[{ id_customer: 2, email: db.fo, lastname: db.lastname }]];
      throw new Error('unexpected SQL ' + sql);
    },
  };
};
JS
  senv() { out="$(env -i PATH="$PATH" BASE_URL=https://alpha.test.local FAKE_DB="$1" node "$RT/session-env.cjs" "$FM" 2>&1)"; rc=$?; }
  GOOD='{"schemas":["information_schema","alpha_test"],"bo":"employee1@example.test","fo":"customer2@example.test","lastname":"Autotestabcdefghijklmnop"}'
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
    AUTOTEST_MOCK_HOSTS=igw-demo.every-pay.com,esiunta.dpd.lt FAKE_DNS="$1" node "$RT/session-env.cjs" "$FM" 2>&1)"; rc=$?; }
  msenv '{"mock":["172.30.0.9"],"igw-demo.every-pay.com":["172.30.0.9"],"esiunta.dpd.lt":["172.30.0.9"]}'
  eq "session-env: the mock simulator" "$rc" "0"
  check "session-env: the mock's attested address" grep -qx 'AUTOTEST_MOCK_ADDRESSES=172.30.0.9' <<<"$out"
  msenv '{"mock":["172.30.0.9"],"igw-demo.every-pay.com":["172.30.0.9"],"esiunta.dpd.lt":["93.184.216.34"]}'
  check "session-env: a mocked host that is not the mock => refused" test "$rc" = 1 -a -z "$(grep 'PASSWORD=' <<<"$out")"
  msenv '{"mock":["93.184.216.34"],"igw-demo.every-pay.com":["93.184.216.34"],"esiunta.dpd.lt":["93.184.216.34"]}'
  check "session-env: a mock outside the private ranges => refused" test "$rc" = 1
  senv "$GOOD"
  check "session-env: no simulator => no mock address" test -z "$(grep AUTOTEST_MOCK <<<"$out")"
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
