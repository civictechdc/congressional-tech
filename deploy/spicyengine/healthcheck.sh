#!/bin/sh
# Strictly read-only health check for SpicyEngine; logs structured alerts without restarting services.
set -eu

_etc_dir=${SPICYENGINE_ETC_DIR:-/etc/spicyengine}
_caller_backend=${SPICYENGINE_BACKEND-}
_caller_backend_set=${SPICYENGINE_BACKEND+set}
_caller_health_url=${SPICYENGINE_HEALTH_URL-}
_caller_health_url_set=${SPICYENGINE_HEALTH_URL+set}
_caller_host=${SPICYENGINE_HOST-}
_caller_host_set=${SPICYENGINE_HOST+set}
_caller_port=${SPICYENGINE_PORT-}
_caller_port_set=${SPICYENGINE_PORT+set}
_caller_unit=${SPICYENGINE_HEALTHCHECK_UNIT-}
_caller_unit_set=${SPICYENGINE_HEALTHCHECK_UNIT+set}
_caller_collection=${SPICYENGINE_DEFAULT_COLLECTION-}
_caller_collection_set=${SPICYENGINE_DEFAULT_COLLECTION+set}
_caller_expected_rel=${SPICYENGINE_EXPECTED_RELEASE_ID-}
_caller_expected_rel_set=${SPICYENGINE_EXPECTED_RELEASE_ID+set}
_caller_expected_st=${SPICYENGINE_EXPECTED_SEARCH_TYPE-}
_caller_expected_st_set=${SPICYENGINE_EXPECTED_SEARCH_TYPE+set}
set -a
if [ -f "$_etc_dir/search.env" ]; then . "$_etc_dir/search.env"; fi
if [ "$_caller_backend" != "serenedb" ] && [ -f "$_etc_dir/vpack-server.env" ]; then
    if [ -z "${SPICYENGINE_BACKEND:-}" ] || [ "${SPICYENGINE_BACKEND:-}" = "vpack-server" ]; then
        . "$_etc_dir/vpack-server.env"
    fi
fi
if [ "$_caller_backend_set" = set ]; then SPICYENGINE_BACKEND=$_caller_backend; fi
if [ "$_caller_health_url_set" = set ]; then SPICYENGINE_HEALTH_URL=$_caller_health_url; fi
if [ "$_caller_host_set" = set ]; then SPICYENGINE_HOST=$_caller_host; fi
if [ "$_caller_port_set" = set ]; then SPICYENGINE_PORT=$_caller_port; fi
if [ "$_caller_unit_set" = set ]; then SPICYENGINE_HEALTHCHECK_UNIT=$_caller_unit; fi
if [ "$_caller_collection_set" = set ]; then SPICYENGINE_DEFAULT_COLLECTION=$_caller_collection; fi
if [ "$_caller_expected_rel_set" = set ]; then SPICYENGINE_EXPECTED_RELEASE_ID=$_caller_expected_rel; fi
if [ "$_caller_expected_st_set" = set ]; then SPICYENGINE_EXPECTED_SEARCH_TYPE=$_caller_expected_st; fi
set +a

BACKEND=${SPICYENGINE_BACKEND:-serenedb}
case "$BACKEND" in
    vpack-server)
        DEFAULT_HEALTH_URL="http://${SPICYENGINE_HOST:-172.18.0.1}:${SPICYENGINE_PORT:-18090}/v1/health"
        DEFAULT_SERVICE_UNIT="spicyengine-vpack-server.service"
        ;;
    serenedb)
        DEFAULT_HEALTH_URL="http://127.0.0.1:8090/v1/health"
        DEFAULT_SERVICE_UNIT="spicyengine.service"
        ;;
    *)
        echo "Invalid SPICYENGINE_BACKEND='$BACKEND'; expected serenedb or vpack-server" >&2
        exit 2
        ;;
