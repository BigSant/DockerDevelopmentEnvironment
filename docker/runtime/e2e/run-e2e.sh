#!/bin/sh
# Runs the shared Playwright framework (tests/playwright/framework, a git submodule) for this
# project's shop inside setup's ENV=test Playwright service. Two entries:
#
#   DEVELOPER MACHINE - make autotest-e2e (on the host; checks the containers before and after the run):
#     make autotest-e2e | make autotest-e2e tests/sanity | make autotest-e2e --read-only
#     -> sh /e2e/config/run-e2e.sh --run-id <id> [--owner <uid>:<gid>] [--read-only] [playwright args]
#
#   SERVER OPS TEST SESSION (setup v5.10.0 test-session-v4) - `make e2e json=1 container=<run>` of the
#   TRUSTED commit with setup's default PLAYWRIGHT_COMMAND:
#     -> sh /e2e/config/run-e2e.sh --server-ops-session [--grep=.. --grep-invert=.. files.. --reporter=list,html,json]
#     Only when AUTOTEST_SESSION=on, which setup's autotest overlay (docker/playwright/autotest.yml) sets from setup's TEST_SESSION.
#     No host step runs there: the isolation is setup-server's validated session model; this script
#     keeps the in-container checks as defence in depth (egress probe, the read-only gate account, the
#     database marker, the sentinels and the framework's gate) and leaves the report where Server OPS
#     reads it (/e2e/data/report.json, /e2e/data/report/, attachments under /e2e/data/test-output).
#
#   SERVER OPS STAGE / LIVE RUN (no session) - setup's `make e2e url=<target address> data=<dir> json=1`
#   with the same PLAYWRIGHT_COMMAND: setup runs the image on Docker's bridge network with
#   E2E_EXTERNAL=1 and BASE_URL=<target address>. EXTERNAL mode: no stack, no database, no session
#   check and no egress probe (the target is outside by definition). AUTOTEST_TARGET=stage (a stage.* /
#   *.magnusic.lt host) or live (anything else) and the framework's scripts/run-target.mjs: read-only,
#   only tests that DECLARE @stage (not @stage-write) - for live @live AND @deploy - AND-ed with setup's
#   own --grep (Server OPS' tag rule); the framework checks BASE_URL against that target.
#
# A bare `make e2e` is refused: on a developer machine it has no --run-id and no grant; its default
# PLAYWRIGHT_COMMAND (--server-ops-session) is refused outside a session (AUTOTEST_SESSION is off).
# THE SHARED TEST FRAMEWORK (app/tests/test-framework, read-only at /e2e/framework): only when its runner contract
# (runner/contract.json, tf-runner/1) is there, the run follows the contract (TF_* below): the work copy holds
# <work>/playwright (the project's tests) and <work>/test-framework side by side, as on the host; the config, the
# unit gates, run-target and the unified reporter come from the contract. Without it, everything is as before.
# E2E_CONFIG_DIR / E2E_TESTS_DIR / E2E_FRAMEWORK_DIR / E2E_FRAMEWORK_MODULES_DIR exist only so
# tests/autotest/test-scripts.sh can run this with fakes.
set -eu
CONFIG="${E2E_CONFIG_DIR:-/e2e/config}"
TESTS="${E2E_TESTS_DIR:-/e2e/tests}"
FRAMEWORK="${E2E_FRAMEWORK_DIR:-/e2e/framework}"
. "$CONFIG/e2e-lib.sh"
die() { echo "run-e2e: $1" >&2; exit "${2:-3}"; }
# What this setup offers the framework (docker/project.mk SETUP_CAPABILITIES says the same).
TF_CAPABILITIES="test-framework-v1"
TF_CONTRACT=""
[ ! -f "$FRAMEWORK/runner/contract.json" ] || TF_CONTRACT="$FRAMEWORK/runner/contract.json"

# Traces, saved sessions, screenshots and reports can hold cookies and tokens: private files only
# (the container runs as the invoking account in setup >= 5.10; see --owner for older ones).
umask 077

