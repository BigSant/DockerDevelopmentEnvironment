# Functions of make autotest-prepare, kept apart so setup's tests/autotest/test-scripts.sh can prove them
# without Docker. Sourced by bash; no side effects on load.

# Last KEY=value of an env file, one surrounding pair of quotes removed. Missing file/key => empty.
get() { [ -f "$2" ] || return 0; { grep -E "^$1=" "$2" || true; } | tail -1 | cut -d= -f2- | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"; }

# The dev data set's documented login password (setup docker/database_dataset.py DEV_PASSWORD, not a secret): what
# after-import/test 010-e2e-session-accounts.sql gives a session's two accounts and session-env.cjs signs in with; a
# session's make autotest-prepare keeps it (tests/test_autotest.py holds the three equal).
SESSION_PASSWORD=dev12345

# A dev-set account: ONE anchored address at example.test (x@example.test.other.lt is not one).
is_dev_email() { [[ "$1" =~ ^[A-Za-z0-9._%+-]+@example\.test$ ]]; }

# Non-empty INTEGRATIONS_ENABLED in any of the given env files => print where, return 1.
integrations_enabled_in() {
  local f v
  for f in "$@"; do
    v="$(get INTEGRATIONS_ENABLED "$f")"
    if [ -n "${v// /}" ]; then echo "INTEGRATIONS_ENABLED=\"$v\" in $f"; return 1; fi
  done
}

# a.b.c.d/n (private ranges only) -> the PS_GEOLOCATION_WHITELIST prefixes that cover it, ';'-joined:
# one per /24 for /16../23, the /24 itself for /24../32, one per /16 for /9../15, a. for /8.
whitelist_prefixes() {
  [[ "$1" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)\.([0-9]+)/([0-9]+)$ ]] || return 1
  local a="${BASH_REMATCH[1]}" b="${BASH_REMATCH[2]}" c="${BASH_REMATCH[3]}" n="${BASH_REMATCH[5]}" out=() i lo span
  (( n >= 8 && n <= 32 && a <= 255 && b <= 255 && c <= 255 )) || return 1
  (( a == 10 || (a == 172 && b >= 16 && b <= 31) || (a == 192 && b == 168) )) || return 1
  if (( n >= 24 )); then out=("$a.$b.$c.")
  elif (( n > 16 )); then span=$(( 1 << (24 - n) )); lo=$(( c / span * span )); for (( i = lo; i < lo + span; i++ )); do out+=("$a.$b.$i."); done
  elif (( n > 8 )); then span=$(( 1 << (16 - n) )); lo=$(( b / span * span )); for (( i = lo; i < lo + span; i++ )); do out+=("$a.$i."); done
  else out=("$a."); fi
  local IFS=';'; echo "${out[*]}"
}

