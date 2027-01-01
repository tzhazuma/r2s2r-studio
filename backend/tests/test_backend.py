import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["R2S2R_RUNTIME_DIR"] = tempfile.mkdtemp(prefix="r2s2r_test_rt_")

from app.planner import apply_rule_contract, parse_dsl, semantic_match_tol, SCENARIOS
from app.presets import build_job_plan
from app.models import HostUpsert
from app.ssh_manager import SSHManager


def test_contract_fixes_handoff_and_zero_damage():
    sc = SCENARIOS[0]
    fixed = apply_rule_contract(sc["candidate_dsl"], sc["user"])
    assert parse_dsl(fixed)["syntax_ok"]
    assert semantic_match_tol(sc["candidate_dsl"], sc["gt"])["semantic_ok"] is False
    assert semantic_match_tol(fixed, sc["gt"])["semantic_ok"] is True
    ok_sc = SCENARIOS[3]
    assert apply_rule_contract(ok_sc["candidate_dsl"], ok_sc["user"]) == ok_sc["candidate_dsl"]


def test_contract_default_arm_by_scene_x():
    sc = SCENARIOS[1]
    fixed = apply_rule_contract(sc["candidate_dsl"], sc["user"])
    assert "PICK(L, bread, 0)" in fixed and "PLACE_IN(L, yellow_basket)" in fixed
    assert semantic_match_tol(fixed, sc["gt"])["semantic_ok"] is True


def test_syntax_rejection():
    assert parse_dsl("NOT_A_DSL(1,2)")["syntax_ok"] is False
    assert parse_dsl("")["syntax_ok"] is False


def test_password_never_persisted(tmp_path):
    mgr = SSHManager(tmp_path)
    body = HostUpsert(name="secret_host", host="127.0.0.1", username="u", auth_type="password", password="TopSecret_999!")
    pub = mgr.upsert(None, body)
    raw = (tmp_path / "hosts.json").read_text(encoding="utf-8")
    assert "TopSecret_999!" not in raw
    assert "TopSecret_999!" not in pub.model_dump_json()
    assert pub.has_session_password is True
    mgr.clear_password(pub.id)
    assert mgr.list_public()[-1].has_session_password is False


def test_failover_resolution_mocked(tmp_path, monkeypatch):
    mgr = SSHManager(tmp_path)
    mgr.upsert(None, HostUpsert(name="p149", host="10.19.138.149", username="u", auth_type="agent", fallback_ids=["srv148"]))
    p149_id = [h.id for h in mgr.list_public() if h.name == "p149"][0]

    def fake_test(cid):
        return {"ok": cid != p149_id, "error": "banner timeout" if cid == p149_id else None, "latency_ms": 10}

    monkeypatch.setattr(mgr, "test_connection", fake_test)
    eff, fb, tried = mgr.resolve_target(p149_id, allow_failover=True)
    assert eff == "srv148" and fb is True and len(tried) == 2
    with pytest.raises(ConnectionError):
        mgr.resolve_target(p149_id, allow_failover=False)


def test_presets_validation():
    with pytest.raises(ValueError):
        build_job_plan("remote_command", {"command": "nvidia-smi"}, [])
    with pytest.raises(ValueError):
        build_job_plan("llamacpp_bench", {"model": "/tmp/a.gguf", "extra_flags": "-ngl; rm -rf /"}, [])
    plan = build_job_plan("llamacpp_bench", {"model": "/tmp/a.gguf", "ncmoe": 12, "gpus": [0, 3]}, [])
    assert plan["kind"] == "python_script" and "-ncmoe" in plan["preview_command"] and "3" in plan["preview_command"]


from fastapi.testclient import TestClient
from app.main import app

@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c



def test_api_health_hosts_planner_latency(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["ok"]
    hosts = client.get("/api/hosts").json()
    assert len(hosts) >= 3
    assert all("password" not in h or h.get("password") is None for h in hosts)

    sc = SCENARIOS[0]
    pr = client.post("/api/planner/run", json=dict(candidate_dsl=sc["candidate_dsl"], user=sc["user"], gt=sc["gt"], use_contract=True))
    assert pr.status_code == 200
    body = pr.json()
    assert body["model_only_eval"]["semantic_ok"] is False
    assert body["with_rule_eval"]["semantic_ok"] is True
    assert body["after_parse"]["invariants"]["holder_chain_ok"] is True

    lat = client.post("/api/latency/simulate", json=dict(delay_s=0.8, use_foresight=True, use_contract=True, friction_scale=1.0))
    assert lat.status_code == 200
    sel = lat.json()["selected"]
    assert sel["C_foresight_chunk"]["sr"] > sel["C_stale_chunk"]["sr"]
    assert sel["F_freeze"]["sr"] == 0.0


def test_api_job_safety_and_bench_db(client):
    bad = client.post("/api/jobs", json={"preset": "remote_command", "host_id": "srv148", "params": {"command": "echo hi"}})
    assert bad.status_code == 400
    prev = client.post("/api/jobs/preview", json={"preset": "vllm_bench", "host_id": "srv149", "params": {"model": "/m", "tp": 2, "cpu_offload_gb": 12}})
    assert prev.status_code == 200 and prev.json()["ok"]
    b = client.get("/api/benchmarks")
    assert b.status_code == 200 and len(b.json()["records"]) >= 5
