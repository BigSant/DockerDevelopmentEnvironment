#!/bin/sh
# Runs the shared test framework (app/tests/test-framework, a git submodule, read-only at /e2e/framework) with this
# project's tests (app/tests/playwright, read-only at /e2e/tests) inside setup's Playwright service. The framework's
# runner contract (runner/contract.json, tf-runner/1) says how: the config (the project's tests/playwright/tf.config.ts,
# else the kit's), the working directory, the unit gates of each mode, run-target and the unified reporter; the work
# copy holds <work>/playwright and <work>/test-framework side by side, as on the host (@tf/* = ../test-framework/*), and
# <work>/project.json, the project's manifest (tests/project.json, staged by make e2e read-only at /e2e/manifest), where
# the framework's kit reads it (test-framework-v2). A developer's run also hands the kit the facts make autotest-prepare
# measured (tf facts) as TF_FACTS. A project without the framework is refused: setup runs e2e only through it. Entries:
#
#   DEVELOPER MACHINE - make autotest-e2e (on the host; checks the containers before and after the run):
#     make autotest-e2e | make autotest-e2e tests/sanity | make autotest-e2e --read-only
#     -> sh /e2e/config/run-e2e.sh --run-id <id> [--owner <uid>:<gid>] [--read-only] [playwright args]
#
#   SERVER OPS TEST SESSION (setup v5.10.0 test-session-v4) - `make e2e json=1 container=<run>` of the
#   TRUSTED commit with setup's default PLAYWRIGHT_COMMAND:
#     -> sh /e2e/config/run-e2e.sh --server-ops-session [--grep=.. --grep-invert=.. files.. --reporter=list,html,json]
#     Only when AUTOTEST_SESSION=on, which setup's autotest overlay (docker/playwright/autotest.yml) sets from setup's TEST_SESSION.
#     After make autotest-prepare in the session (session-autotest-v1) make e2e mounts its results read-only at
#     /e2e/prepared: the fresh accounts (autotest.env), the facts and the shared suites tf resolve chose (resolved.json)
#     are taken from there as a developer's run takes them from its data directory; without it, session-env.cjs as before.
#     AUTOTEST_SESSION_REPORT=1 (make e2e report=add|new): the unified reporter's inbox goes to /e2e/data/report, the
#     report the host adds it to.
#     No host step runs there: the isolation is setup-server's validated session model; this script
#     keeps the in-container checks as defence in depth (egress probe, the read-only gate account, the
#     database marker, the sentinels and the framework's gate) and leaves the report where Server OPS
#     reads it (/e2e/data/report.json, /e2e/data/report/, attachments under /e2e/data/test-output).
#
#   SERVER OPS STAGE / LIVE RUN (no session) - setup's `make e2e url=<target address> data=<dir> json=1`
#   with the same PLAYWRIGHT_COMMAND: setup runs the image on Docker's bridge network with
#   E2E_EXTERNAL=1 and BASE_URL=<target address>. EXTERNAL mode: no stack, no database, no session
#   check and no egress probe (the target is outside by definition). AUTOTEST_TARGET=stage (a stage.* host
#   or one E2E_STAGE_HOSTS names) or live (anything else) and the framework's run-target (e2e.runTarget): read-only,
#   only tests that DECLARE @stage (not @stage-write) - for live @live AND @deploy - AND-ed with setup's
#   own --grep (Server OPS' tag rule); the framework checks BASE_URL against that target.
#
# A bare `make e2e` is refused: on a developer machine it has no --run-id and no grant; its default
# PLAYWRIGHT_COMMAND (--server-ops-session) is refused outside a session (AUTOTEST_SESSION is off).
# E2E_CONFIG_DIR / E2E_TESTS_DIR / E2E_FRAMEWORK_DIR / E2E_MANIFEST_DIR / E2E_PREPARED_DIR exist only so
# tests/autotest/test-scripts.sh can run this with fakes.
set -eu
CONFIG="${E2E_CONFIG_DIR:-/e2e/config}"
TESTS="${E2E_TESTS_DIR:-/e2e/tests}"
FRAMEWORK="${E2E_FRAMEWORK_DIR:-/e2e/framework}"
MANIFEST="${E2E_MANIFEST_DIR:-/e2e/manifest}"
PREPARED="${E2E_PREPARED_DIR:-/e2e/prepared}"
. "$CONFIG/e2e-lib.sh"
die() { echo "run-e2e: $1" >&2; exit "${2:-3}"; }
# What this setup offers the framework (docker/project.mk SETUP_CAPABILITIES says the same).
TF_CAPABILITIES="test-framework-v3"
TF_CONTRACT="$FRAMEWORK/runner/contract.json"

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
  TARGET=live
  case "$host" in stage.*) TARGET=stage ;; esac
  # E2E_STAGE_HOSTS: the project's other stage hosts, space-separated shell patterns (e.g. *.hosting.example).
  set -f
  for pattern in ${E2E_STAGE_HOSTS:-}; do
    case "$host" in $pattern) TARGET=stage ;; esac
  done
  set +f
