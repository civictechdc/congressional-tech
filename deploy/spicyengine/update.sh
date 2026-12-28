#!/bin/sh
# Install the current complete release, or replay a saved --pin.
set -eu
_etc_dir=${SPICYENGINE_ETC_DIR:-/etc/spicyengine}
_caller_backend=${SPICYENGINE_BACKEND-}
set -a
SPICYENGINE_STATE_DIR=${SPICYENGINE_STATE_DIR:-/var/lib/spicyengine}
if [ -f "$_etc_dir/runtime.env" ]; then . "$_etc_dir/runtime.env"; fi
if [ -f "$_etc_dir/search.env" ]; then . "$_etc_dir/search.env"; fi
if [ "$_caller_backend" != "serenedb" ] && [ -f "$_etc_dir/vpack-server.env" ]; then
    if [ -z "${SPICYENGINE_BACKEND:-}" ] || [ "${SPICYENGINE_BACKEND:-}" = "vpack-server" ]; then
        . "$_etc_dir/vpack-server.env"
    fi
fi
if [ -n "$_caller_backend" ]; then
    SPICYENGINE_BACKEND=$_caller_backend
fi
PYTHONPATH=${PYTHONPATH:-/opt/spicyengine/congress-current}
set +a

backend=${SPICYENGINE_BACKEND:-serenedb}
python_bin=${SPICYENGINE_PYTHON_BIN:-/opt/spicyengine/congress-prepare/bin/python}
release_root=${SPICYENGINE_ROOT_DIR:-/srv/spicyengine/input/releases}
engine_bin=${SPICYENGINE_ENGINE_BIN:-/opt/spicyengine/current/venv/bin/spicyengine}

if [ "${SPICYENGINE_CITED_AUTHORITIES:-false}" = true ]; then
    set -- --cited-authorities "$@"
fi

case "$backend" in
    vpack-server)
        vpack_pointer=${SPICYENGINE_VPACK_POINTER:-/srv/spicyengine/archives/ct/current.json}
        vpack_collection=${SPICYENGINE_DEFAULT_COLLECTION:-ct}
        vpack_health_url=${SPICYENGINE_HEALTH_URL:-http://${SPICYENGINE_HOST:-172.18.0.1}:${SPICYENGINE_PORT:-18090}/v1/health}
        migrate_script=${SPICYENGINE_MIGRATE_SCRIPT:-/opt/spicyengine/current/tools/migrate_to_fast_search.py}
        vpack_python=${SPICYENGINE_VPACK_PYTHON:-/opt/spicyengine/current/venv/bin/python}
        if [ -n "${SPICYENGINE_READY_QUERY:-}" ]; then
            set -- --check-query "$SPICYENGINE_READY_QUERY" "$@"
        fi
        if [ ! -f "$vpack_pointer" ]; then
            # Bootstrap: pack and write initial pointer before starting vpack-server, then verify live.
            runuser -u spicyengine -g spicyengine -- "$python_bin" \
                -m viewer_publication.spicyengine_release \
                --backend vpack-server \
                --root "$release_root" \
                --prefer-staged \
                --vpack-pointer "$vpack_pointer" \
                --default-collection "$vpack_collection" \
                --vpack-health-url "$vpack_health_url" \
                --vpack-migrate-script "$migrate_script" \
                --vpack-python "$vpack_python" \
                --vpack-skip-health "$@"
            systemctl start spicyengine-vpack-server.service
            if [ -n "${SPICYENGINE_READY_QUERY:-}" ]; then
                runuser -u spicyengine -g spicyengine -- "$python_bin" \
                    -m viewer_publication.spicyengine_release \
                    --vpack-verify-only \
                    --backend vpack-server \
                    --vpack-pointer "$vpack_pointer" \
                    --default-collection "$vpack_collection" \
                    --vpack-health-url "$vpack_health_url" \
                    --check-query "$SPICYENGINE_READY_QUERY"
            else
                runuser -u spicyengine -g spicyengine -- "$python_bin" \
                    -m viewer_publication.spicyengine_release \
                    --vpack-verify-only \
                    --backend vpack-server \
                    --vpack-pointer "$vpack_pointer" \
                    --default-collection "$vpack_collection" \
                    --vpack-health-url "$vpack_health_url"
            fi
        else
            systemctl start spicyengine-vpack-server.service
            runuser -u spicyengine -g spicyengine -- "$python_bin" \
                -m viewer_publication.spicyengine_release \
                --backend vpack-server \
                --root "$release_root" \
                --prefer-staged \
                --vpack-pointer "$vpack_pointer" \
                --default-collection "$vpack_collection" \
                --vpack-health-url "$vpack_health_url" \
                --vpack-migrate-script "$migrate_script" \
                --vpack-python "$vpack_python" "$@"
        fi
        systemctl is-active --quiet spicyengine-vpack-server.service
        ;;
    serenedb)
        set -a
        # Disambiguate SereneDB Postgres port from HTTP SPICYENGINE_PORT used by vpack-server.
        SPICYENGINE_DB_PORT="${SPICYENGINE_DB_PORT:-17910}"
        SPICYENGINE_PORT="$SPICYENGINE_DB_PORT"
        COMPOSE_PROJECT_NAME=${COMPOSE_PROJECT_NAME:-spicyengine}
        set +a
        if [ ! -f "$_etc_dir/runtime.env" ]; then
            echo "Missing $_etc_dir/runtime.env for serenedb backend" >&2
            exit 1
        fi
        if [ -n "${SPICYENGINE_READY_QUERY:-}" ]; then
            set -- --check-query "$SPICYENGINE_READY_QUERY" "$@"
        fi
        runuser -u spicyengine -g spicyengine -G docker -- "$python_bin" \
            -m viewer_publication.spicyengine_release --backend serenedb --root "$release_root" \
            --engine "$engine_bin" --prefer-staged "$@"
        systemctl start spicyengine.service
        ;;
    *)
        echo "Invalid SPICYENGINE_BACKEND='$backend'; expected serenedb or vpack-server" >&2
        exit 2
        ;;
esac
