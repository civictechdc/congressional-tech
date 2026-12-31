"""Wave 1A unit tests for vpack-server release cutover, update.sh, healthcheck.sh, and Caddyfile."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from viewer_publication import body_text_export
from viewer_publication import spicyengine_release as sr

DEPLOY_DIR = Path(__file__).resolve().parents[3] / "deploy" / "spicyengine"


class _FakeResponse:
    def __init__(self, payload: dict, *, status: int = 200):
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _mk_stub(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_resolve_backend_python_and_default_health_url(tmp_path):
    assert sr.resolve_backend(None, {}) == "serenedb"
    assert sr.resolve_backend(None, {"SPICYENGINE_BACKEND": "vpack-server"}) == "vpack-server"
    assert sr.resolve_backend("serenedb", {"SPICYENGINE_BACKEND": "vpack-server"}) == "serenedb"
    with pytest.raises(ValueError, match="Invalid backend"):
        sr.resolve_backend("sqlite", {})

    assert sr._default_vpack_health_url({}) == "http://172.18.0.1:18090/v1/health"
    assert (
        sr._default_vpack_health_url({"SPICYENGINE_HOST": "10.0.0.2", "SPICYENGINE_PORT": "19090"})
        == "http://10.0.0.2:19090/v1/health"
    )

    eng_dir = tmp_path / "venv" / "bin"
    eng_dir.mkdir(parents=True)
    sib_py = _mk_stub(eng_dir, "python", "exit 0\n")
    eng_bin = _mk_stub(eng_dir, "spicyengine", "exit 0\n")
    assert sr._resolve_vpack_python("/custom/py", engine=eng_bin, environ={}) == "/custom/py"
    assert sr._resolve_vpack_python(None, engine=eng_bin, environ={"SPICYENGINE_VPACK_PYTHON": "/env/py"}) == "/env/py"
    if not (Path(sr.DEFAULT_VPACK_PYTHON).is_file() and os.access(sr.DEFAULT_VPACK_PYTHON, os.X_OK)):
        assert sr._resolve_vpack_python(None, engine=eng_bin, environ={}) == str(sib_py)
        assert sr._resolve_vpack_python(None, engine=None, environ={}) == sys.executable


def test_verify_vpack_health_and_search_fail_closed():
    rel = "a" * 64
    other_rel = "b" * 64
    ok_payload = {
        "ok": True,
        "backend": "vpack-server",
        "collection": "ct",
        "release_id": rel,
        "searchType": "hybrid",
        "index": {"ready": True, "release_id": rel, "searchType": "hybrid"},
    }
    res = sr.verify_vpack_health(
        "http://172.18.0.1:18090/v1/health",
        expected_release_id=rel,
        expected_search_type="hybrid",
        expected_collection="ct",
        wait_seconds=0.0,
        opener=lambda _req, timeout=15: _FakeResponse(ok_payload),
    )
    assert res["release_id"] == rel

    # Negative control: nested index.release_id matches, but top-level release_id is WRONG -> fail closed!
    with pytest.raises(RuntimeError, match="top-level release_id"):
        sr.verify_vpack_health(
            "http://172.18.0.1:18090/v1/health",
            expected_release_id=rel,
            expected_search_type="hybrid",
            expected_collection="ct",
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse(ok_payload | {"release_id": other_rel}),
        )

    # Negative control: top-level release_id missing -> fail closed!
    with pytest.raises(RuntimeError, match="top-level release_id"):
        sr.verify_vpack_health(
            "http://172.18.0.1:18090/v1/health",
            expected_release_id=rel,
            expected_search_type="hybrid",
            expected_collection="ct",
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse({k: v for k, v in ok_payload.items() if k != "release_id"}),
        )

    # Negative control: omitted "collection" when expected_collection="ct" -> fail closed!
    with pytest.raises(RuntimeError, match="collection"):
        sr.verify_vpack_health(
            "http://172.18.0.1:18090/v1/health",
            expected_release_id=rel,
            expected_search_type="hybrid",
            expected_collection="ct",
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse({k: v for k, v in ok_payload.items() if k != "collection"}),
        )

    # Negative control: wrong searchType, wrong collection, or ok=False -> fail closed!
    with pytest.raises(RuntimeError, match="top-level searchType"):
        sr.verify_vpack_health(
            "http://172.18.0.1:18090/v1/health",
            expected_release_id=rel,
            expected_search_type="hybrid",
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse(ok_payload | {"searchType": "fulltext"}),
        )
    with pytest.raises(RuntimeError, match="collection"):
        sr.verify_vpack_health(
            "http://172.18.0.1:18090/v1/health",
            expected_release_id=rel,
            expected_search_type="hybrid",
            expected_collection="ct",
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse(ok_payload | {"collection": "other"}),
        )
    with pytest.raises(RuntimeError, match="ok is not true"):
        sr.verify_vpack_health(
            "http://172.18.0.1:18090/v1/health",
            expected_release_id=rel,
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse(ok_payload | {"ok": False}),
        )

    # /v1/search readiness probe: positive + negative controls (empty, abstained, bad URL).
    seen = []

    def _ok_search(req, timeout=15):
        seen.append((req.full_url, req.get_method(), json.loads(req.data.decode("utf-8"))))
        return _FakeResponse({"results": [{"id": "doc-1"}], "abstained": False})

    sres = sr.verify_vpack_search(
        "http://172.18.0.1:18090/v1/health",
        check_query="housing",
        default_collection="ct",
        opener=_ok_search,
    )
    assert len(sres["results"]) == 1
    assert seen == [("http://172.18.0.1:18090/v1/search", "POST", {"query": "housing", "limit": 1, "collection": "ct"})]

    with pytest.raises(RuntimeError, match="empty results"):
        sr.verify_vpack_search(
            "http://172.18.0.1:18090/v1/health",
            check_query="housing",
            default_collection="ct",
            opener=lambda _req, timeout=15: _FakeResponse({"results": [], "abstained": False}),
        )
    with pytest.raises(RuntimeError, match="abstained"):
        sr.verify_vpack_search(
            "http://172.18.0.1:18090/v1/health",
            check_query="housing",
            default_collection="ct",
            opener=lambda _req, timeout=15: _FakeResponse({"results": [{"id": "doc-1"}], "abstained": True}),
        )
    with pytest.raises(ValueError, match="trailing /v1/health"):
        sr.verify_vpack_search("http://172.18.0.1:18090/status", check_query="housing", opener=_ok_search)


def test_update_vpack_backend_packs_checks_search_and_never_restarts_serenedb(tmp_path, monkeypatch, capsys):
    rel = "c" * 64
    text_sha = "d" * 64
    pin = {
        "release_id": rel,
        "text": {"release_id": rel, "sha256": text_sha, "contact_policy_sha256": body_text_export.POLICY_SHA256,
                 "key": f"derived/body_text/{text_sha}.parquet", "bytes": 1},
    }
    pin_path = tmp_path / "pin.json"
    pin_path.write_text(json.dumps(pin), encoding="utf-8")
    root = tmp_path / "releases"
    pointer_path = tmp_path / "archives" / "ct" / "current.json"
    pointer_path.parent.mkdir(parents=True)
    pointer_path.write_text(json.dumps({"releaseSeq": 4}), encoding="utf-8")
    migrate_script = tmp_path / "migrate_to_fast_search.py"
    migrate_script.write_text("# stub\n", encoding="utf-8")
    vpack_py = _mk_stub(tmp_path, "vpack-python", "exit 0\n")
    passages_path = tmp_path / "passages.json"
    passages_path.write_text(
        json.dumps({
            "release_id": rel,
            "model": "google/embeddinggemma-2",
            "dimensions": 512,
            "passages": 10,
            "documents": 2,
            "parquet": "/srv/passages/unified/*.parquet",
            "layout": "unified",
        }),
        encoding="utf-8",
    )

    monkeypatch.setattr(sr, "prepare", lambda *_a, **_kw: {"records": 2, "committee_vocabulary": {}})
    monkeypatch.setattr(sr, "source_files", lambda *_a, **_kw: (lambda _name: None))
    swap_calls = []
    monkeypatch.setattr(
        sr,
        "check_post_attach_swap",
        lambda *_a, **_kw: swap_calls.append(("check_post_attach_swap", _a, _kw)),
    )
    run_calls = []
    http_calls = []

    def _fake_runner(cmd, check=True):
        assert check is True
        run_calls.append(list(cmd))

    def _fake_opener(req, timeout=15):
        http_calls.append((req.full_url, req.get_method()))
        if req.full_url.endswith("/v1/health"):
            return _FakeResponse({
                "ok": True,
                "backend": "vpack-server",
                "collection": "ct",
                "release_id": rel,
                "searchType": "hybrid",
            })
        return _FakeResponse({"results": [{"id": "doc-1"}], "abstained": False})

    # Even with recycle_db_if_swapped=True, vpack-server NEVER calls check_post_attach_swap or systemctl!
    monkeypatch.setenv("SPICYENGINE_HOST", "10.1.2.3")
    monkeypatch.setenv("SPICYENGINE_PORT", "18095")
    sr.update(
        root,
        saved=pin_path,
        backend="vpack-server",
        vpack_pointer=pointer_path,
        vpack_migrate_script=migrate_script,
        vpack_python=vpack_py,
        passages_manifest=passages_path,
        check_query="housing",
        recycle_db_if_swapped=True,
        vpack_health_wait_sec=0.0,
        vpack_runner=_fake_runner,
        vpack_health_opener=_fake_opener,
    )
    assert swap_calls == []
    assert len(run_calls) == 1
    cmd = run_calls[0]
    assert cmd[0] == str(vpack_py)
    assert cmd[1] == str(migrate_script)
    assert cmd[2] == "pack"
    assert cmd[cmd.index("--exact-mode") + 1] == "fsek2"
    assert cmd[cmd.index("--lexical-mode") + 1] == "fshi1"
    assert cmd[cmd.index("--pointer") + 1] == str(pointer_path.resolve())
    assert cmd[cmd.index("--release-seq") + 1] == "5"
    assert "--passages" in cmd
    out_dir = Path(cmd[cmd.index("--out") + 1])
    assert out_dir.parent == pointer_path.parent.resolve()
    assert http_calls == [
        ("http://10.1.2.3:18095/v1/health", "GET"),
        ("http://10.1.2.3:18095/v1/search", "POST"),
    ]
    assert "spicyengine_vpack_skip_db_recycle" in capsys.readouterr().err

    # Negative control: dual (non-unified) passages manifest fails fast before invoking migrate_to_fast_search.py!
    dual_passages = tmp_path / "dual-passages.json"
    dual_passages.write_text(
        json.dumps({
            "release_id": rel,
            "model": "google/embeddinggemma-2",
            "dimensions": 512,
            "passages": 10,
            "documents": 2,
            "parquet": "/srv/passages/serving/*.parquet",
            "layout": "dual",
        }),
        encoding="utf-8",
    )
    run_calls.clear()
    with pytest.raises(ValueError, match="--unified-passages"):
        sr.update(
            root,
            saved=pin_path,
            backend="vpack-server",
            vpack_pointer=pointer_path,
            vpack_migrate_script=migrate_script,
            vpack_python=vpack_py,
            passages_manifest=dual_passages,
            vpack_health_wait_sec=0.0,
            vpack_runner=_fake_runner,
            vpack_health_opener=_fake_opener,
        )
    assert run_calls == []

    # Bootstrap skip-health mode packs and skips /v1/health and /v1/search.
    http_calls.clear()
    sr.update(
        root,
        saved=pin_path,
        backend="vpack-server",
        vpack_pointer=pointer_path,
        vpack_migrate_script=migrate_script,
        vpack_python=vpack_py,
        passages_manifest=passages_path,
        vpack_skip_health=True,
        vpack_runner=_fake_runner,
        vpack_health_opener=_fake_opener,
    )
    assert len(run_calls) == 1
    assert http_calls == []

    # Pointer release_id resolution helper for --vpack-verify-only.
    arch_dir = pointer_path.parent / "ct-r1"
    arch_dir.mkdir()
    (arch_dir / "server_manifest.json").write_text(
        json.dumps({"collectionMeta": {"release_id": rel}}), encoding="utf-8"
    )
    pointer_path.write_text(json.dumps({"release": "ct-r1"}), encoding="utf-8")
    assert sr._read_expected_release_id_from_pointer(pointer_path) == rel


def test_deploy_update_sh_vpack_steady_bootstrap_and_serenedb_unset_query(tmp_path):
    update_sh = DEPLOY_DIR / "update.sh"
    subprocess.run(["sh", "-n", str(update_sh)], check=True)

    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    log = tmp_path / "update.log"
    _mk_stub(stub_bin, "systemctl", f'printf "systemctl %s\\n" "$*" >> "{log}"\nexit 0\n')
    _mk_stub(stub_bin, "runuser", f'printf "runuser %s\\n" "$*" >> "{log}"\nexit 0\n')

    etc_dir = tmp_path / "etc"
    etc_dir.mkdir()
    (etc_dir / "search.env").write_text("SPICYENGINE_READY_QUERY=housing\n", encoding="utf-8")
    pointer = tmp_path / "archives" / "ct" / "current.json"
    pointer.parent.mkdir(parents=True)
    (etc_dir / "vpack-server.env").write_text(
        "SPICYENGINE_BACKEND=vpack-server\n"
        "SPICYENGINE_HOST=172.18.0.1\n"
        "SPICYENGINE_PORT=18090\n"
        "SPICYENGINE_DEFAULT_COLLECTION=ct\n"
        f"SPICYENGINE_VPACK_POINTER={pointer}\n",
        encoding="utf-8",
    )
    env = {
        "PATH": f"{stub_bin}:{os.environ.get('PATH', '')}",
        "SPICYENGINE_ETC_DIR": str(etc_dir),
        "SPICYENGINE_PYTHON_BIN": sys.executable,
        "SPICYENGINE_VPACK_PYTHON": "/opt/spicyengine/current/venv/bin/python",
        "SPICYENGINE_MIGRATE_SCRIPT": "/opt/spicyengine/current/tools/migrate_to_fast_search.py",
    }

    # Bootstrap (pointer absent): pack with --vpack-skip-health BEFORE start, then start, then --vpack-verify-only!
    subprocess.run(["sh", str(update_sh)], env=env, check=True)
    boot_lines = log.read_text(encoding="utf-8").splitlines()
    assert "--vpack-skip-health" in boot_lines[0]
    assert "--vpack-python /opt/spicyengine/current/venv/bin/python" in boot_lines[0]
    assert boot_lines[1] == "systemctl start spicyengine-vpack-server.service"
    assert "--vpack-verify-only" in boot_lines[2]
    assert "--check-query housing" in boot_lines[2]
    assert boot_lines[3] == "systemctl is-active --quiet spicyengine-vpack-server.service"
    boot_txt = "\n".join(boot_lines)
    assert "-G docker" not in boot_txt
    assert "systemctl start spicyengine.service" not in boot_txt
    assert "spicyengine-db.service" not in boot_txt

    # Steady-state (pointer present): start before pack, pass --vpack-python, never touch serenedb.
    pointer.write_text("{}\n", encoding="utf-8")
    log.write_text("", encoding="utf-8")
    subprocess.run(["sh", str(update_sh)], env=env, check=True)
    txt = log.read_text(encoding="utf-8")
    assert "systemctl start spicyengine-vpack-server.service" in txt
    assert "systemctl is-active --quiet spicyengine-vpack-server.service" in txt
    assert "--backend vpack-server" in txt
    assert "--vpack-skip-health" not in txt
    assert "--vpack-python /opt/spicyengine/current/venv/bin/python" in txt
    assert "--vpack-health-url http://172.18.0.1:18090/v1/health" in txt
    assert "--default-collection ct" in txt
    assert "-G docker" not in txt
    assert "systemctl start spicyengine.service" not in txt
    assert "spicyengine-db.service" not in txt

    # SereneDB branch with unset SPICYENGINE_READY_QUERY must not trip set -u.
    etc_sdb = tmp_path / "etc_sdb"
    etc_sdb.mkdir()
    (etc_sdb / "runtime.env").write_text("SPICYENGINE_DATABASE_PASSWORD=test\n", encoding="utf-8")
    (etc_sdb / "search.env").write_text("SPICYENGINE_BACKEND=serenedb\n", encoding="utf-8")
    log.write_text("", encoding="utf-8")
    subprocess.run(
        ["sh", str(update_sh)],
        env={
            "PATH": f"{stub_bin}:{os.environ.get('PATH', '')}",
            "SPICYENGINE_ETC_DIR": str(etc_sdb),
            "SPICYENGINE_PYTHON_BIN": sys.executable,
        },
        check=True,
    )
    sdb_txt = log.read_text(encoding="utf-8")
    assert "systemctl start spicyengine.service" in sdb_txt
    assert "--check-query" not in sdb_txt


def test_deploy_healthcheck_sh_vpack_env_sourcing_and_top_level_checks(tmp_path):
    healthcheck_sh = DEPLOY_DIR / "healthcheck.sh"
    subprocess.run(["sh", "-n", str(healthcheck_sh)], check=True)

    rel = "e" * 64
    health_file = tmp_path / "health.json"
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemAvailable:   4096000 kB\nSwapTotal:      8388608 kB\nSwapFree:       7340032 kB\n")
    journal_err = tmp_path / "journal_err.txt"
    journal_all = tmp_path / "journal_all.txt"
    journal_err.write_text("-- No entries --\n")
    journal_all.write_text('Nov 27 17:00:00 host vpack-server[1]: "POST /v1/search HTTP/1.1" 200 -\n')
    fake_journalctl = _mk_stub(
        tmp_path,
        "fake-journalctl",
        f'printf "jctl %s\\n" "$*" >> "{tmp_path}/jctl.log"\n'
        f'case "$*" in *" -p err "*) cat "{journal_err}" ;; *) cat "{journal_all}" ;; esac\n',
    )
    etc_dir = tmp_path / "etc"
    etc_dir.mkdir()
    (etc_dir / "vpack-server.env").write_text(
        "SPICYENGINE_BACKEND=vpack-server\n"
        "SPICYENGINE_HOST=172.18.0.1\n"
        "SPICYENGINE_PORT=18090\n"
        "SPICYENGINE_DEFAULT_COLLECTION=ct\n",
        encoding="utf-8",
    )

    def _run(payload: dict, extra_env: dict[str, str] | None = None):
        health_file.write_text(json.dumps(payload), encoding="utf-8")
        env = os.environ | {
            "INVOCATION_ID": "w1a-test",
            "SPICYENGINE_ETC_DIR": str(etc_dir),
            "SPICYENGINE_HEALTH_URL": health_file.as_uri(),
            "SPICYENGINE_HEALTHCHECK_MEMINFO_PATH": str(meminfo),
            "SPICYENGINE_HEALTHCHECK_DISK_PATH": str(tmp_path),
            "SPICYENGINE_HEALTHCHECK_MIN_DISK_FREE_GIB": "0",
            "SPICYENGINE_HEALTHCHECK_MIN_SWAP_FREE_MIB": "2048",
            "SPICYENGINE_HEALTHCHECK_MAX_429_COUNT": "20",
            "SPICYENGINE_HEALTHCHECK_JOURNALCTL": str(fake_journalctl),
            "SPICYENGINE_HEALTHCHECK_PYTHON": sys.executable,
            "SPICYENGINE_HEALTHCHECK_QUERY_PACK_ENV": str(tmp_path / "absent-qp.env"),
            "SPICYENGINE_HEALTHCHECK_VOCAB_ENV": str(tmp_path / "absent-v.env"),
        } | (extra_env or {})
        env.pop("SPICYENGINE_HEALTHCHECK_LOGGER", None)
        env.pop("SPICYENGINE_BACKEND", None)
        if extra_env and "SPICYENGINE_BACKEND" in extra_env:
            env["SPICYENGINE_BACKEND"] = extra_env["SPICYENGINE_BACKEND"]
        return subprocess.run(["sh", str(healthcheck_sh)], env=env, capture_output=True, text=True, check=False)

    # Positive control: auto-sources vpack-server.env (no SPICYENGINE_BACKEND in caller env!).
    ok_proc = _run({
        "ok": True,
        "backend": "vpack-server",
        "collection": "ct",
        "num_docs": 42,
        "release_id": rel,
        "searchType": "hybrid",
        "index": {"ready": True, "documents": 42, "sections": 100},
    }, {"SPICYENGINE_EXPECTED_RELEASE_ID": rel, "SPICYENGINE_EXPECTED_SEARCH_TYPE": "hybrid"})
    assert ok_proc.returncode == 0, ok_proc.stderr
    ok_data = json.loads(ok_proc.stdout.strip().removeprefix("<6>"))
    assert ok_data["backend"] == "vpack-server"
    assert ok_data["unit"] == "spicyengine-vpack-server.service"
    assert ok_data["release_id"] == rel
    assert ok_data["search_type"] == "hybrid"
    assert "spicyengine-vpack-server.service" in (tmp_path / "jctl.log").read_text(encoding="utf-8")

    # Negative control: omitted "collection" when vpack-server.env sets ct -> collection_mismatch + rc 1!
    nocol_proc = _run({
        "ok": True,
        "backend": "vpack-server",
        "release_id": rel,
        "searchType": "hybrid",
        "index": {"ready": True},
    })
    assert nocol_proc.returncode == 1
    nocol_data = json.loads(nocol_proc.stdout.strip().removeprefix("<3>"))
    assert "collection_mismatch" in nocol_data["alerts"]

    # Negative control: nested index.release_id matches, but top-level release_id is WRONG -> alert + rc 1!
    bad_proc = _run({
        "ok": True,
        "backend": "vpack-server",
        "collection": "ct",
        "release_id": "f" * 64,
        "searchType": "hybrid",
        "index": {"ready": True, "release_id": rel, "searchType": "hybrid"},
    }, {"SPICYENGINE_EXPECTED_RELEASE_ID": rel})
    assert bad_proc.returncode == 1
    bad_data = json.loads(bad_proc.stdout.strip().removeprefix("<3>"))
    assert bad_data["health_ok"] is False
    assert "release_id_mismatch" in bad_data["alerts"]

    # Default vpack-server URL derives from SPICYENGINE_HOST (172.18.0.1) and SPICYENGINE_PORT (18090).
    hc_text = healthcheck_sh.read_text(encoding="utf-8")
    assert 'DEFAULT_HEALTH_URL="http://${SPICYENGINE_HOST:-172.18.0.1}:${SPICYENGINE_PORT:-18090}/v1/health"' in hc_text
    assert 'DEFAULT_SERVICE_UNIT="spicyengine-vpack-server.service"' in hc_text


def test_caddyfile_allows_both_origins_without_wildcard_or_dup_vary():
    caddy = (DEPLOY_DIR / "Caddyfile").read_text(encoding="utf-8")
    assert "https://civictechdc.github.io" in caddy
    assert "https://congress.spicygov.ai" in caddy
    assert "Access-Control-Allow-Origin https://civictechdc.github.io" in caddy
    assert "Access-Control-Allow-Origin https://congress.spicygov.ai" in caddy
    assert "Access-Control-Allow-Origin *" not in caddy
    assert caddy.count("+Vary Origin") == 1
    assert "reverse_proxy 172.18.0.1:18090" in caddy