DATA="${PLAYWRIGHT_DATA_DIR:-/e2e/data}"
WORK="$DATA/work"
RESULTS="$DATA/results"
ENV_FILE="$DATA/autotest.env"
SHOP="${SHOP:-${E2E_SHOP:-}}"
valid_shop "$SHOP" || die "SHOP '$SHOP' is not a plain shop key" 2
export SHOP
READ_ONLY=0
SESSION=0
EXTERNAL=0
RUN_ID=""
OWNER=""
while [ $# -gt 0 ]; do
  case "$1" in
    --server-ops-session) SESSION=1; shift ;;
    --run-id) RUN_ID="${2:-}"; shift 2 || die "--run-id needs a value" 2 ;;
    --owner) OWNER="${2:-}"; shift 2 || die "--owner needs a value" 2 ;;
    --read-only) READ_ONLY=1; shift ;;
    *) break ;;
  esac
done
case "$OWNER" in ''|[0-9]*:[0-9]*) ;; *) die "--owner must be <uid>:<gid>" 2 ;; esac
case "$OWNER" in *[!0-9:]*) die "--owner must be <uid>:<gid>" 2 ;; esac
if [ "${E2E_EXTERNAL:-}" = 1 ]; then
  # setup's url= run: it is what Server OPS starts for target stage/live (PLAYWRIGHT_COMMAND carries
  # --server-ops-session for the test target; here it means nothing).
  [ "${AUTOTEST_SESSION:-}" != on ] || die "E2E_EXTERNAL=1 inside a test session - refusing" 2
  [ -z "$RUN_ID$OWNER" ] || die "an external run (E2E_EXTERNAL=1, make e2e url=) takes no --run-id or --owner" 2
  EXTERNAL=1
  SESSION=0
  host="$(printf '%s' "${BASE_URL:-}" | sed -n -E 's#^https://([A-Za-z0-9.-]+)(/.*)?$#\1#p' | tr 'A-Z' 'a-z')"
  [ -n "$host" ] || die "E2E_EXTERNAL=1 needs BASE_URL=https://<host>[/path] (setup's url=)" 2
  case "$host" in
    stage.*|*.magnusic.lt) TARGET=stage ;;
    *) TARGET=live ;;
  esac
elif [ "$SESSION" = 1 ]; then
  [ "${AUTOTEST_SESSION:-}" = on ] || die "--server-ops-session only inside a Server OPS test session (AUTOTEST_SESSION=on comes from setup's autotest overlay (docker/playwright/autotest.yml) and setup's TEST_SESSION) - on a developer machine run make autotest-e2e" 2
  [ -z "$RUN_ID$OWNER" ] && [ "$READ_ONLY" = 0 ] || die "--server-ops-session takes no --run-id, --owner or --read-only" 2
fi

[ "$SESSION" = 1 ] || [ "$EXTERNAL" = 1 ] || [ -f "$ENV_FILE" ] || die "$ENV_FILE missing - run make autotest-prepare on the host after make test-prepare" 2
if [ -n "$TF_CONTRACT" ]; then
  read_tf_contract "$CONFIG/tf-contract.cjs" "$TF_CONTRACT" $TF_CAPABILITIES \
    || die "refusing: $TF_CONTRACT is not a contract this setup runs (see above)" 2
else
  [ -f "$TESTS/framework/playwright.config.ts" ] || die "$TESTS/framework is empty - git submodule update --init tests/playwright/framework" 2
fi
# The project's shop overlay: tests/playwright/shop.ts (the env repo holds one shop's tests); before that layout,
# tests/playwright/<shop>/<shop>.ts, still read when shop.ts is absent.
[ -f "$TESTS/shop.ts" ] || [ -f "$TESTS/$SHOP/$SHOP.ts" ] || die "no shop config: $TESTS/shop.ts (or the older $TESTS/$SHOP/$SHOP.ts)" 2

