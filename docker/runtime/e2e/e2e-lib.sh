# Functions of run-e2e.sh (POSIX sh), apart so tests/autotest/test-scripts.sh can prove them offline.

# load_autotest_env FILE (POSIX sh): export the KEY=VALUE lines make autotest-prepare wrote. PARSED,
# never sourced - a value with $, `, ;, #, a space or a quote is data, not shell. Only known keys.
load_autotest_env() {
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*) continue ;; esac
    key="${line%%=*}"
    val="${line#*=}"
    case "$key" in
      BO_PATH|BO_USER|BO_PASSWORD|FO_USER|FO_PASSWORD|AUTOTEST_SHOPPER_POOL|AUTOTEST_BO_POOL|AUTOTEST_DB_HOST|AUTOTEST_DB_PORT|AUTOTEST_DB_NAME|AUTOTEST_DB_USER|AUTOTEST_DB_PASSWORD|AUTOTEST_DB_PREFIX|AUTOTEST_MAIL_CATCHER|AUTOTEST_WEB_ADDRESSES|AUTOTEST_TIE_MARKER|AUTOTEST_MOCK_ADDRESSES|AUTOTEST_MAIL_API|AUTOTEST_MAIL_API_ADDRESSES|AUTOTEST_MAIL_CHECK_URL|AUTOTEST_MAIL_CHECK_KEY)
        export "$key=$val" ;;
      *) echo "run-e2e: unexpected key '$key' in $1" >&2; return 2 ;;
    esac
  done < "$1"
}

# valid_shop NAME: a plain shop key (it names a directory that is deleted and re-created).
valid_shop() {
  case "$1" in ''|*[!a-z0-9_]*) return 1 ;; esac
}