elif [ "$SESSION" = 1 ]; then
  [ "${AUTOTEST_SESSION:-}" = on ] || die "--server-ops-session only inside a Server OPS test session (AUTOTEST_SESSION=on comes from setup's autotest overlay (docker/playwright/autotest.yml) and setup's TEST_SESSION) - on a developer machine run make autotest-e2e" 2
  [ -z "$RUN_ID$OWNER" ] && [ "$READ_ONLY" = 0 ] || die "--server-ops-session takes no --run-id, --owner or --read-only" 2
fi

[ "$SESSION" = 1 ] || [ "$EXTERNAL" = 1 ] || [ -f "$ENV_FILE" ] || die "$ENV_FILE missing - run make autotest-prepare on the host after make test-prepare" 2
[ -f "$TF_CONTRACT" ] || die "this project has no tests/test-framework (git submodule update --init tests/test-framework); setup runs e2e only through the shared test framework" 2
read_tf_contract "$CONFIG/tf-contract.cjs" "$TF_CONTRACT" $TF_CAPABILITIES \
  || die "refusing: $TF_CONTRACT is not a contract this setup runs (see above)" 2
# The project's shop overlay: tests/playwright/shop.ts (the env repo holds one shop's tests).
[ -f "$TESTS/shop.ts" ] || die "no shop config: $TESTS/shop.ts" 2
# The manifest's staging directory (test-framework-v2): make e2e mounts it in every mode, empty when the project has no
# tests/project.json. Without the mount the kit would check fewer isolation sentinels than the declared seeds promise.
[ -d "$MANIFEST" ] || die "$MANIFEST is not mounted - setup stages the project's manifest there (make e2e)" 2

# Workers, in every mode: the run's AUTOTEST_WORKERS (Server OPS per session run, 1..8, 2026-11-30 contract; a
# developer's make autotest-e2e workers=N), else the project's AUTOTEST_WORKERS_DEFAULT (setup resolves it per
# environment: ENV=test 3, measured 2026-12-06; otherwise 1 - the first session container (1 GB) was OOM-killed with
# the framework's 4, 2026-11-27). setup sizes the container from the same number (PLAYWRIGHT_MEMORY / PLAYWRIGHT_CPUS),
# so the specs' own --workers / -j is refused: a run with more workers than its container is sized for kills Chrome.
# An external run (setup's fixed `docker run` environment) gets what reaches it, normally nothing => 1. Passed as
# --workers, not CI=1: CI also turns on retries: 2 (every failure runs three times, with a trace) and forbidOnly.
WORKERS="${AUTOTEST_WORKERS:-${AUTOTEST_WORKERS_DEFAULT:-1}}"
case "$WORKERS" in [1-8]) ;; *) die "AUTOTEST_WORKERS / AUTOTEST_WORKERS_DEFAULT must be 1..8, got '$WORKERS'" 2 ;; esac
for a in "$@"; do
  case "$a" in
    --workers|--workers=*|-j|-j[0-9]*) die "refusing $a: the workers are AUTOTEST_WORKERS (make autotest-e2e workers=N), which the container is sized for" 2 ;;
  esac