# Workers (Server OPS session and stage/live run only): Server OPS decides per run (AUTOTEST_WORKERS, 1..8,
# 2026-11-30 contract); without it the project's AUTOTEST_WORKERS_DEFAULT (env/common.env via setup's autotest overlay),
# else 1 - the first session container (1 GB) was OOM-killed with the framework's 4 (2026-11-27). An external run
# (setup's fixed `docker run` environment) gets what reaches it, normally nothing => 1. Passed as --workers, not
# CI=1: CI also turns on retries: 2 (every failure runs three times, with a trace) and forbidOnly. The
# developer-machine path keeps the framework default.
WORKERS="${AUTOTEST_WORKERS:-${AUTOTEST_WORKERS_DEFAULT:-1}}"
if [ "$SESSION" = 1 ] || [ "$EXTERNAL" = 1 ]; then
  case "$WORKERS" in [1-8]) ;; *) die "AUTOTEST_WORKERS / AUTOTEST_WORKERS_DEFAULT must be 1..8, got '$WORKERS'" 2 ;; esac
fi
# Outbound allowlist (2026-11-30 contract): a list without Server OPS' egress proxy is refused here already;
# the framework's gate validates both in full (helpers/isolatedEnv.ts egressConfig) and its confinement proxy
# chains exactly the listed endpoints through that proxy.
[ -z "${AUTOTEST_EGRESS_ALLOW:-}" ] || [ -n "${AUTOTEST_EGRESS_PROXY:-}" ] \
  || die "AUTOTEST_EGRESS_ALLOW is set without AUTOTEST_EGRESS_PROXY - a listed host may never be reached directly" 2

# 0. ONE run per project at a time, before anything is deleted. The lock lives in the shared data
# directory (every `make e2e` container mounts it) and is a kernel lock on an open descriptor: it
# disappears with the container, so an interrupted run never leaves a stale lock behind.
exec 9>"$DATA/.run-e2e.lock"
flock -n 9 || die "another e2e run of this project holds $DATA/.run-e2e.lock - refusing to touch its work/results"

PROBE="$CONFIG/e2e-probe.cjs"
if [ "$SESSION" = 0 ] && [ "$EXTERNAL" = 0 ]; then
  # 1. No way out (setup's autotest overlay), checked on every run:
  #    - the one-time grant make autotest-e2e wrote for THIS run id seconds ago, after re-checking EVERY
  #      container on the host (stack_check); it lies in $TESTS (READ-ONLY here), is consumed once, and
  #      records the sha256 of the attestation in $DATA/stack.attest, which must still match;
  #    - each attested service still resolves to its attested address from inside;
  GRANT_SHA="$(consume_run_grant "$TESTS/.autotest-run" "$RUN_ID" "$(date +%s)" "$DATA/.consumed-runs")" || die "refusing: no valid run grant (see above)" 2
  attested="$(cat "$DATA/stack.attest" 2>/dev/null || true)"
  [ "$(printf '%s\n' "$attested" | sha256sum | cut -d' ' -f1)" = "$GRANT_SHA" ] || die "refusing: $DATA/stack.attest is not the attestation the host checked" 2
  printf '%s\n' "$attested" | check_stack_dns "$PROBE" || die "refusing: an ENV=test container is not the one make autotest-e2e checked - run make autotest-prepare again"
fi
#    - from INSIDE this container nothing outside answers (both ENV=test paths; not an external run,
#      whose target IS outside).
[ "$EXTERNAL" = 1 ] || probe="$(egress_probe "$PROBE")" || die "refusing: this container can reach the outside ($probe) - the ENV=test network is not internal"

# 2. Writable copy of the read-only test tree (~15 MB, into the data directory - the root is
# read-only and /tmp is 256 MB in a session). Never the developer's own framework/.env or cached
# login sessions (fixtures/.auth). Every path that is deleted is checked to lie inside $DATA first.
for d in "$WORK" "$RESULTS"; do inside "$DATA" "$d" && [ "$d" != "$DATA" ] || die "refusing to delete '$d' (outside $DATA)"; done
# PW: the work copy of the tests (<work> itself; with the framework's contract <work>/playwright, next to
# <work>/test-framework, so the project's @tf/* paths (../test-framework/*) resolve as on the host).
PW="$WORK"
[ -z "$TF_CONTRACT" ] || PW="$WORK/playwright"
rm -rf "$WORK"
mkdir -p "$WORK" "$PW" "$DATA/tmp"
tar -C "$TESTS" --exclude=./framework/.git --exclude=./framework/node_modules --exclude=./node_modules \
    --exclude=./framework/reports --exclude=./framework/playwright-report \
    --exclude=./framework/.env --exclude='./framework/.env.*' --exclude=./framework/fixtures/.auth --exclude=./.autotest-run \
    -cf - . | tar -C "$PW" -xf -
