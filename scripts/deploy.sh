#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
release="$(date -u +%Y%m%d%H%M%S)-$(openssl rand -hex 4)"
export RAILWAY_IMAGE_TAG="$release"
use_local_ai=${RAILWAY_USE_LOCAL_AI:-false}
case "$use_local_ai" in
    false) export RAILWAY_AI_BUILD_TARGET=worker ;;
    true) export RAILWAY_AI_BUILD_TARGET=rag ;;
    *) printf 'RAILWAY_USE_LOCAL_AI must be true or false\n' >&2; exit 1 ;;
esac
remote_dir="/opt/railway/releases/$release"
ssh_options=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3)
compose=(docker compose --env-file /dev/null -f docker-compose.yml)

endpoint=$(docker context inspect "$(docker context show)" --format '{{.Endpoints.docker.Host}}')
if [[ $endpoint != unix://* || ${DOCKER_HOST:-unix://} != unix://* ]]; then
    printf 'Deployment requires a local Docker socket\n' >&2
    exit 1
fi
platform=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')
export DOCKER_DEFAULT_PLATFORM="$platform"
server_platform=$(ssh "${ssh_options[@]}" erop \
    "set -e; umask 077; mkdir -p -- '$remote_dir'; docker version --format '{{.Server.Os}}/{{.Server.Arch}}'")
if [[ $server_platform != "$platform" ]]; then
    printf 'Docker platform mismatch: local %s, server %s\n' "$platform" "$server_platform" >&2
    exit 1
fi

build_started=$SECONDS
model=$("${compose[@]}" config --format json)
if [[ ${RAILWAY_BUILD_NETWORK:-default} == host ]]; then
    targets=$(jq -er '.services | to_entries[] | select(.value.build) | .key' <<< "$model")
    while IFS= read -r target; do
        docker buildx bake --file docker-compose.yml --set '*.network=host' --allow network.host --load "$target"
    done <<< "$targets"
else
    "${compose[@]}" --parallel 1 build
fi
"${compose[@]}" --parallel 1 pull --ignore-buildable --policy missing
printf 'Build and local pulls: %ss\n' "$((SECONDS - build_started))"
image_list=$(jq -er '.services | to_entries[] | [.key, .value.image] | @tsv' <<< "$model")
images=()
override='services:'
while IFS=$'\t' read -r service image; do
    id=$(docker image inspect --platform "$platform" --format '{{.Id}}' "$image")
    cached="railway-$service:${id#sha256:}"
    docker image tag "$image" "$cached"
    images+=("$cached")
    printf -v override '%s\n  %s:\n    image: %s' "$override" "$service" "$cached"
    if [[ $service == ai-service ]]; then
        printf -v override '%s\n    environment:\n      USE_LOCAL_AI: "%s"' "$override" "$use_local_ai"
    fi
done <<< "$image_list"

missing=$("${compose[@]}" --project-name railway -f docker-compose.deploy.yml -f - \
    config --no-interpolate --no-env-resolution --no-path-resolution <<< "$override" | \
    ssh "${ssh_options[@]}" erop "set -e; umask 077; cat > '$remote_dir/compose.yml'; \
        for image in ${images[*]}; do docker image inspect \"\$image\" >/dev/null 2>&1 || printf '%s\n' \"\$image\"; done")
rsync -p --chmod=F600 -e 'ssh -o BatchMode=yes -o StrictHostKeyChecking=yes' -- \
    scripts/activate-release.sh "erop:$remote_dir/"

if [[ -n $missing ]]; then
    mapfile -t to_send <<< "$missing"
    printf 'Transferring %s of %s images\n' "${#to_send[@]}" "${#images[@]}"
    docker image save --platform "$platform" "${to_send[@]}" | gzip -1 | \
        ssh "${ssh_options[@]}" erop "bash '$remote_dir/activate-release.sh' '$release' load"
else
    printf 'Transferring 0 of %s images\n' "${#images[@]}"
    ssh -n "${ssh_options[@]}" erop "bash '$remote_dir/activate-release.sh' '$release'"
fi
