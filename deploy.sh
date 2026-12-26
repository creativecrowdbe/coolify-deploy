#!/bin/sh
# Woodpecker plugin: deploys Coolify applications one after the other and waits for each.
# Settings and examples: README.md.
set -eu

# The only servers the token is ever sent to. Hard-coded on purpose: the token comes from a secret shared by all
# repositories, and a pipeline must not be able to send it somewhere else.
ALLOWED_SERVERS="https://clfy0.creativecrowd.be"

server="${PLUGIN_COOLIFY_SERVER:-https://clfy0.creativecrowd.be}"
server="${server%/}"
force="${PLUGIN_FORCE:-false}"
timeout="${PLUGIN_TIMEOUT:-900}" # seconds per application
poll="${PLUGIN_POLL:-5}"

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

allowed=no
for s in $ALLOWED_SERVERS; do
  [ "$server" = "$s" ] && allowed=yes
done
[ "$allowed" = yes ] || fail "coolify_server $server is not allowed (allowed: $ALLOWED_SERVERS)"
[ -n "${PLUGIN_API_TOKEN:-}" ] || fail "api_token is empty: is the secret available for this repository, event and plugin?"
case "$force" in
  true | True) force=true ;;
  false | False) force=false ;;
  *) fail "force must be true or false" ;;
esac
case "$timeout$poll" in *[!0-9]*) fail "timeout and poll must be whole seconds" ;; esac
[ "$poll" -gt 0 ] || fail "poll must be at least 1"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# In a file, so the token is not visible in the process list.
(umask 077 && printf 'Authorization: Bearer %s\n' "$PLUGIN_API_TOKEN" > "$tmp/auth")

# api METHOD PATH: the answer goes to $tmp/body. Returns 1 on any error, with the HTTP status in $http.
api() {
  http=$(curl -sS --max-time 30 -X "$1" -H "@$tmp/auth" -H "Accept: application/json" \
    -o "$tmp/body" -w '%{http_code}' "$server/api/v1/$2") || return 1
  case "$http" in 2??) return 0 ;; *) return 1 ;; esac
}

# Why the last api call failed, in one line.
reason() {
  message=$(jq -r '.message // empty' "$tmp/body" 2> /dev/null | head -c 300) || message=""
  echo "HTTP ${http:-000}${message:+: $message}"
}

# start UUID LABEL: starts the deploy, leaves the deployment's uuid in $deployment (empty for a Coolify service).
start() {
  api POST "deploy?uuid=$1&force=$force" || fail "$2: Coolify refused the deploy, $(reason)"
  deployment=$(jq -r '.deployments[0].deployment_uuid // empty' "$tmp/body") || fail "$2: unexpected answer from Coolify"
}

wait_for() {
  waited=0
  errors=0
  while :; do
    if api GET "deployments/$1"; then
      errors=0
      status=$(jq -r '.status // empty' "$tmp/body") || status=""
      case "$status" in
        finished) echo "$2: deployed"; return 0 ;;
        queued | in_progress) ;;
        *) fail "$2: deployment ended as '$status', see its log in Coolify" ;;
      esac
    else
      case "$http" in 401 | 403) fail "$2: started, but its status cannot be read, $(reason). The token needs the permission \"read\"" ;; esac
      # Coolify restarting or a short network problem: the deploy itself goes on.
      errors=$((errors + 1))
      [ "$errors" -lt 6 ] || fail "$2: started, but its status cannot be read, $(reason)"
    fi
    [ "$waited" -lt "$timeout" ] || fail "$2: not finished after $timeout seconds, see its log in Coolify"
    sleep "$poll"
    waited=$((waited + poll))
  done
}

# --- project_uuid: the setting of version 1. One resource by uuid, started without waiting. ---
if [ -z "${PLUGIN_APPLICATIONS:-}" ]; then
  [ -n "${PLUGIN_PROJECT_UUID:-}" ] || fail "set applications (names or uuids)"
  case "$PLUGIN_PROJECT_UUID" in *[!a-zA-Z0-9]*) fail "project_uuid is not a uuid" ;; esac
  start "$PLUGIN_PROJECT_UUID" "$PLUGIN_PROJECT_UUID"
  echo "$PLUGIN_PROJECT_UUID: deploy started, not waiting for it (use applications to wait)"
  exit 0
fi

# --- applications: names or uuids, in order. All are looked up first, so a typo deploys nothing. ---
api GET applications || fail "cannot list the applications, $(reason). The token needs the permissions \"read\" and \"deploy\""
jq -c '[.[] | {name, uuid}]' "$tmp/body" > "$tmp/applications" || fail "unexpected answer from Coolify"

printf '%s\n' "$PLUGIN_APPLICATIONS" | tr ',' '\n' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//; /^$/d' > "$tmp/wanted"
[ -s "$tmp/wanted" ] || fail "applications is empty"
: > "$tmp/todo"
while IFS= read -r name; do
  found=$(jq -r --arg n "$name" '[.[] | select(.name == $n or .uuid == $n) | .uuid] | unique | join(" ")' "$tmp/applications")
  case "$found" in
    "") fail "no Coolify application named $name (or the token is for another team)" ;;
    *" "*) fail "several Coolify applications are named $name, use the uuid: $found" ;;
  esac
  printf '%s %s\n' "$found" "$name" >> "$tmp/todo"
done < "$tmp/wanted"

while read -r uuid name; do
  start "$uuid" "$name"
  [ -n "$deployment" ] || fail "$name: Coolify did not start a deployment"
  echo "$name: deployment $deployment started"
  wait_for "$deployment" "$name"
done < "$tmp/todo"