# inside DIR PATH: PATH is DIR itself or below it, after resolving both (no .., no symlink escape).
# (POSIX sh has no `local`: the names are prefixed so a caller's variables survive.)
inside() {
  _inside_d="$(realpath -m -- "$1")" && _inside_p="$(realpath -m -- "$2")" || return 1
  case "$_inside_p" in "$_inside_d"|"$_inside_d"/*) return 0 ;; *) return 1 ;; esac
}

# egress_probe PROBE_JS: this container must have NO way out (setup's autotest overlay makes its network
# internal). Two public anycast addresses (TCP 443 / 53) and one public name, 4 s each, through
# e2e-probe.cjs (its own code is tested against local listeners in tests/autotest/test-scripts.sh).
# Prints CLOSED or OPEN:<what>; exit 0 only when everything is CLOSED. The targets are fixed here.
egress_probe() {
  node "$1" egress 1.1.1.1:443 8.8.8.8:53 --name example.com
}

# consume_run_grant GRANT_DIR RUN_ID NOW CONSUMED_DIR (round 5 P2): the one-time grant make autotest-e2e
# wrote for THIS run, in a directory this container sees READ-ONLY. It must name RUN_ID, be <= 120 s
# old (make e2e writes its time again right before the container starts, after tf resolve; a clock that
# drifted after sleep refuses - README troubleshooting) and not consumed before:
# the consumed marker CONSUMED_DIR/RUN_ID is created with noclobber, so a second consumer fails.
# Prints the attestation sha256 recorded in it. Anything else => reason on stderr, return 1.
consume_run_grant() {
  case "$2" in *[!0-9a-f]*|'') echo "no or malformed --run-id - start the run with make autotest-e2e" >&2; return 1 ;; esac
  [ "${#2}" -ge 16 ] || { echo "malformed --run-id" >&2; return 1; }
  [ -f "$1/$2" ] || { echo "no run grant for run $2 - start the run with make autotest-e2e (it re-checks the containers)" >&2; return 1; }
  _g="$(cat "$1/$2")"
  [ "$(printf '%s\n' "$_g" | sed -n 's/^run \([0-9a-f]*\)$/\1/p')" = "$2" ] || { echo "the run grant names another run" >&2; return 1; }
  _created="$(printf '%s\n' "$_g" | sed -n 's/^created \([0-9][0-9]*\)$/\1/p')"
  _sha="$(printf '%s\n' "$_g" | sed -n 's/^attestation \([0-9a-f]\{64\}\)$/\1/p')"
  [ -n "$_created" ] && [ -n "$_sha" ] || { echo "malformed run grant" >&2; return 1; }
  _age=$(( $3 - _created ))
  [ "$_age" -ge 0 ] && [ "$_age" -le 120 ] || { echo "stale run grant (${_age} s; the limit is 120 s) - start the run with make autotest-e2e" >&2; return 1; }
  mkdir -p "$4" || return 1
  ( set -C; : > "$4/$2" ) 2>/dev/null || { echo "run grant $2 was already consumed" >&2; return 1; }
  printf '%s\n' "$_sha"
}

# check_stack_dns PROBE_JS: stdin = the attestation ("network <name> <id>" lines, then
# "<service> <id> <hash> <address>"). From INSIDE the network, each service name must resolve to
# exactly its attested address. "-" (a stopped container) is skipped; no container line => fail.
check_stack_dns() {
  _n=0
  while read -r _svc _id _hash _ip; do
    [ -n "$_svc" ] || continue
    [ "$_svc" = network ] && continue
    _n=$((_n + 1))
    [ "${_ip:--}" = - ] && continue
    _r="$(node "$1" dns "$_svc" "$_ip")" || { echo "$_svc resolves to ${_r#MISMATCH:}, attested $_ip" >&2; return 1; }
  done
  [ "$_n" -gt 0 ] || { echo "the attestation lists no container" >&2; return 1; }
}

# read_tf_contract CONTRACT_JS CONTRACT CAPABILITY... (the shared test framework, app/tests/test-framework): the
# contract's values as tf-contract.cjs checked and printed them, PARSED (never sourced), known keys only, into TF_CWD,
# TF_CONFIG, TF_PROJECT_CONFIG, TF_RUN_TARGET, TF_UNIT_CONFIG, TF_REPORTER, TF_REQUIRED and TF_GATES (one
# "<external|isolated><TAB><spec names><TAB><grep>" line per unit gate). A refused contract => return 2.
read_tf_contract() {
  _tf_js="$1"; shift
  _tf_out="$(node "$_tf_js" "$@")" || return 2
  TF_GATES=""
  while IFS= read -r _tf_line; do
    [ -n "$_tf_line" ] || continue
    _tf_key="${_tf_line%%=*}"
    _tf_val="${_tf_line#*=}"
    case "$_tf_key" in
      TF_CWD|TF_CONFIG|TF_PROJECT_CONFIG|TF_RUN_TARGET|TF_UNIT_CONFIG|TF_REPORTER|TF_REQUIRED) eval "$_tf_key=\$_tf_val" ;;
      TF_GATE) TF_GATES="$TF_GATES$_tf_val
" ;;
      *) echo "run-e2e: unexpected key '$_tf_key' from $_tf_js" >&2; return 2 ;;
    esac
  done <<EOF
$_tf_out
EOF
  [ -n "$TF_GATES" ] || { echo "run-e2e: the contract names no unit gates" >&2; return 2; }
}

# tf_unit_gates MODE UNIT_CONFIG GATE_JS WORK [SPEC_DIR...] (MODE external|isolated): the contract's unit gates of MODE,
# in its order, each as
#   playwright test --config=UNIT_CONFIG --reporter=line,<GATE_JS's directory>/gate-report.cjs --timeout=120000
#     <name>.unit.spec.ts...
#     [--grep <pattern>]   (with --timeout=120000: a gate test that launches Chromium on a loaded machine is not
#     cut at Playwright's 30 s; a test that sets its own timeout keeps it)
# without the suite's report variables (a gate reports to the console; gate-report.cjs writes its report to
# $TMPDIR through TF_GATE_JSON, read by GATE_JS only). Never through PLAYWRIGHT_JSON_OUTPUT_FILE: the gate's unit tests
# start nested Playwright runs with this environment, and their own JSON reports would land in the gate's file.
# A failing gate whose failures all name spec files below the SPEC_DIRs of the work copy (gate-offenders.cjs: a spec
# that breaks the kit's hygiene rules) has those files removed from WORK and runs once more; it must pass then.
# The removed specs are added to TF_EXCLUDED ("<path relative to WORK><TAB><reason>" lines). Any other failing gate
# (or no SPEC_DIR given) => return 1.
tf_unit_gates() {
  _tf_tab="$(printf '\t')"
  _tf_want="$1"; _tf_ucfg="$2"; _tf_js="$3"; _tf_work="$4"; shift 4
  _tf_json="${TMPDIR:-/tmp}/.tf-gate.json"; _tf_rep="${_tf_js%/*}/gate-report.cjs"
  while IFS="$_tf_tab" read -r _tf_mode _tf_specs _tf_grep; do
    [ "$_tf_mode" = "$_tf_want" ] || continue
    _tf_files=""
    # The names are checked by tf-contract.cjs (letters, digits, _ . -): splitting them on spaces is safe.
    for _tf_s in $_tf_specs; do _tf_files="$_tf_files $_tf_s.unit.spec.ts"; done
    tf_unit_gate && continue
    [ $# -gt 0 ] || return 1
    _tf_off="$(node "$_tf_js" offenders "$_tf_json" "$_tf_ucfg" "$_tf_work" "$@")" || return 1
    while IFS="$_tf_tab" read -r _tf_f _tf_why; do
      [ -n "$_tf_f" ] || continue
      inside "$_tf_work" "$_tf_work/$_tf_f" || { echo "run-e2e: $_tf_f is outside the work copy" >&2; return 1; }
      rm -f -- "$_tf_work/$_tf_f" || return 1
      echo "run-e2e: left out of this run: $_tf_f - $_tf_why" >&2
    done <<EOF2
$_tf_off
EOF2
    TF_EXCLUDED="$TF_EXCLUDED$_tf_off
"
    echo "run-e2e: the gate again, without the specs it named:" >&2
    tf_unit_gate || return 1
  done <<EOF
$TF_GATES
EOF
  rm -f "$_tf_json"
}

# tf_unit_gate: one run of the gate tf_unit_gates is at (its _tf_ files, grep, unit config, reporter and report file).
tf_unit_gate() {
  rm -f "$_tf_json"
  if [ -n "$_tf_grep" ]; then
    # shellcheck disable=SC2086
    env -u PLAYWRIGHT_JSON_OUTPUT_FILE -u PLAYWRIGHT_HTML_OUTPUT_DIR TF_GATE_JSON="$_tf_json" \
      playwright test --config="$_tf_ucfg" --reporter="line,$_tf_rep" --timeout=120000 $_tf_files --grep="$_tf_grep" </dev/null
  else
    # shellcheck disable=SC2086
    env -u PLAYWRIGHT_JSON_OUTPUT_FILE -u PLAYWRIGHT_HTML_OUTPUT_DIR TF_GATE_JSON="$_tf_json" \
      playwright test --config="$_tf_ucfg" --reporter="line,$_tf_rep" --timeout=120000 $_tf_files </dev/null
  fi
}