done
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

# 2. Writable copy of the read-only trees (into the data directory - the root is read-only and /tmp is 256 MB in a
# session): <work>/playwright (the project's tests) and <work>/test-framework side by side, so the project's @tf/*
# paths (../test-framework/*) resolve as on the host. Never a developer's .env files or cached login sessions
# (fixtures/.auth), at any depth of either tree. Every path that is deleted is checked to lie inside $DATA first.
for d in "$WORK" "$RESULTS"; do inside "$DATA" "$d" && [ "$d" != "$DATA" ] || die "refusing to delete '$d' (outside $DATA)"; done
PW="$WORK/playwright"
TFW="$WORK/test-framework"
rm -rf "$WORK"
mkdir -p "$PW" "$TFW" "$DATA/tmp"
tar -C "$TESTS" --exclude=./node_modules --exclude=./.autotest-run --exclude=.git --exclude=.env --exclude='.env.*' \
    --exclude=__pycache__ --exclude='*.pyc' --exclude='*.pyo' --exclude=fixtures/.auth -cf - . | tar -C "$PW" -xf -
tar -C "$FRAMEWORK" --exclude=./node_modules --exclude=./reports --exclude=./playwright-report --exclude=.git \
    --exclude=.env --exclude='.env.*' --exclude=__pycache__ --exclude='*.pyc' --exclude='*.pyo' --exclude=fixtures/.auth -cf - . | tar -C "$TFW" -xf -
leaked="$(find "$WORK" \( -name .env -o -name '.env.*' -o -path '*/fixtures/.auth' \) -print | head -n 1)"
[ -z "$leaked" ] || die "credentials leaked into the work copy (${leaked#"$WORK"/})"
# test-framework-v2: the framework's inputs next to the tests, where the kit reads them. <work>/project.json: the project's
# manifest as make e2e staged it (none: the project takes nothing shared; the kit reads <SHOP_CONFIG_DIR>/../project.json).
# <work>/facts.json: a developer's run only, the facts make autotest-prepare measured (tf facts) and left in $DATA, named
# in TF_FACTS below (a session and a stage/live run have none: the kit then stops at a selector or page with variants).
# <work>/resolved.json (test-framework-v3): a developer's run only, the shared suites `tf resolve` selected for the project
# on the host before this container (make e2e, project_e2e.resolve_shared_suites), named in TF_RESOLVED below; without
# it the kit runs no shared suite (a session and a stage/live run have none). Regular files only, never a link.
copy_input() {
  [ ! -L "$1" ] || die "$1 is a link - refusing" 2
  [ -e "$1" ] || return 0
  [ -f "$1" ] || die "$1 is not a regular file - refusing" 2
  cp "$1" "$2"
}
copy_input "$MANIFEST/project.json" "$WORK/project.json"
[ "$SESSION" = 1 ] || [ "$EXTERNAL" = 1 ] || copy_input "$DATA/facts.json" "$WORK/facts.json"
[ "$SESSION" = 1 ] || [ "$EXTERNAL" = 1 ] || copy_input "$DATA/resolved.json" "$WORK/resolved.json"
# A session prepared by make autotest-prepare (session-autotest-v1): its facts and resolution, read-only at $PREPARED.
SESSION_PREPARED=0
if [ "$SESSION" = 1 ] && [ -e "$PREPARED/autotest.env" ]; then
  [ ! -L "$PREPARED/autotest.env" ] && [ -f "$PREPARED/autotest.env" ] || die "$PREPARED/autotest.env is not a regular file - refusing" 2
  SESSION_PREPARED=1
  copy_input "$PREPARED/facts.json" "$WORK/facts.json"
  copy_input "$PREPARED/resolved.json" "$WORK/resolved.json"
fi
# Browser profiles and other temporary files go to the data directory, not the 256 MB /tmp.
export TMPDIR="$DATA/tmp"