[ ! -e "$PW/framework/.env" ] && [ ! -e "$PW/framework/fixtures/.auth" ] || die "credentials leaked into the work copy"
if [ -n "$TF_CONTRACT" ]; then
  TFW="$WORK/test-framework"
  mkdir -p "$TFW"
  tar -C "$FRAMEWORK" --exclude=./.git --exclude=./node_modules --exclude=./reports --exclude=./playwright-report \
      --exclude=./.env --exclude='./.env.*' -cf - . | tar -C "$TFW" -xf -
  [ ! -e "$TFW/.env" ] || die "credentials leaked into the work copy"
fi
# Browser profiles and other temporary files go to the data directory, not the 256 MB /tmp.
export TMPDIR="$DATA/tmp"

# 3. dotenv + mysql2 (tests/playwright/package-lock.json). Session: setup's `make e2e-install`, mounted
# read-only at $TESTS/node_modules. Developer machine: make autotest-prepare, into $DATA/node_modules.
if [ "$SESSION" = 1 ] || [ "$EXTERNAL" = 1 ]; then
  MODULES="$TESTS/node_modules"
  [ -d "$MODULES/mysql2" ] && [ -d "$MODULES/dotenv" ] || die "dotenv/mysql2 missing in $MODULES - Server OPS must run make e2e-install" 2
else
  MODULES="$DATA/node_modules"
  WANT="$(sha256sum "$TESTS/package-lock.json" | cut -d' ' -f1)"
  [ "$(cat "$MODULES/.autotest-lock.sha256" 2>/dev/null || true)" = "$WANT" ] \
    || die "dotenv/mysql2 are not installed for tests/playwright/package-lock.json - run make autotest-prepare on the host" 2
fi
export NODE_PATH="$MODULES"
# The framework's own packages (its contract's dependencies.lock, when it has one): installed the same way into a
# node_modules of their own - Server OPS: make e2e-install, read-only at /e2e/framework-modules; developer machine:
# make autotest-prepare, into $DATA/tf-deps/node_modules - and on NODE_PATH after the project's.
if [ -n "$TF_CONTRACT" ]; then
  if [ -n "$TF_LOCK" ] && [ -f "$TFW/$TF_LOCK" ]; then
    if [ "$SESSION" = 1 ] || [ "$EXTERNAL" = 1 ]; then
      TF_MODULES="${E2E_FRAMEWORK_MODULES_DIR:-/e2e/framework-modules}"
      [ -d "$TF_MODULES" ] || die "the framework's packages ($TF_LOCK) are not mounted at $TF_MODULES - Server OPS must run make e2e-install" 2
    else
      TF_MODULES="$DATA/tf-deps/node_modules"
      WANT="$(sha256sum "$TFW/$TF_LOCK" | cut -d' ' -f1)"
      [ "$(cat "$TF_MODULES/.autotest-lock.sha256" 2>/dev/null || true)" = "$WANT" ] \
        || die "the framework's packages are not installed for tests/test-framework/$TF_LOCK - run make autotest-prepare on the host" 2
    fi
    export NODE_PATH="$MODULES:$TF_MODULES"
  fi
  for package in $TF_REQUIRED; do
    found=0
    for dir in $(printf '%s' "$NODE_PATH" | tr ':' ' '); do [ ! -d "$dir/$package" ] || found=1; done
    [ "$found" = 1 ] || die "$package (the framework's dependencies.required) is in none of $NODE_PATH - run make e2e-install / make autotest-prepare" 2
  done
fi

# 4. Credentials and test-DB access. Developer machine: written by make autotest-prepare. Session:
# read inside the container through the read-only gate account (session-env.cjs). Both PARSED as
# KEY=VALUE lines, never sourced; only known keys are accepted.
if [ "$SESSION" = 1 ]; then
  node "$CONFIG/session-env.cjs" "$MODULES" > "$DATA/session.env" || die "refusing: the session's environment could not be read - session-env says why on the line above (the test database as 025/030 leave it, the shop's host, the mock)" 2
  load_autotest_env "$DATA/session.env"
