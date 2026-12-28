"""Wave 1A unit tests for vpack-server release cutover, update.sh, healthcheck.sh, and Caddyfile."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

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


def test_resolve_backend_defaults_and_rejects_invalid():
    assert sr.resolve_backend(None, {}) == "serenedb"
    assert sr.resolve_backend(None, {"SPICYENGINE_BACKEND": "vpack-server"}) == "vpack-server"
    assert sr.resolve_backend("serenedb", {"SPICYENGINE_BACKEND": "vpack-server"}) == "serenedb"
    with pytest.raises(ValueError, match="Invalid backend"):
        sr.resolve_backend("sqlite", {})


def test_verify_vpack_health_checks_top_level_release_id_and_search_type():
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
        "http://127.0.0.1:18090/v1/health",
        expected_release_id=rel,
        expected_search_type="hybrid",
        expected_collection="ct",
        wait_seconds=0.0,
        opener=lambda _req, timeout=15: _FakeResponse(ok_payload),
    )
    assert res["release_id"] == rel

    # Negative control: nested index.release_id matches, but top-level release_id is WRONG -> fail closed!
    wrong_top = ok_payload | {"release_id": other_rel}
    with pytest.raises(RuntimeError, match="top-level release_id"):
        sr.verify_vpack_health(
            "http://127.0.0.1:18090/v1/health",
            expected_release_id=rel,
            expected_search_type="hybrid",
            expected_collection="ct",
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse(wrong_top),
        )

    # Negative control: top-level release_id missing even though nested index.release_id matches -> fail closed!
    missing_top = {k: v for k, v in ok_payload.items() if k != "release_id"}
    with pytest.raises(RuntimeError, match="top-level release_id"):
        sr.verify_vpack_health(
            "http://127.0.0.1:18090/v1/health",
            expected_release_id=rel,
            expected_search_type="hybrid",
            expected_collection="ct",
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse(missing_top),
        )

    # Negative control: wrong searchType or wrong collection or ok=False -> fail closed!
    with pytest.raises(RuntimeError, match="top-level searchType"):
        sr.verify_vpack_health(
            "http://127.0.0.1:18090/v1/health",
            expected_release_id=rel,
            expected_search_type="hybrid",
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse(ok_payload | {"searchType": "fulltext"}),
        )
    with pytest.raises(RuntimeError, match="collection"):
        sr.verify_vpack_health(
            "http://127.0.0.1:18090/v1/health",
            expected_release_id=rel,
            expected_search_type="hybrid",
            expected_collection="ct",
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse(ok_payload | {"collection": "other"}),
        )
    with pytest.raises(RuntimeError, match="ok is not true"):
        sr.verify_vpack_health(
            "http://127.0.0.1:18090/v1/health",
            expected_release_id=rel,
            wait_seconds=0.0,
            opener=lambda _req, timeout=15: _FakeResponse(ok_payload | {"ok": False}),
        )


def test_update_vpack_backend_packs_fsek2_fshi1_and_never_restarts_serenedb(tmp_path, monkeypatch, capsys):
    rel = "c" * 64
    text_sha = "d" * 64
    pin = {
        "release_id": rel,
        "text": {"release_id": rel, "sha256": text_sha, "key": f"derived/body_text/{text_sha}.parquet", "bytes": 1},
    }
    pin_path = tmp_path / "pin.json"
    pin_path.write_text(json.dumps(pin), encoding="utf-8")
    root = tmp_path / "releases"
    pointer_path = tmp_path / "archives" / "ct" / "current.json"
    pointer_path.parent.mkdir(parents=True)
    pointer_path.write_text(json.dumps({"releaseSeq": 4}), encoding="utf-8")
    migrate_script = tmp_path / "migrate_to_fast_search.py"
    migrate_script.write_text("# stub\n", encoding="utf-8")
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

    def _fake_runner(cmd, check=True):
        assert check is True
        run_calls.append(list(cmd))

    def _fake_opener(req, timeout=15):
        assert req.full_url == "http://127.0.0.1:18090/v1/health"
        return _FakeResponse({
            "ok": True,
            "backend": "vpack-server",
            "collection": "ct",
            "release_id": rel,
            "searchType": "hybrid",
        })

    # Even with recycle_db_if_swapped=True, vpack-server NEVER calls check_post_attach_swap or systemctl!
    sr.update(
        root,
        saved=pin_path,
        backend="vpack-server",
        vpack_pointer=pointer_path,
        vpack_migrate_script=migrate_script,
        passages_manifest=passages_path,
        recycle_db_if_swapped=True,
        vpack_health_wait_sec=0.0,
        vpack_runner=_fake_runner,
        vpack_health_opener=_fake_opener,
    )
    assert swap_calls == []
    assert len(run_calls) == 1
    cmd = run_calls[0]
    assert cmd[1] == str(migrate_script)
    assert cmd[2] == "pack"
    assert cmd[cmd.index("--exact-mode") + 1] == "fsek2"
    assert cmd[cmd.index("--lexical-mode") + 1] == "fshi1"
    assert cmd[cmd.index("--pointer") + 1] == str(pointer_path.resolve())
    assert cmd[cmd.index("--release-seq") + 1] == "5"
    assert "--passages" in cmd
    out_dir = Path(cmd[cmd.index("--out") + 1])
    assert out_dir.parent == pointer_path.parent.resolve()
    ds = json.loads(Path(cmd[cmd.index("--dataset") + 1]).read_text(encoding="utf-8"))
    assert ds["input"]["parquet"].endswith("/prepared/archive-*.parquet")
    assert ds["fields"]["key"] == "member_key"
    assert not any("systemctl" in part or "spicyengine-db" in part for part in cmd)
    assert "spicyengine_vpack_skip_db_recycle" in capsys.readouterr().err


def test_deploy_update_sh_vpack_never_touches_serenedb_units(tmp_path):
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
    pointer.write_text("{}\n", encoding="utf-8")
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
        "SPICYENGINE_MIGRATE_SCRIPT": "/opt/spicyengine/current/tools/migrate_to_fast_search.py",
    }
    subprocess.run(["sh", str(update_sh)], env=env, check=True)
    txt = log.read_text(encoding="utf-8")
    assert "systemctl start spicyengine-vpack-server.service" in txt
    assert "systemctl is-active --quiet spicyengine-vpack-server.service" in txt
    assert "--backend vpack-server" in txt
    assert "--vpack-health-url http://172.18.0.1:18090/v1/health" in txt
    assert "--default-collection ct" in txt
    assert "-G docker" not in txt
    assert "systemctl start spicyengine.service" not in txt
    assert "spicyengine-db.service" not in txt


def test_deploy_healthcheck_sh_vpack_server_top_level_checks(tmp_path):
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

    def _run(payload: dict, extra_env: dict[str, str] | None = None):
        health_file.write_text(json.dumps(payload), encoding="utf-8")
        env = os.environ | {
            "INVOCATION_ID": "w1a-test",
            "SPICYENGINE_BACKEND": "vpack-server",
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
        return subprocess.run(["sh", str(healthcheck_sh)], env=env, capture_output=True, text=True, check=False)

    # Positive control: top-level release_id + searchType + ok=True (no serenedb key needed).
    ok_proc = _run({
        "ok": True,
        "backend": "vpack-server",
        "collection": "ct",
        "num_docs": 42,
        "release_id": rel,
        "searchType": "hybrid",
        "index": {"ready": True, "documents": 42, "sections": 100},
    }, {"SPICYENGINE_EXPECTED_RELEASE_ID": rel, "SPICYENGINE_EXPECTED_SEARCH_TYPE": "hybrid", "SPICYENGINE_DEFAULT_COLLECTION": "ct"})
    assert ok_proc.returncode == 0, ok_proc.stderr
    ok_data = json.loads(ok_proc.stdout.strip().removeprefix("<6>"))
    assert ok_data["backend"] == "vpack-server"
    assert ok_data["unit"] == "spicyengine-vpack-server.service"
    assert ok_data["release_id"] == rel
    assert ok_data["search_type"] == "hybrid"
    assert "spicyengine-vpack-server.service" in (tmp_path / "jctl.log").read_text(encoding="utf-8")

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

    # Negative control: default vpack-server URL uses port 18090 (verified via script text without network).
    hc_text = healthcheck_sh.read_text(encoding="utf-8")
    assert 'DEFAULT_HEALTH_URL="http://127.0.0.1:18090/v1/health"' in hc_text
    assert 'DEFAULT_SERVICE_UNIT="spicyengine-vpack-server.service"' in hc_text


def test_caddyfile_allows_both_origins_without_wildcard():
    caddy = (DEPLOY_DIR / "Caddyfile").read_text(encoding="utf-8")
    assert "https://civictechdc.github.io" in caddy
    assert "https://congress.spicygov.ai" in caddy
    assert "Access-Control-Allow-Origin https://civictechdc.github.io" in caddy
    assert "Access-Control-Allow-Origin https://congress.spicygov.ai" in caddy
    assert "Access-Control-Allow-Origin *" not in caddy
    assert "reverse_proxy 172.18.0.1:18090" in caddy