# 3. The packages the framework requires (its contract's dependencies.required: dotenv, mysql2), from the project's
# tests/playwright/package-lock.json. Session / url= run: setup's `make e2e-install`, mounted read-only at
# $TESTS/node_modules. Developer machine: make autotest-prepare, into $DATA/node_modules. (@playwright/test: the image's.)
if [ "$SESSION" = 1 ] || [ "$EXTERNAL" = 1 ]; then
  MODULES="$TESTS/node_modules"
  INSTALL="Server OPS must run make e2e-install"
else
  MODULES="$DATA/node_modules"
  INSTALL="run make autotest-prepare on the host"
  WANT="$(sha256sum "$TESTS/package-lock.json" | cut -d' ' -f1)"
  [ "$(cat "$MODULES/.autotest-lock.sha256" 2>/dev/null || true)" = "$WANT" ] \
    || die "the packages of tests/playwright/package-lock.json are not installed - $INSTALL" 2
fi
for package in $TF_REQUIRED; do
  [ -d "$MODULES/$package" ] || die "$package (the framework's dependencies.required) is missing in $MODULES - $INSTALL" 2
done
export NODE_PATH="$MODULES"

# 4. Credentials and test-DB access. Developer machine: written by make autotest-prepare. Session:
# read inside the container through the read-only gate account (session-env.cjs). Both PARSED as
# KEY=VALUE lines, never sourced; only known keys are accepted.
if [ "$SESSION_PREPARED" = 1 ]; then
  # The fresh accounts and the attested addresses make autotest-prepare wrote on the host (read-only here).
  load_autotest_env "$PREPARED/autotest.env"
elif [ "$SESSION" = 1 ]; then
  node "$CONFIG/session-env.cjs" "$MODULES" > "$DATA/session.env" || die "refusing: the session's environment could not be read - session-env says why on the line above (the test database as 010/020 leave it, the shop's host, the mock)" 2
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
# specs skip with the reason.
if [ -n "${AUTOTEST_SHOP_SOURCE:-}" ]; then
  [ -d "$AUTOTEST_SHOP_SOURCE" ] || die "AUTOTEST_SHOP_SOURCE=$AUTOTEST_SHOP_SOURCE is not a directory - the shop's code is not mounted as setup says" 2
  export SOURCE_REPO="$AUTOTEST_SHOP_SOURCE"
else
  export SOURCE_REPO="$DATA/no-shop-source-in-this-container"
fi

if [ "$EXTERNAL" = 1 ]; then
  # A stage/live run: the framework checks BASE_URL against the target (externalTargetBaseUrl).
  export AUTOTEST_TARGET="$TARGET"
else
  export AUTOTEST_TARGET=test
fi
# The project's own shop config (boPath, isolatedSentinels, isolatedModules): the framework reads
# <SHOP_CONFIG_DIR>/shop.ts in every mode, external included.
export SHOP_CONFIG_DIR="$PW"
# The framework's run lock names its holder by boot, pid namespace, pid and start time and keeps a heartbeat, so a
# lock left by a container that is gone (a VM restart, a killed run) is stale for the next one; step 0 is what keeps
# two runs of this project apart.
export RUN_LOCK_DIR="$DATA/tmp/.run-locks"
# No NODE_TLS_REJECT_UNAUTHORIZED: the framework ignores the local certificate only in contexts that
# go through its allowlist proxy (fixtures/mailGuard.ts).
unset AUTOTEST_READ_ONLY PW_READ_ONLY_TARGET AUTOTEST_TARGET_GRANT PROJECT_TEST_DIR NODE_TLS_REJECT_UNAUTHORIZED \
  SELENIUM_REMOTE_URL SELENIUM_REMOTE_CAPABILITIES SELENIUM_REMOTE_HEADERS PLAYWRIGHT_PROXY_BYPASS_FOR_TESTING \
  PLAYWRIGHT_DISABLE_FORCED_CHROMIUM_PROXIED_LOOPBACK PW_TEST_CONNECT_WS_ENDPOINT PW_TEST_CONNECT_HEADERS \
  PW_TEST_CONNECT_EXPOSE_NETWORK PW_TEST_REUSE_CONTEXT PW_CHROMIUM_ATTACH_TO_OTHER AUTOTEST_UNIT_RUNNER \
  AUTOTEST_ISOLATION AUTOTEST_HOST_ATTESTATION AUTOTEST_RUN_ID PROJECT_TEST_DIR TF_FACTS TF_RESOLVED