elif [ "$EXTERNAL" = 0 ]; then
  load_autotest_env "$ENV_FILE"
fi
# (An external run reads no credentials: no login in a stage/live run until a Vault storage state.)

if [ "$SESSION" = 1 ]; then
  # The admin folder: the deployment's own PS_ADMIN_DIR (setup's autotest overlay), never guessed.
  case "${AUTOTEST_BO_PATH:-}" in
    '') ;;
    *[!A-Za-z0-9_-]*) die "AUTOTEST_BO_PATH '${AUTOTEST_BO_PATH}' is not an admin folder name" 2 ;;
    *) export BO_PATH="/$AUTOTEST_BO_PATH" ;;
  esac
fi
# The shop's own source (mail templates and other source-reading specs): setup >= 5.15 mounts it read-only
# and names it in AUTOTEST_SHOP_SOURCE (ENV=test: a session or a developer's; never for url= runs). Set => it
# must exist (an error, not a skip) and the framework reads it. Unset => a path that does not exist, so those
# specs skip with the reason - the framework's default (<work>/<shop>) is this project's shop-config folder.
if [ -n "${AUTOTEST_SHOP_SOURCE:-}" ]; then
  [ -d "$AUTOTEST_SHOP_SOURCE" ] || die "AUTOTEST_SHOP_SOURCE=$AUTOTEST_SHOP_SOURCE is not a directory - the shop's code is not mounted as setup says" 2
  export SOURCE_REPO="$AUTOTEST_SHOP_SOURCE"
else
  export SOURCE_REPO="$DATA/no-shop-source-in-this-container"
fi

if [ "$EXTERNAL" = 1 ]; then
  # The framework's own reviewed shop config (a project config is refused outside ENV=test); its
  # declared LIVE baseUrl is replaced by BASE_URL, checked against the target (externalTargetBaseUrl).
  export AUTOTEST_TARGET="$TARGET"
  unset SHOP_CONFIG_DIR
else
  export AUTOTEST_TARGET=test
fi
# The project's own shop config (boPath, isolatedSentinels, isolatedModules): the framework reads
# <SHOP_CONFIG_DIR>/shop.ts, so SHOP_CONFIG_DIR is the work copy of tests/playwright; the older layout
# (tests/playwright/<shop>/<shop>.ts, no shop.ts) keeps its folder, where the framework finds <shop>.ts.
# The old framework reads it in ENV=test only; the shared one (its contract) in every mode, external included.
if [ "$EXTERNAL" = 0 ] || [ -n "$TF_CONTRACT" ]; then
  if [ -f "$PW/shop.ts" ]; then
    export SHOP_CONFIG_DIR="$PW"
  else
    export SHOP_CONFIG_DIR="$PW/$SHOP"
  fi
fi
# The framework's run lock is pid-based and every `docker compose run` is a fresh pid namespace, so it
# stays container-local; step 0 is what keeps two runs of this project apart.
export RUN_LOCK_DIR="$DATA/tmp/.run-locks"
# No NODE_TLS_REJECT_UNAUTHORIZED: the framework ignores the local certificate only in contexts that
# go through its allowlist proxy (fixtures/mailGuard.ts).
unset AUTOTEST_READ_ONLY PW_READ_ONLY_TARGET AUTOTEST_TARGET_GRANT PROJECT_TEST_DIR NODE_TLS_REJECT_UNAUTHORIZED \
  SELENIUM_REMOTE_URL SELENIUM_REMOTE_CAPABILITIES SELENIUM_REMOTE_HEADERS PLAYWRIGHT_PROXY_BYPASS_FOR_TESTING \
  PLAYWRIGHT_DISABLE_FORCED_CHROMIUM_PROXIED_LOOPBACK PW_TEST_CONNECT_WS_ENDPOINT PW_TEST_CONNECT_HEADERS \
  PW_TEST_CONNECT_EXPOSE_NETWORK PW_TEST_REUSE_CONTEXT PW_CHROMIUM_ATTACH_TO_OTHER AUTOTEST_UNIT_RUNNER \
  AUTOTEST_ISOLATION AUTOTEST_HOST_ATTESTATION AUTOTEST_RUN_ID PROJECT_TEST_DIR