esac
HEALTH_URL=${SPICYENGINE_HEALTH_URL:-$DEFAULT_HEALTH_URL}
LOOKBACK=${SPICYENGINE_HEALTHCHECK_LOOKBACK:-15 minutes ago}
MIN_SWAP_FREE_MIB=${SPICYENGINE_HEALTHCHECK_MIN_SWAP_FREE_MIB:-2048}
MIN_DISK_FREE_GIB=${SPICYENGINE_HEALTHCHECK_MIN_DISK_FREE_GIB:-15}
MAX_429_COUNT=${SPICYENGINE_HEALTHCHECK_MAX_429_COUNT:-20}
DISK_PATH=${SPICYENGINE_HEALTHCHECK_DISK_PATH:-/}
MEMINFO_PATH=${SPICYENGINE_HEALTHCHECK_MEMINFO_PATH:-/proc/meminfo}
SERVICE_UNIT=${SPICYENGINE_HEALTHCHECK_UNIT:-$DEFAULT_SERVICE_UNIT}
EXPECTED_RELEASE_ID=${SPICYENGINE_EXPECTED_RELEASE_ID:-}
EXPECTED_SEARCH_TYPE=${SPICYENGINE_EXPECTED_SEARCH_TYPE:-}
EXPECTED_COLLECTION=${SPICYENGINE_DEFAULT_COLLECTION:-}
QUERY_PACK_ENV=${SPICYENGINE_HEALTHCHECK_QUERY_PACK_ENV:-/etc/spicyengine/query-pack.env}
VOCAB_ENV=${SPICYENGINE_HEALTHCHECK_VOCAB_ENV:-/etc/spicyengine/vocab.env}
CATALOGS_URL=${SPICYENGINE_HEALTHCHECK_CATALOGS_URL:-}
JOURNALCTL_BIN=${SPICYENGINE_HEALTHCHECK_JOURNALCTL:-journalctl}
LOGGER_BIN=${SPICYENGINE_HEALTHCHECK_LOGGER:-logger}
if [ -n "${SPICYENGINE_HEALTHCHECK_PYTHON:-}" ]; then
    PYTHON_BIN=$SPICYENGINE_HEALTHCHECK_PYTHON
elif [ -x /opt/spicyengine/congress-prepare/bin/python ]; then
    PYTHON_BIN=/opt/spicyengine/congress-prepare/bin/python
else
    PYTHON_BIN=python3
fi