# write_env_atomic FILE KEY VALUE [KEY VALUE ...]: KEY=VALUE lines into a fresh 0600 temp file in the
# same directory, then rename over FILE (an existing file's looser mode does not survive). Refuses a
# value with a line break and a key that is not [A-Z_][A-Z0-9_]*.
write_env_atomic() {
  local file="$1" tmp k v; shift
  (( $# % 2 == 0 )) || return 2
  tmp="$(mktemp "$(dirname "$file")/.autotest.env.XXXXXX")" || return 1
  chmod 600 "$tmp"
  while (( $# )); do
    k="$1" v="$2"; shift 2
    if ! [[ "$k" =~ ^[A-Z_][A-Z0-9_]*$ ]] || [[ "$v" == *$'\n'* || "$v" == *$'\r'* ]]; then rm -f "$tmp"; return 1; fi
    printf '%s=%s\n' "$k" "$v" >> "$tmp"
  done
  mv -f "$tmp" "$file"
}

# Random letters/digits of length $1 from the kernel. No pipe into `head` (under `set -o pipefail` a
# SIGPIPE upstream ends the script with 141): read a fixed block, filter it, cut in the shell.
# $2 = character class for tr (default alphanumeric). Fails if the block yields fewer characters.
rand_chars() {
  local n="$1" class="${2:-A-Za-z0-9}" s
  s="$(LC_ALL=C tr -dc "$class" < <(head -c 4096 /dev/urandom))" || return 1
  (( ${#s} >= n )) || return 1
  printf '%s' "${s:0:n}"
}

# The Docker endpoint this script will talk to, chosen ONCE and then passed explicitly (-H) to every
# docker command with DOCKER_HOST / DOCKER_CONTEXT removed from its environment:
#   DOCKER_HOST and DOCKER_CONTEXT both set => refused (which one the CLI uses is not ours to guess);
#   DOCKER_HOST set => it; DOCKER_CONTEXT set => that context's endpoint; neither => the current context.
# Only a local unix socket that exists is accepted. Prints the endpoint, or the reason on stderr.
docker_endpoint() {
  local ep ctx
  if [ -n "${DOCKER_HOST:-}" ] && [ -n "${DOCKER_CONTEXT:-}" ]; then
    echo "both DOCKER_HOST and DOCKER_CONTEXT are set - unset one" >&2; return 1
  fi
  if [ -n "${DOCKER_HOST:-}" ]; then ep="$DOCKER_HOST"
  else
    ctx="${DOCKER_CONTEXT:-}"
    [ -n "$ctx" ] || ctx="$(env -u DOCKER_HOST -u DOCKER_CONTEXT docker context show 2>/dev/null)" || true
    [ -n "$ctx" ] || { echo "no current Docker context" >&2; return 1; }
    ep="$(env -u DOCKER_HOST -u DOCKER_CONTEXT docker context inspect --format '{{.Endpoints.docker.Host}}' "$ctx" 2>/dev/null)" || true
  fi
  [[ "$ep" == unix://* ]] || { echo "Docker endpoint '$ep' is not a local unix socket (remote context?)" >&2; return 1; }
  [ -S "${ep#unix://}" ] || { echo "Docker endpoint '$ep' is not a socket on this machine" >&2; return 1; }
  printf '%s' "$ep"
}

# compose_hashes (round 5 P1): "<service> <config hash>" per service of the ENV=test compose model, as
# `docker compose config --hash` computes it from setup's rendered model (make config ENV=test ->
# .generated/compose.test.yaml; AUTOTEST_RENDERED=1: the caller rendered it just now). Needs `dk`, COMPOSE. Failure =>
# reason on stderr, return 1.
compose_hashes() {
  local f=.generated/compose.test.yaml out
  if [ "${AUTOTEST_RENDERED:-}" != 1 ]; then
    make -s config ENV=test >/dev/null 2>&1 || { echo "could not render the ENV=test compose model (make config ENV=test)" >&2; return 1; }
  fi
  [ -f "$f" ] || { echo "make config ENV=test wrote no $f" >&2; return 1; }
  out="$(COMPOSE_PROFILES='*' dk compose -p "$COMPOSE" -f "$f" config --hash '*' 2>/dev/null)" || { echo "docker compose config --hash failed" >&2; return 1; }
  # No regex interval ({64}): mawk 1.3.4 20200120 (Debian 12, Ubuntu 22.04 awk) does not support it and matched nothing.
  out="$(awk 'NF == 2 && length($2) == 64 && $2 !~ /[^0-9a-f]/ { print $1, $2 }' <<<"$out" | sort)"
  [ -n "$out" ] || { echo "docker compose config --hash returned no service hash" >&2; return 1; }
  printf '%s\n' "$out"
}

# session_egress ID NET_ID: whether container ID is a Server OPS test session's egress proxy (setup-server's
# start_egress: label setup.egress, its own network of its own name, joined with the alias egress to every INTERNAL
# network of the session's compose project). The session's browser reaches the allowlisted hosts only through it; it
# is the session's, not the project's, so it is allowed on the project's networks but left out of the attestation (it
# starts after make autotest-prepare and is no container of the stack). Its networks: its own and NET, and any other
# only when it is internal and a network of compose project $COMPOSE - in a session that is the edge network, which
# the session's overlay makes internal like every network of the model (project_isolation.session_overlay); a
# developer's edge network (not internal) and a network of another project are refused. Needs `dk`, COMPOSE.
session_egress() {
  local id="$1" net_id="$2" tag name own got n on_net=0
  tag="$(dk inspect --format '{{index .Config.Labels "setup.egress"}}' "$id" 2>/dev/null)" || return 1
  [[ "$tag" =~ ^ts-[0-9a-f]{6,32}$ ]] || return 1
  name="$(dk inspect --format '{{.Name}}' "$id" 2>/dev/null)" || return 1
  name="${name#/}"
  [[ "$name" =~ ^[a-z0-9][a-z0-9_.-]*$ ]] || return 1
  own="$(dk network inspect --format '{{.Id}}' "$name" 2>/dev/null)" || return 1
  [[ "$own" =~ ^[0-9a-f]{12,64}$ ]] || return 1
  got="$(dk inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{$v.NetworkID}} {{end}}' "$id" 2>/dev/null)" || return 1
  [[ " $got " == *" $own "* ]] || return 1
  for n in $got; do
    [[ "$n" =~ ^[0-9a-f]{12,64}$ ]] || return 1
    [ "$n" = "$own" ] && continue
    [ "$n" = "$net_id" ] && { on_net=1; continue; }
    [ "$(dk network inspect --format '{{.Internal}}|{{index .Labels "com.docker.compose.project"}}' "$n" 2>/dev/null)" = "true|$COMPOSE" ] || return 1
  done
  [ "$on_net" = 1 ]
}

# stack_check HASHES (rounds 4-5, P1): the EXACT network layout of compose project $COMPOSE, running
# containers or not. Needs `dk`, COMPOSE, NET (<project>-test-network), EDGE (<project>-test-edge).
#   - NET is internal; every container of the project is on exactly {NET}, nginx-proxy on exactly
#     {NET, EDGE} (by network ID - a second network of the same or another name is refused);
#   - NET has no member that is not a container of this project; EDGE has exactly nginx-proxy (both: but a
#     Server OPS session's egress proxy, session_egress, which the attestation leaves out);
#   - every non-one-off container's com.docker.compose.config-hash equals HASHES for its service
#     (a container created from another configuration is refused);
#   - database, php-fpm, webserver and nginx-proxy exist, and mock when the model has it (the outside-service
#     simulator, always in ENV=test unless MOCKS=off). Any docker error => refused.
# Prints the attestation: "network <name> <id>" lines, then "<service> <id> <hash> <address>" lines.
stack_check() {
  local hashes="$1" net_id edge_id list members_net members_edge id svc hash oneoff state got want exp ip out="" ids=" " seen=" " proxy=""
  net_id="$(dk network inspect --format '{{.Id}}' "$NET")" || { echo "docker network inspect failed for $NET" >&2; return 1; }
  edge_id="$(dk network inspect --format '{{.Id}}' "$EDGE")" || { echo "docker network inspect failed for $EDGE" >&2; return 1; }
  [[ "$net_id" =~ ^[0-9a-f]{12,64}$ && "$edge_id" =~ ^[0-9a-f]{12,64}$ ]] || { echo "unexpected network ids" >&2; return 1; }
  [ "$(dk network inspect --format '{{.Internal}}' "$NET")" = true ] || { echo "$NET is not internal" >&2; return 1; }
  list="$(dk ps -a --no-trunc --filter "label=com.docker.compose.project=$COMPOSE" --format '{{.ID}}|{{.Label "com.docker.compose.service"}}|{{.Label "com.docker.compose.config-hash"}}|{{.Label "com.docker.compose.oneoff"}}|{{.State}}')" \
    || { echo "docker ps failed for compose project $COMPOSE" >&2; return 1; }
  [ -n "$list" ] || { echo "no containers of compose project $COMPOSE" >&2; return 1; }
  # '|'-separated (round 6 B3): an EMPTY label (a one-off container has no config hash) keeps its
  # column - with spaces bash's read would merge the gap and shift every later field.
  while IFS='|' read -r id svc hash oneoff state; do
    [ -n "$id" ] || continue
    [[ "$id" =~ ^[0-9a-f]{12,64}$ && "$svc" =~ ^[a-z0-9][a-z0-9_.-]*$ ]] || { echo "unexpected container line '$id $svc'" >&2; return 1; }
    ids+="$id "; seen+="$svc "
    got="$(dk inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{if $v.NetworkID}}{{$v.NetworkID}}{{else}}name:{{$k}}{{end}} {{end}}' "$id")" \
      || { echo "docker inspect failed for $svc ($id)" >&2; return 1; }
    got="$(tr ' ' '\n' <<<"$got" | sed -e "s/^name:$NET\$/$net_id/" -e "s/^name:$EDGE\$/$edge_id/" | awk 'NF' | sort -u | tr '\n' ' ')"
    [ -n "${got// /}" ] || { echo "$svc ($id) has an empty network list" >&2; return 1; }
    if [ "$svc" = nginx-proxy ]; then want="$(printf '%s\n%s\n' "$net_id" "$edge_id" | sort | tr '\n' ' ')"; proxy="$id"; else want="$net_id "; fi
    [ "$got" = "$want" ] || { echo "$svc ($id) is on networks [${got% }], allowed exactly [${want% }]" >&2; return 1; }
    if [ "$oneoff" != True ]; then
      exp="$(awk -v s="$svc" '$1 == s { print $2 }' <<<"$hashes")"
      [ -n "$exp" ] && [ "$hash" = "$exp" ] || { echo "$svc ($id) was created from another configuration (config hash ${hash:-none}, model ${exp:-none})" >&2; return 1; }
    fi
    ip="$(dk inspect --format "{{with index .NetworkSettings.Networks \"$NET\"}}{{.IPAddress}}{{end}}" "$id")" \
      || { echo "docker inspect failed for $svc ($id)" >&2; return 1; }
    [ "$state" = running ] || ip=""
    out+="$svc $id ${hash:--} ${ip:--}"$'\n'
  done <<<"$list"
  members_net="$(dk network inspect --format '{{range $k, $v := .Containers}}{{$k}} {{end}}' "$NET")" || { echo "docker network inspect failed for $NET" >&2; return 1; }
  members_edge="$(dk network inspect --format '{{range $k, $v := .Containers}}{{$k}} {{end}}' "$EDGE")" || { echo "docker network inspect failed for $EDGE" >&2; return 1; }
  for id in $members_net; do
    [[ "$ids" == *" $id "* ]] && continue
    session_egress "$id" "$net_id" && continue
    echo "container $id on $NET is not part of compose project $COMPOSE" >&2; return 1
  done
  # EDGE: nginx-proxy, and in a session the egress proxy (on EDGE only when EDGE is internal, session_egress).
  [ -n "$proxy" ] && [[ " $members_edge " == *" $proxy "* ]] || { echo "$EDGE must hold exactly nginx-proxy (holds: ${members_edge:-nothing})" >&2; return 1; }
  for id in $members_edge; do
    [ "$id" = "$proxy" ] && continue
    session_egress "$id" "$net_id" && continue
    echo "$EDGE must hold exactly nginx-proxy (holds: ${members_edge:-nothing})" >&2; return 1
  done
  for svc in database php-fpm webserver nginx-proxy; do
    [[ "$seen" == *" $svc "* ]] || { echo "no $svc container in compose project $COMPOSE" >&2; return 1; }
  done
  # The outside-service simulator (unless MOCKS=off): in the model => it must run, on NET only (checked above).
  if awk '$1 == "mock"' <<<"$hashes" | grep -q .; then
    [[ "$seen" == *" mock "* ]] || { echo "the model has the mock service but compose project $COMPOSE runs no mock container" >&2; return 1; }
  fi
  printf 'network %s %s\nnetwork %s %s\n' "$NET" "$net_id" "$EDGE" "$edge_id"
  printf '%s' "$out" | sort
}

# dev_credentials_in DIR (round 5 P7): setup mounts tests/playwright and tests/test-framework READ-ONLY into the
# Playwright container, so a developer's .env (STAGE/LIVE credentials) or cached login sessions (fixtures/.auth) there
# would be readable in the run. Any of them present => the reason on stdout, return 1. (A missing DIR: nothing.)
dev_credentials_in() {
  local f
  for f in "$1/.env" "$1/fixtures/.auth" "$1"/.env.*; do
    [ -e "$f" ] || continue
    [ "$f" = "$1/.env.example" ] && continue
    echo "$f exists - it would be readable inside the e2e container; move it out of this checkout"
    return 1
  done
}

# new_run_id: 32 hex characters from the kernel (no pipe into head, see rand_chars).
new_run_id() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n'; }
