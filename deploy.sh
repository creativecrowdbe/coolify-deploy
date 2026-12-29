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
image_tag="${PLUGIN_IMAGE_TAG:-}" # empty: deploy the tag that is set on the application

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

if [ -n "$image_tag" ]; then
  [ -n "${PLUGIN_APPLICATIONS:-}" ] || fail "image_tag only works with applications"
  # Coolify stores the digest sha256:abc... as the tag sha256-abc...
  case "$image_tag" in sha256:*) image_tag="sha256-${image_tag#sha256:}" ;; esac
  case "$image_tag" in
    sha256-*)
      hash="${image_tag#sha256-}"
      case "$hash" in *[!a-f0-9]*) fail "image_tag is not a valid digest" ;; esac
      [ "${#hash}" -eq 64 ] || fail "image_tag is not a valid digest"
      ;;
    [.-]* | *[!a-zA-Z0-9_.-]*) fail "image_tag is not a valid Docker tag" ;;
  esac
  [ "${#image_tag}" -le 128 ] || fail "image_tag is longer than 128 characters"
  # Without force, Coolify answers with the deployment that is already running, if there is one. That one may be
  # deploying the previous tag, and would be reported here as a success. With force it always queues a new one.
  force=true
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# In a file, so the token is not visible in the process list.
(umask 077 && printf 'Authorization: Bearer %s\n' "$PLUGIN_API_TOKEN" > "$tmp/auth")

# api METHOD PATH [JSON]: the answer goes to $tmp/body. Returns 1 on any error, with the HTTP status in $http.
api() {
  method="$1"
  url="$server/api/v1/$2"
  if [ -n "${3:-}" ]; then
    set -- -H "Content-Type: application/json" --data "$3"
  else
    set --
  fi
  http=$(curl -sS --max-time 30 -X "$method" -H "@$tmp/auth" -H "Accept: application/json" "$@" \
    -o "$tmp/body" -w '%{http_code}' "$url") || return 1
  case "$http" in 2??) return 0 ;; *) return 1 ;; esac
}

# Why the last api call failed, in one line.
reason() {
  message=$(jq -r '.message // empty' "$tmp/body" 2> /dev/null | head -c 300) || message=""
  echo "HTTP ${http:-000}${message:+: $message}"
}

# patch_tag UUID TAG: an empty TAG clears it.
patch_tag() {
  api PATCH "applications/$1" "$(jq -nc --arg t "$2" '{docker_registry_image_tag: (if $t == "" then null else $t end)}')"
}

# set_tag UUID LABEL: puts image_tag on the application and remembers the old tag for restore_tag.
changed=""
set_tag() {
  api GET "applications/$1" || fail "$2: cannot read its image tag, $(reason)"
  old_tag=$(jq -r '.docker_registry_image_tag // empty' "$tmp/body") || fail "$2: unexpected answer from Coolify"
  [ "$old_tag" != "$image_tag" ] || return 0
  patch_tag "$1" "$image_tag" ||
    fail "$2: cannot set the image tag, $(reason). image_tag needs a token that also has the permission \"write\""
  changed="$1"
  echo "$2: image tag ${old_tag:-(none)} -> $image_tag"
}

# restore_tag LABEL: for a deploy that failed. Leaves the tag alone if another pipeline has changed it since.
restore_tag() {
  [ -n "$changed" ] || return 0
  if ! api GET "applications/$changed"; then
    echo "WARNING: $1: cannot check the image tag, $(reason). It may still be $image_tag, it was ${old_tag:-(none)}" >&2
  elif [ "$(jq -r '.docker_registry_image_tag // empty' "$tmp/body")" != "$image_tag" ]; then
    echo "$1: image tag was changed by something else in the meantime, not restored"
  elif patch_tag "$changed" "$old_tag"; then
    echo "$1: image tag restored to ${old_tag:-(none)}"
  else
    echo "WARNING: $1: image tag is still $image_tag, restoring ${old_tag:-(none)} failed, $(reason)" >&2
  fi
  changed=""
}

# start UUID LABEL: starts the deploy, leaves the deployment's uuid in $deployment (empty for a Coolify service).
start() {
  if ! api POST "deploy?uuid=$1&force=$force"; then
    why=$(reason)
    # Without an HTTP answer or with a server error, the deploy may have started: keep the tag it needs.
    case "$http" in 4??) restore_tag "$2" ;; esac
    fail "$2: Coolify refused the deploy, $why"
  fi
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
        failed | cancelled-by-user | skipped)
          restore_tag "$2"
          fail "$2: deployment ended as '$status', see its log in Coolify"
          ;;
        *) fail "$2: unexpected deployment status '$status', see its log in Coolify" ;;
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
jq -c '[.[] | {name, uuid, build_pack, image: .docker_registry_image_name}]' "$tmp/body" > "$tmp/applications" || fail "unexpected answer from Coolify"

printf '%s\n' "$PLUGIN_APPLICATIONS" | tr ',' '\n' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//; /^$/d' > "$tmp/wanted"
[ -s "$tmp/wanted" ] || fail "applications is empty"
: > "$tmp/todo"
while IFS= read -r name; do
  found=$(jq -r --arg n "$name" '[.[] | select(.name == $n or .uuid == $n) | .uuid] | unique | join(" ")' "$tmp/applications")
  case "$found" in
    "") fail "no Coolify application named $name (or the token is for another team)" ;;
    *" "*) fail "several Coolify applications are named $name, use the uuid: $found" ;;
  esac
  if [ -n "$image_tag" ]; then
    # A name that ends in @sha256 is an application created with a digest: Coolify cannot use a tag with it.
    jq -e --arg u "$found" '.[] | select(.uuid == $u) | .build_pack == "dockerimage" and (.image // "" | endswith("@sha256") | not)' \
      "$tmp/applications" > /dev/null || fail "$name: image_tag only works for a Docker image application, with an image name without @sha256"
  fi
  printf '%s %s\n' "$found" "$name" >> "$tmp/todo"
done < "$tmp/wanted"

while read -r uuid name; do
  changed=""
  [ -z "$image_tag" ] || set_tag "$uuid" "$name"
  start "$uuid" "$name"
  if [ -z "$deployment" ]; then
    restore_tag "$name"
    fail "$name: Coolify did not start a deployment"
  fi
  echo "$name: deployment $deployment started"
  wait_for "$deployment" "$name"
done < "$tmp/todo"