# The facts the selector and page registries choose version variants from (step 2's copy; never the caller's value).
[ ! -f "$WORK/facts.json" ] || export TF_FACTS="$WORK/facts.json"
# The shared suites the kit runs, as tf resolve decided them (step 2's copy; never the caller's value).
[ ! -f "$WORK/resolved.json" ] || export TF_RESOLVED="$WORK/resolved.json"
# The project's own specs (tests/playwright/specs/**/*.spec.ts; they import the framework through @tf/*): ENV=test only,
# from the same read-only work copy. The framework runs them as its `project` Playwright project (PROJECT_TEST_DIR,
# explicit here); setup's grep/files selection applies to them as to every spec.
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

# What the suite runs with, from the contract: the project's own config (tests/playwright/<e2e.projectConfig>,
# tf.config.ts) when it has one, else the kit's (e2e.config); run-target; the unified reporter (e2e.reporter).
if [ -n "$TF_PROJECT_CONFIG" ] && [ -f "$PW/$TF_PROJECT_CONFIG" ]; then
  PW_CONFIG="$PW/$TF_PROJECT_CONFIG"
else
  PW_CONFIG="$TFW/$TF_CONFIG"
fi
RUN_TARGET="$TFW/$TF_RUN_TARGET"
REPORTER="$TFW/$TF_REPORTER"
UNIT_CONFIG="$TFW/$TF_UNIT_CONFIG"
# A spec that breaks the kit's hygiene rules (a gate's failure naming spec files of the shared suites or the project's
# specs, and nothing else) is left out of the run, not the run itself: tf_unit_gates removes it from the work copy and
# runs the gate again, report_excluded adds it to the unified report as excluded, with the reason. A kit file, the shop
# config, a spec helper or any other failure still stops the run.
GATE_JS="$CONFIG/gate-offenders.cjs"
SPEC_DIRS="$TFW/core $TFW/theme $TFW/modules $TFW/archetypes $PW/specs"
TF_EXCLUDED=""
excluded_summary() {
  [ -n "$TF_EXCLUDED" ] || return 0
  echo "run-e2e: $(printf '%s' "$TF_EXCLUDED" | grep -c .) spec file(s) break the kit's hygiene rules and are left out of this run (fix them; the rest runs):" >&2
  printf '%s' "$TF_EXCLUDED" | awk -F '\t' 'NF { print "  " $1 " - " $2 }' >&2
}
report_excluded() {
  [ -n "$TF_EXCLUDED" ] || return 0
  printf '%s' "$TF_EXCLUDED" | node "$GATE_JS" records "$1/inbox/$TF_REPORT_KIND" "$WORK" \
    || echo "run-e2e: the left-out specs could not be added to the run report (the lines above name them)" >&2
}
# The gates' verdict is kept per input (gate-cache.cjs: the mode, node and Playwright, the work copy, the packages and
# the environment): a later run of this data directory with the same key skips gates that passed (a session's runs;
# Server OPS keeps $DATA/.gate-cache across them). Only a clean pass is kept - never a failure, never a pass that left
# specs out (they must be left out again). AUTOTEST_GATE_CACHE=off (make e2e env=...) or TF_SKIP_GATE_CACHE=1 runs them.
GATE_CACHE="$DATA/.gate-cache"
cached_unit_gates() {
  _gc_key=""
  _gc_manifest="$DATA/tmp/.gate-cache-manifest.json"
  rm -f "$_gc_manifest"
  if [ "${TF_SKIP_GATE_CACHE:-}" != 1 ] && [ "${AUTOTEST_GATE_CACHE:-on}" != off ]; then
    _gc_key="$(TF_GATE_LINES="$TF_GATES" node "$CONFIG/gate-cache.cjs" key --manifest "$_gc_manifest" "$1" "$TFW" "$PW" "$WORK/project.json" \
      "$WORK/facts.json" "$WORK/resolved.json" "$MODULES/.package-lock.json")" || _gc_key=""
  fi
  _gc_short="${_gc_key%"${_gc_key#????????}"}"
  if [ -n "$_gc_key" ] && [ -f "$GATE_CACHE/$_gc_key" ]; then
    echo "run-e2e: [gate-cache] hit $_gc_short - the $1 unit gates passed with these inputs before, not run again"
    rm -f "$_gc_manifest"
    return 0
  fi
  if [ -n "$_gc_key" ] && [ -d "$GATE_CACHE" ]; then
    _gc_prev="$(ls -1t "$GATE_CACHE" 2>/dev/null | head -n 1 || true)"
    if [ -n "$_gc_prev" ] && [ -s "$GATE_CACHE/$_gc_prev" ]; then
      _gc_prev_short="${_gc_prev%"${_gc_prev#????????}"}"
      _gc_diff="$(node "$CONFIG/gate-cache.cjs" diff "$GATE_CACHE/$_gc_prev" "$_gc_manifest" 2>/dev/null || true)"
      [ -z "$_gc_diff" ] || echo "run-e2e: [gate-cache] miss $_gc_short (prev $_gc_prev_short: changed $_gc_diff)"
    fi
  fi
  # shellcheck disable=SC2086
  tf_unit_gates "$1" "$UNIT_CONFIG" "$GATE_JS" "$WORK" $SPEC_DIRS || { rm -f "$_gc_manifest"; return 1; }
  if [ -n "$_gc_key" ] && [ -z "$TF_EXCLUDED" ]; then
    mkdir -p "$GATE_CACHE" && cp "$_gc_manifest" "$GATE_CACHE/$_gc_key" && echo "run-e2e: [gate-cache] stored $_gc_short"
    find "$GATE_CACHE" -type f -mtime +7 -delete 2>/dev/null || true
  fi
  rm -f "$_gc_manifest"
}
cd "$TFW/$TF_CWD"
if [ "$EXTERNAL" = 1 ]; then
  # 5e. External run: the hygiene the mail guard leans on, and the target/grant/base-URL rules this run
  # depends on (no confinement proxy exists in a stage/live run, so its browser tests are not run): the contract's
  # e2e.unitGates.external.
  cached_unit_gates external \
    || die "refusing: the framework's hygiene / target rules fail with this image's Playwright (see above)"
  excluded_summary
  # 6e. Exactly the tests that DECLARE the target's tag, read-only, granted by run-target (the gate stops
  # any other AUTOTEST_TARGET=stage|live run), AND-ed with setup's selection and its reporters ("$@").
  # The mail-safety gate measures through alpha.local MCP: unreachable / no key here => not proven =>
  # read-only (as the run already is). Results: /e2e/data/report.json, attachments /e2e/data/test-output.
  set +e
  if [ "$TARGET" = stage ]; then
    node "$RUN_TARGET" @stage --exclude @stage-write --read-only -- --forbid-only --config="$PW_CONFIG" --workers="$WORKERS" --output="$DATA/test-output" "$@"
  else
    node "$RUN_TARGET" @live --also @deploy --exclude @stage-write --read-only -- --forbid-only --config="$PW_CONFIG" --workers="$WORKERS" --output="$DATA/test-output" "$@"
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
# Their own report goes to the console only (the session's report.json is the suite's). The gates are the contract's
# e2e.unitGates.isolated, in its order.
echo 'run-e2e: phase=checks'
cached_unit_gates isolated \
  || die "refusing: the framework's hygiene or confinement does not hold with this image's Playwright/Chromium (see the failed unit tests)"
excluded_summary

# ENV=test runs only the tests allowed there: a project test declares where it may run (@env:test|stage|live,
# references/tags.md of the project-tests skill, 2026-12-03); one that declares environments but not @env:test
# (a STAGE/LIVE-only check: sitemap freshness, imports running) is left out. Framework tests declare none and run.
# Playwright keeps only the last --grep-invert, so a caller's own (Server OPS' tag rule) is OR-ed into this one.
# A session keeps the caller's reporters (setup-server reads them) and adds the unified reporter to each --reporter=
# list (or, with none given, list + it), writing to $DATA/tf-report (not the HTML report's $DATA/report, which
# Playwright's HTML reporter empties).
TF_ADD_REPORTER=""
[ "$SESSION" = 0 ] || TF_ADD_REPORTER="$REPORTER"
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
  # make e2e report=add|new: the unified run report the host keeps (data/playwright/report) takes the inbox.
  if [ "${AUTOTEST_SESSION_REPORT:-}" = 1 ]; then
    export TF_REPORT_DIR="$DATA/report" TF_REPORT_LIVE=0 TF_REPORT_KIND=e2e
  else
    export TF_REPORT_DIR="$DATA/tf-report" TF_REPORT_LIVE=0 TF_REPORT_KIND=e2e
  fi
  report_excluded "$TF_REPORT_DIR"
fi

echo 'run-e2e: phase=e2e'
if [ "$SESSION" = 1 ]; then
  # 6s. The suite with setup's own selection and reporters ("$@": --grep=.. --grep-invert=.. files..
  # --reporter=list,html,json) and its report variables (PLAYWRIGHT_JSON_OUTPUT_FILE=/e2e/data/report.json,
  # PLAYWRIGHT_HTML_OUTPUT_DIR=/e2e/data/report). Attachments: plain files under $DATA/test-output.
  # The work copy and temporary files are removed afterwards: only the report stays in /e2e/data.
  set +e
  playwright test --forbid-only --config="$PW_CONFIG" --workers="$WORKERS" --output="$DATA/test-output" --grep-invert="$ENV_RULE" "$@"
  rc=$?
  set -e
  cd "$DATA"
  rm -rf "$WORK" "$DATA/tmp" "$DATA/session.env"
  exit "$rc"
fi

# 6. Reports: the list on the console and the unified run report - the framework's reporter writes each test into
# $DATA/report's inbox (TF_REPORT_LIVE=0: no python3 in this image); make autotest-e2e's host side made the report
# (tf report init; with report=add the existing report's next pass) before this run and adds the inbox after it.
# Attachments under $RESULTS (0700/0600).
rm -rf "$RESULTS"
mkdir -p "$RESULTS"
export TF_REPORT_DIR="$DATA/report" TF_REPORT_LIVE=0 TF_REPORT_KIND=e2e
report_excluded "$TF_REPORT_DIR"

set +e
if [ "$READ_ONLY" = 1 ]; then
  # The read-only check: run-target selects the tests that DECLARE @deploy (AND-ed with
  # "$@"), runs exactly those, read-only, and hands the gate a grant it verifies - the only way an
  # isolated run that is not proven SAFE may start.
  node "$RUN_TARGET" @deploy --read-only -- --forbid-only --config="$PW_CONFIG" --workers="$WORKERS" \
    --reporter="list,$REPORTER" --output="$RESULTS/test-output" "$@"
else
  # A full run: the framework's gate stops it before the first test unless isolation is confirmed.
  playwright test --forbid-only --config="$PW_CONFIG" --workers="$WORKERS" --reporter="list,$REPORTER" \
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
    if [ -d "$DATA/report" ]; then
      chown -R "$OWNER" "$DATA/report" || { echo "run-e2e: could not hand $DATA/report to $OWNER - the report is unreadable for the user" >&2; exit 4; }
    fi
  else
    echo "run-e2e: the results belong to $(id -u):$(id -g), not to $OWNER, and cannot be handed over" >&2
    exit 4
  fi
fi
exit "$rc"