# The project's own specs (tests/playwright/specs/**/*.spec.ts; they import the framework's fixtures from ../framework):
# ENV=test only, from the same read-only work copy. The framework runs them as its `project` Playwright project
# (playwright.config.ts PROJECT_TEST_DIR, explicit here; the framework would also find <SHOP_CONFIG_DIR>/specs) and skips
# its own tests/shops/<shop>/ copies, so nothing runs twice; setup's grep/files selection applies to them as to every
# spec. No project spec => the framework's suite as before.
if [ "$EXTERNAL" = 0 ] && [ -n "$(find "$PW/specs" -type f \( -name '*.spec.ts' -o -name '*.spec.js' -o -name '*.spec.mjs' \) -print 2>/dev/null | head -n 1)" ]; then
  export PROJECT_TEST_DIR="$PW/specs"
fi
if [ "$EXTERNAL" = 1 ]; then :
elif [ "$SESSION" = 1 ]; then
  # The framework's SAFE in a session: setup-server's isolation, plus its OWN egress probe (helpers/
  # isolatedEnv.ts sessionIsolationProblem) - no host attestation exists there.
  export AUTOTEST_ISOLATION=server-ops-session
else
  # The framework's SAFE needs this run's host attestation (round 5 F8): the run id and the attestation
  # sha256 the host check recorded in the grant this script consumed.
  export AUTOTEST_RUN_ID="$RUN_ID"
  export AUTOTEST_HOST_ATTESTATION="$WORK/.host-attestation.json"
  printf '{"runId":"%s","created":%s000,"attestationSha256":"%s"}\n' "$RUN_ID" "$(date +%s)" "$GRANT_SHA" > "$AUTOTEST_HOST_ATTESTATION"
fi

# What the suite runs with: the old framework's own files (relative to its folder), or the contract's.
PW_CONFIG=playwright.config.ts
RUN_TARGET=scripts/run-target.mjs
REPORTERS=list,json,junit,html
if [ -n "$TF_CONTRACT" ]; then
  # The project's own config (tests/playwright/<e2e.projectConfig>, tf.config.ts) when it has one, else the kit's.
  if [ -n "$TF_PROJECT_CONFIG" ] && [ -f "$PW/$TF_PROJECT_CONFIG" ]; then
    PW_CONFIG="$PW/$TF_PROJECT_CONFIG"
  else
    PW_CONFIG="$TFW/$TF_CONFIG"
  fi
  RUN_TARGET="$TFW/$TF_RUN_TARGET"
  # The unified run report (developer machine): the framework's reporter writes each test into $DATA/report's inbox
  # (TF_REPORT_LIVE=0: no python3 in this image); make autotest-e2e's host side adds the inbox after the run.
  REPORTERS="list,$TFW/$TF_REPORTER"
  cd "$TFW/$TF_CWD"
else
  cd "$WORK/framework"
fi
if [ "$EXTERNAL" = 1 ]; then
  # 5e. External run: the hygiene the mail guard leans on, and the target/grant/base-URL rules this run
  # depends on (no confinement proxy exists in a stage/live run, so its browser tests are not run).
  if [ -n "$TF_CONTRACT" ]; then
    tf_unit_gates external "$TFW/$TF_UNIT_CONFIG" \
      || die "refusing: the framework's hygiene / target rules fail with this image's Playwright (see above)"
  else
    env -u PLAYWRIGHT_JSON_OUTPUT_FILE -u PLAYWRIGHT_HTML_OUTPUT_DIR \
      playwright test --config=playwright.unit.config.ts tests-unit/networkHygiene.unit.spec.ts tests-unit/mailSafety.unit.spec.ts \
      tests-unit/runTarget.unit.spec.ts tests-unit/targetGrant.unit.spec.ts tests-unit/externalTarget.unit.spec.ts --reporter=line \
      || die "refusing: the framework's hygiene / target rules fail with this image's Playwright (see above)"
  fi
  # 6e. Exactly the tests that DECLARE the target's tag, read-only, granted by run-target (the gate stops
  # any other AUTOTEST_TARGET=stage|live run), AND-ed with setup's selection and its reporters ("$@").
  # The mail-safety gate measures through asana.local MCP: unreachable / no key here => not proven =>
  # read-only (as the run already is). Results: /e2e/data/report.json, attachments /e2e/data/test-output.
  set +e
  if [ "$TARGET" = stage ]; then
    node "$RUN_TARGET" @stage --exclude @stage-write --read-only -- --config="$PW_CONFIG" --workers="$WORKERS" --output="$DATA/test-output" "$@"
  else
    node "$RUN_TARGET" @live --also @deploy --exclude @stage-write --read-only -- --config="$PW_CONFIG" --workers="$WORKERS" --output="$DATA/test-output" "$@"
  fi
  rc=$?
  set -e
  cd "$DATA"
  rm -rf "$WORK" "$DATA/tmp"
  exit "$rc"
