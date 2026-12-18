#!/usr/bin/env bash
set -euo pipefail
umask 077

release=$1
releases=/opt/railway/releases
state=/var/opt/railway
env_file=/etc/opt/railway/.env
exec 9>"$state/deploy.lock"
flock 9

if [[ ! -e "$env_file" ]]; then
    volumes=$(docker volume ls --filter label=com.docker.compose.project=railway -q)
    if [[ -L "$state/current" || -n $volumes ]]; then
        printf 'Restore %s before deploying existing Railway data\n' "$env_file" >&2
        exit 1
    fi
    postgres_password=$(openssl rand -hex 24)
    rabbitmq_password=$(openssl rand -hex 24)
    minio_password=$(openssl rand -hex 24)
    jwt_secret=$(openssl rand -base64 48)
    temporary_env=$(mktemp "$env_file.XXXXXX")
    trap 'rm -f -- "$temporary_env"' EXIT
    printf '%s\n' \
        "RAILWAY_POSTGRES_PASSWORD=$postgres_password" \
        "RAILWAY_RABBITMQ_PASSWORD=$rabbitmq_password" \
        "RAILWAY_MINIO_PASSWORD=$minio_password" \
        "RAILWAY_JWT_SECRET=$jwt_secret" > "$temporary_env"
    ln -- "$temporary_env" "$env_file"
    rm -- "$temporary_env"
    trap - EXIT
fi

compose() {
    local version=$1
    shift
    RAILWAY_IMAGE_TAG="$version" docker compose --env-file "$env_file" --project-name railway \
        -f "$releases/$version/compose.yml" "$@"
}

activate() {
    local version=$1 code queues attempt
    compose "$version" up --detach --no-build --pull never --remove-orphans --wait --wait-timeout 180 || return
    code=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:5173/api/v1/tasks) || return
    if [[ $code != 401 ]]; then
        printf 'Expected the proxied API to return HTTP 401, got %s\n' "$code" >&2
        return 1
    fi
    for ((attempt = 0; attempt < 6; attempt++)); do
        if queues=$(compose "$version" exec -T rabbitmq rabbitmqctl -q -t 5 list_queues name consumers) &&
            awk '$1 ~ /^(document\.parse|ai\.analyze|assemble\.document)\.queue$/ && $2 > 0 { ready++ }
                 END { exit ready != 3 }' <<< "$queues"; then
            return 0
        fi
        sleep 2
    done
    printf 'Document, AI, or assembler worker not connected to RabbitMQ\n' >&2
    return 1
}

previous=
if [[ -L "$state/current" ]]; then
    previous=$(readlink -- "$state/current")
    previous=${previous##*/}
fi

restore() {
    if [[ -n $previous ]]; then
        printf 'Deployment failed. Restoring %s\n' "$previous" >&2
        activate "$previous" || printf 'Rollback failed for %s\n' "$previous" >&2
    fi
}

if [[ ${2:-} == load ]]; then
    docker image load
fi

configuration="$releases/$release/config.hash"
compose "$release" config --hash '*' > "$configuration"
activation_started=$SECONDS
trap 'trap "" HUP INT TERM; restore; exit 1' HUP INT TERM
if [[ -n $previous ]] && ! cmp -s -- "$configuration" "$releases/$previous/config.hash"; then
    if ! compose "$previous" stop frontend; then
        restore
        exit 1
    fi
    if ! pending=$(compose "$previous" exec -T postgres psql --username railway --dbname railway_gateway \
        --no-align --tuples-only --set ON_ERROR_STOP=1 \
        --command "SELECT count(*) FROM tasks WHERE status NOT IN ('COMPLETED', 'FAILED')") || [[ $pending != 0 ]]; then
        compose "$previous" start frontend
        printf 'Deployment stopped: cannot confirm that all tasks are finished\n' >&2
        exit 1
    fi
fi

if ! activate "$release" || ! ln -sfnT -- "$releases/$release" "$state/current"; then
    restore
    exit 1
fi
trap - HUP INT TERM
printf 'Deployed %s in %ss after image loading\n' "$release" "$((SECONDS - activation_started))"
