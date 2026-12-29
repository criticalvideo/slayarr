#!/usr/bin/env bash
# Runs on the server, in this repo: pull the latest commit and apply it.
# web/ is mounted straight into the indexer, so it goes live on the pull alone.
#   ./deploy.sh          rebuild remux/indexer (and cast, where it's on) only if their folders changed
#   ./deploy.sh --all    rebuild everything
set -euo pipefail

cd "$(dirname "$0")"
[[ -f .env ]] || { echo "no .env here: cp .env.example .env and fill it in" >&2; exit 1; }

before=${DEPLOY_BEFORE:-$(git rev-parse HEAD)}
git pull --ff-only
after=$(git rev-parse HEAD)
changed=$(git diff --name-only "$before" "$after")
# Bash keeps reading the old copy of this file after the pull replaces it: run the new one instead,
# telling it where we started so it still sees what changed.
if [[ -z ${DEPLOY_BEFORE:-} ]] && grep -qx deploy.sh <<<"$changed"; then
  DEPLOY_BEFORE=$before exec ./deploy.sh "$@"
fi
# The build the app reports in /help, so you can tell which version a device is running.
git log -1 --format='{"commit": "%h", "date": "%cd"}' --date=format:'%Y-%m-%d %H:%M' > web/version.json

prewarm_indexer() {
  local timeout_cmd=""
  command -v timeout >/dev/null 2>&1 && timeout_cmd="timeout 120"
  # --pull never uses the image just built, without another build or replacing the running service.
  $timeout_cmd docker compose run --rm --no-deps -T --pull never \
    indexer python3 server.py --warm-only >/dev/null 2>&1
}

wait_for_indexer() {
  local deadline=$((SECONDS + 60)) probe
  echo "waiting for the indexer's local health check"
  while (( SECONDS < deadline )); do
    # The image already has Python: ask 127.0.0.1 directly, never the retrying gateway.
    docker compose exec -T indexer python3 -c 'import os, urllib.request; port = os.environ.get("LISTEN", "127.0.0.1:9193").rsplit(":", 1)[-1]; r = urllib.request.urlopen("http://127.0.0.1:" + port + "/health", timeout=1); r.read(); r.close()' >/dev/null 2>&1 &
    probe=$!
    # The Docker client itself can stall before Python starts: wait on it here, and kill it at the deadline.
    while kill -0 "$probe" 2>/dev/null && (( SECONDS < deadline )); do sleep 1; done
    if kill -0 "$probe" 2>/dev/null; then kill -KILL "$probe" 2>/dev/null || true; fi
    if wait "$probe" 2>/dev/null; then return 0; fi
    sleep 1
  done
  echo "indexer did not answer its local health check within 60 s" >&2
  return 1
}

# Ask Compose which services are enabled, including profiles set outside .env.
# Build each changed or missing local image once. Let up pull registry images.
services=$(docker compose config --services)
indexer_rebuilt=0
if [[ "${1:-}" == "--all" ]]; then
  docker compose build
  indexer_rebuilt=1
else
  git log --oneline "$before..$after"
  build=()
  for service in $services; do
    case "$service" in indexer|cast|remux) ;; *) continue ;; esac
    if grep -q "^$service/" <<<"$changed" || ! docker image inspect "$(docker compose config --images "$service")" >/dev/null 2>&1; then
      build+=("$service")
      if [[ "$service" == indexer ]]; then indexer_rebuilt=1; fi
    fi
  done
  if [[ ${#build[@]} -gt 0 ]]; then docker compose build "${build[@]}"; fi
fi

# Fill caches in the new image before the old indexer goes away. First install and an unconfigured
# server have no running source list to warm; run does not replace or stop the service container.
if (( indexer_rebuilt )) \
    && docker compose ps --services --status running indexer 2>/dev/null | grep -qx indexer \
    && docker compose exec -T indexer test -s /data/sources.json >/dev/null 2>&1; then
  prewarm_indexer || echo "indexer prewarm failed; continuing with the cold fallback" >&2
fi

# pull_policy=build must not repeat any build above; up still pulls missing registry images.
docker compose up -d --no-build       # apply compose and .env changes without forced recreations
if grep -q '^gateway/' <<<"$changed"; then docker compose restart gateway; fi
if (( indexer_rebuilt )); then wait_for_indexer; fi
docker compose ps