fi
# 5. Before the suite, with THIS image's Playwright and Chromium (round 4 item 8): the framework's
# network/import hygiene AND the hermetic confinement tests - a real browser through the allowlist
# proxy (redirect hops, IP literals, WebRTC, service workers) and a child run with the real config and
# fixtures (proxy bypass switches refused). If the confinement did not take here, the suite stops.
# Their own report goes to the console only (the session's report.json is the suite's).
# The shared framework names the same gates in its contract (e2e.unitGates.isolated, in this order).
if [ -n "$TF_CONTRACT" ]; then
  tf_unit_gates isolated "$TFW/$TF_UNIT_CONFIG" \
    || die "refusing: the framework's hygiene or confinement does not hold with this image's Playwright/Chromium (see the failed unit tests)"
else
  env -u PLAYWRIGHT_JSON_OUTPUT_FILE -u PLAYWRIGHT_HTML_OUTPUT_DIR \
    playwright test --config=playwright.unit.config.ts tests-unit/networkHygiene.unit.spec.ts tests-unit/mailSafety.unit.spec.ts \
    --grep 'network hygiene|route.continue|imports a value from @playwright/test' --reporter=line \
    || die "refusing: the framework's network/import hygiene fails (see above)"
  # (round 5 F11: also the suites that lean on Playwright's private fields - _tags, _defaultLaunchOptions)
  env -u PLAYWRIGHT_JSON_OUTPUT_FILE -u PLAYWRIGHT_HTML_OUTPUT_DIR \
    playwright test --config=playwright.unit.config.ts tests-unit/confinementProxy.unit.spec.ts \
    tests-unit/confinement.browser.unit.spec.ts tests-unit/isolatedWiring.unit.spec.ts tests-unit/isolatedBypass.unit.spec.ts \
    tests-unit/runTarget.unit.spec.ts tests-unit/targetGrant.unit.spec.ts --reporter=line \
    || die "refusing: the framework's confinement does not hold with this image's Playwright/Chromium (see the failed unit tests)"
fi

# ENV=test runs only the tests allowed there: a project test declares where it may run (@env:test|stage|live,
# references/tags.md of the project-tests skill, 2026-12-03); one that declares environments but not @env:test
# (a STAGE/LIVE-only check: sitemap freshness, imports running) is left out. Framework tests declare none and run.
# Playwright keeps only the last --grep-invert, so a caller's own (Server OPS' tag rule) is OR-ed into this one.
# A session keeps the caller's reporters (setup-server reads them); with the shared framework its unified reporter is
# added to each --reporter= list (or, with none given, list + it), writing to $DATA/tf-report (not the HTML report's
# $DATA/report, which Playwright's HTML reporter empties).
TF_ADD_REPORTER=""
[ "$SESSION" = 0 ] || [ -z "$TF_CONTRACT" ] || TF_ADD_REPORTER="$TFW/$TF_REPORTER"
ENV_RULE='^(?!.*@env:test\b).*@env:'
n=$#; inv=''; seen_reporter=0
while [ "$n" -gt 0 ]; do
  a="$1"; shift; n=$((n - 1))
  case "$a" in
    --grep-invert=*) inv="${a#--grep-invert=}" ;;
    --grep-invert|-gv) [ "$n" -gt 0 ] || die "refusing: $a without a value"; inv="$1"; shift; n=$((n - 1)) ;;
    --reporter=*) [ -z "$TF_ADD_REPORTER" ] || { a="$a,$TF_ADD_REPORTER"; seen_reporter=1; }; set -- "$@" "$a" ;;
    *) set -- "$@" "$a" ;;
  esac