result=$("$PYTHON_BIN" - "$HEALTH_URL" "$LOOKBACK" "$MIN_SWAP_FREE_MIB" "$MIN_DISK_FREE_GIB" "$MAX_429_COUNT" \
    "$DISK_PATH" "$MEMINFO_PATH" "$SERVICE_UNIT" "$JOURNALCTL_BIN" \
    "$QUERY_PACK_ENV" "$VOCAB_ENV" "$CATALOGS_URL" \
    "$BACKEND" "$EXPECTED_RELEASE_ID" "$EXPECTED_SEARCH_TYPE" "$EXPECTED_COLLECTION" <<'PY'
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

(
    health_url,
    lookback,
    min_swap_free_mib,
    min_disk_free_gib,
    max_429_count,
    disk_path,
    meminfo_path,
    unit,
    journalctl_bin,
    query_pack_env_path,
    vocab_env_path,
    catalogs_url,
    backend,
    expected_release_id,
    expected_search_type,
    expected_collection,
) = sys.argv[1:17]
min_swap_free_mib = int(min_swap_free_mib)
min_disk_free_gib = float(min_disk_free_gib)
max_429_count = int(max_429_count)

alerts = []
payload = {"event": "spicyengine_healthcheck", "backend": backend, "unit": unit, "health_ok": False}

try:
    req = Request(health_url, headers={"User-Agent": "spicyengine-healthcheck/1"})
    with urlopen(req, timeout=5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        http_status = getattr(resp, "status", None)
        payload["http_status"] = http_status
        status_ok = (http_status == 200) if health_url.startswith(("http://", "https://")) else True
        if isinstance(data, dict):
            index = data.get("index") if isinstance(data.get("index"), dict) else {}
            index_ok = (index.get("ready") is True) if "ready" in index else True
            if backend == "vpack-server":
                top_release_id = data.get("release_id")
                top_search_type = data.get("searchType")
                top_collection = data.get("collection")
                has_top_release = isinstance(top_release_id, str) and bool(top_release_id.strip())
                has_top_search = isinstance(top_search_type, str) and bool(top_search_type.strip())
                payload["release_id"] = top_release_id
                payload["search_type"] = top_search_type
                payload["collection"] = top_collection
                payload["documents"] = index.get("documents") if "documents" in index else data.get("num_docs")
                payload["sections"] = index.get("sections") if "sections" in index else data.get("sections")
                payload["health_ok"] = bool(
                    status_ok and data.get("ok") is True and index_ok and has_top_release and has_top_search
                )
                if expected_release_id and top_release_id != expected_release_id:
                    payload["health_ok"] = False
                    alerts.append("release_id_mismatch")
                if expected_search_type and top_search_type != expected_search_type:
                    payload["health_ok"] = False
                    alerts.append("search_type_mismatch")
                if expected_collection and top_collection != expected_collection:
                    payload["health_ok"] = False
                    alerts.append("collection_mismatch")
            else:
                serenedb = data.get("serenedb") if isinstance(data.get("serenedb"), dict) else {}
                db_ok = (serenedb.get("connected") is True) if "connected" in serenedb else True
                payload["health_ok"] = bool(status_ok and data.get("ok") is True and db_ok and index_ok)
                payload["release_id"] = data.get("release_id") or index.get("release_id")
                payload["search_type"] = data.get("searchType") or index.get("searchType")
                payload["documents"] = index.get("documents") if "documents" in index else data.get("documents")
                payload["sections"] = index.get("sections") if "sections" in index else data.get("sections")
        if not payload["health_ok"]:
            alerts.append("health_not_ok")
except (OSError, URLError, ValueError) as exc:
    payload["health_error"] = str(exc)
    alerts.append("health_unreachable")

try:
    err_proc = subprocess.run(
        [journalctl_bin, "-u", unit, "-p", "err", "--since", lookback, "--no-pager", "-q"],
        check=True, capture_output=True, text=True,
    )
    err_lines = [line for line in err_proc.stdout.splitlines() if line.strip() and not line.startswith("-- ")]
    payload["err_lines_15m"] = len(err_lines)
    if err_lines:
        alerts.append(f"service_errors:{len(err_lines)}")
except (OSError, subprocess.SubprocessError) as exc:
    payload["journal_err_check_failed"] = str(exc)
    alerts.append("journal_err_unavailable")

try:
    all_proc = subprocess.run(
        [journalctl_bin, "-u", unit, "--since", lookback, "--no-pager", "-q"],
        check=True, capture_output=True, text=True,
    )
    count_429 = sum(1 for line in all_proc.stdout.splitlines() if re.search(r'"\s+429\b|\bHTTP/1\.[01]"\s+429\b|\b429\s+Too Many', line))
    payload["rate_limit_429_15m"] = count_429
    if count_429 >= max_429_count:
        alerts.append(f"rate_limit_429_burst:{count_429}")
except (OSError, subprocess.SubprocessError) as exc:
    payload["journal_429_check_failed"] = str(exc)
    alerts.append("journal_429_unavailable")

mem_file = Path(meminfo_path)
if mem_file.is_file():
    mem = {}
    for line in mem_file.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in ("SwapTotal:", "SwapFree:", "MemAvailable:"):
            mem[parts[0][:-1]] = int(parts[1]) * 1024
    if "SwapTotal" in mem and "SwapFree" in mem:
        swap_total_mib = round(mem["SwapTotal"] / (1024 ** 2), 1)
        swap_free_mib = round(mem["SwapFree"] / (1024 ** 2), 1)
        payload["swap_total_mib"] = swap_total_mib
        payload["swap_free_mib"] = swap_free_mib
        if mem["SwapTotal"] > 0 and swap_free_mib < min_swap_free_mib:
            alerts.append(f"low_swap_free:{swap_free_mib}MiB")
    if "MemAvailable" in mem:
        payload["mem_available_mib"] = round(mem["MemAvailable"] / (1024 ** 2), 1)

st = os.statvfs(disk_path)
disk_free_gib = round((st.f_bavail * st.f_frsize) / (1024 ** 3), 2)
payload["disk_free_gib"] = disk_free_gib
if disk_free_gib < min_disk_free_gib:
    alerts.append(f"low_disk_free:{disk_free_gib}GiB")


def _read_env_file(path_str):
    env_file = Path(path_str)
    if not env_file.is_file():
        return None
    values = {}
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key.strip()] = val
    return values


def _norm_sha256(value):
    text = str(value or "").strip().lower()
    return text[7:] if text.startswith("sha256:") else text


# Advisory read-only query-pack drift check; never alters alerts or exit status.
pack_env = _read_env_file(query_pack_env_path)
vocab_env = _read_env_file(vocab_env_path)
pack_path_str = (pack_env or {}).get("SPICYENGINE_QUERY_VECTOR_PACK", "").strip()
if pack_env is None or not pack_path_str:
    payload["pack_status"] = "disabled"
else:
    pack_file = Path(pack_path_str)
    if not pack_file.is_file():
        payload["pack_status"] = "missing"
    else:
        manifest_file = pack_file.with_name("query.json")
        if not manifest_file.is_file():
            payload["pack_status"] = "manifest_missing"
        else:
            try:
                manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("Pack manifest must be a JSON object")
            except (OSError, ValueError) as exc:
                payload["pack_status"] = "manifest_error"
                payload["pack_error"] = str(exc)
            else:
                entry_count = manifest.get("entry_count")
                if type(entry_count) is int:
                    payload["pack_entry_count"] = entry_count
                drift_reasons = []
                pinned_pack_sha = (pack_env or {}).get("SPICYENGINE_QUERY_VECTOR_PACK_SHA256", "").strip()
                if pinned_pack_sha and _norm_sha256(manifest.get("sha256")) != _norm_sha256(pinned_pack_sha):
                    drift_reasons.append("pack_sha256_mismatch")
                sources = manifest.get("sources") if isinstance(manifest.get("sources"), dict) else {}
                live_vocab_sha = (vocab_env or {}).get("SPICYENGINE_VOCAB_PACK_SHA256", "").strip()
                if live_vocab_sha and _norm_sha256(sources.get("vocabulary_pack_sha256")) != _norm_sha256(live_vocab_sha):
                    drift_reasons.append("vocabulary_pack_sha256_mismatch")
                effective_catalogs_url = catalogs_url.strip()
                if (
                    not effective_catalogs_url
                    and health_url.startswith(("http://", "https://"))
                    and health_url.endswith("/v1/health")
                ):
                    effective_catalogs_url = f"{health_url[:-len('/v1/health')]}/v1/catalogs"
                if effective_catalogs_url:
                    try:
                        cat_req = Request(
                            effective_catalogs_url,
                            headers={"User-Agent": "spicyengine-healthcheck/1"},
                        )
                        with urlopen(cat_req, timeout=2) as cat_resp:
                            cat_data = json.loads(cat_resp.read().decode("utf-8"))
                        if isinstance(cat_data, dict):
                            live_cfg = cat_data.get("configVersion")
                            if live_cfg and sources.get("catalog_config_version") != live_cfg:
                                drift_reasons.append("catalog_config_version_mismatch")
                    except (OSError, URLError, ValueError) as exc:
                        payload["pack_catalog_error"] = str(exc)
                if drift_reasons:
                    payload["pack_status"] = "drift"
                    payload["pack_drift_reasons"] = sorted(drift_reasons)
                else:
                    payload["pack_status"] = "ok"

payload["alerts"] = alerts
payload["status"] = "alert" if alerts else "ok"
print(json.dumps(payload, sort_keys=True))
PY
)

status=$(printf '%s\n' "$result" | "$PYTHON_BIN" -c 'import json,sys; print(json.load(sys.stdin)["status"])')
priority=user.info
level=6
rc=0
if [ "$status" != "ok" ]; then
    priority=user.err
    level=3
    rc=1
fi
if [ -n "${INVOCATION_ID:-}" ] && [ "${SPICYENGINE_HEALTHCHECK_LOGGER+set}" != set ]; then
    # The service sends stdout to journald with SyslogLevelPrefix enabled.
    printf '<%s>%s\n' "$level" "$result"
else
    printf '%s\n' "$result"
    if command -v "$LOGGER_BIN" >/dev/null 2>&1; then
        "$LOGGER_BIN" -t spicyengine-healthcheck -p "$priority" -- "$result" || true
    fi
fi
exit "$rc"