done
[ -z "$inv" ] || ENV_RULE="(?:$inv)|$ENV_RULE"
if [ -n "$TF_ADD_REPORTER" ]; then
  [ "$seen_reporter" = 1 ] || set -- "$@" "--reporter=list,$TF_ADD_REPORTER"
  export TF_REPORT_DIR="$DATA/tf-report" TF_REPORT_LIVE=0 TF_REPORT_KIND=e2e
fi

if [ "$SESSION" = 1 ]; then
  # 6s. The suite with setup's own selection and reporters ("$@": --grep=.. --grep-invert=.. files..
  # --reporter=list,html,json) and its report variables (PLAYWRIGHT_JSON_OUTPUT_FILE=/e2e/data/report.json,
  # PLAYWRIGHT_HTML_OUTPUT_DIR=/e2e/data/report). Attachments: plain files under $DATA/test-output.
  # The work copy and temporary files are removed afterwards: only the report stays in /e2e/data.
  set +e
  playwright test --config="$PW_CONFIG" --workers="$WORKERS" --output="$DATA/test-output" --grep-invert="$ENV_RULE" "$@"
  rc=$?
  set -e
  cd "$DATA"
  rm -rf "$WORK" "$DATA/tmp" "$DATA/session.env"
  exit "$rc"
fi

# 6. Reports: list + html + junit + machine-readable JSON, all in the data directory (0700/0600).
rm -rf "$RESULTS"
mkdir -p "$RESULTS"
export PLAYWRIGHT_JSON_OUTPUT_NAME="$RESULTS/results.json"
export PLAYWRIGHT_JUNIT_OUTPUT_NAME="$RESULTS/junit.xml"
export PLAYWRIGHT_HTML_OUTPUT_DIR="$RESULTS/html"
export PLAYWRIGHT_HTML_OPEN=never
if [ -n "$TF_CONTRACT" ]; then
  # The unified report: the host made $DATA/report (tf report init) before this run and adds the inbox after it.
  export TF_REPORT_DIR="$DATA/report" TF_REPORT_LIVE=0 TF_REPORT_KIND=e2e
fi

set +e
if [ "$READ_ONLY" = 1 ]; then
  # The read-only check: scripts/run-target.mjs selects the tests that DECLARE @deploy (AND-ed with
  # "$@"), runs exactly those, read-only, and hands the gate a grant it verifies - the only way an
  # isolated run that is not proven SAFE may start.
  node "$RUN_TARGET" @deploy --read-only -- --config="$PW_CONFIG" \
    --reporter="$REPORTERS" --output="$RESULTS/test-output" "$@"
else
  # A full run: the framework's gate stops it before the first test unless isolation is confirmed.
  playwright test --config="$PW_CONFIG" --reporter="$REPORTERS" \
    --output="$RESULTS/test-output" --grep-invert="$ENV_RULE" "$@"
fi
rc=$?
set -e
# Round 6 (B2): the results must be readable by the invoking user (--owner). setup >= 5.10 runs the
# container AS that user (nothing to do); an older setup runs it as root (chown). Anything else - or a
# failed chown - is a failed hand-over, and a failed hand-over is not a success.
if [ -n "$OWNER" ]; then
  if [ "$(id -u):$(id -g)" = "$OWNER" ]; then :
  elif [ "$(id -u)" = 0 ]; then
    chown -R "$OWNER" "$RESULTS" || { echo "run-e2e: could not hand $RESULTS to $OWNER - the results are unreadable for the user" >&2; exit 4; }
    if [ -n "$TF_CONTRACT" ] && [ -d "$DATA/report" ]; then
      chown -R "$OWNER" "$DATA/report" || { echo "run-e2e: could not hand $DATA/report to $OWNER - the report is unreadable for the user" >&2; exit 4; }
    fi
  else
    echo "run-e2e: the results belong to $(id -u):$(id -g), not to $OWNER, and cannot be handed over" >&2
    exit 4
  fi
fi
exit "$rc"
