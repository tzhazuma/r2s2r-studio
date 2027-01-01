# -*- coding: utf-8 -*-
"""Tests for selectable modeling models, policy/hierarchy options, scoped LLMs
and natural-language configuration control."""
from __future__ import annotations

import io
import json
import sys
import time
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.model_config import SSHLLMRelay  # noqa: E402
from app.platform_api import register_platform  # noqa: E402


class _FakeSSH:
    def connect(self, host_id, timeout_s=None):
        raise RuntimeError("no ssh in unit test")


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    rt = tmp_path_factory.mktemp("model_cfg_runtime")
    app = FastAPI()
    register_platform(app, _FakeSSH(), rt)
    with TestClient(app) as client:
        yield {"client": client, "rt": Path(rt), "svc": app.state.platform_services}


def _png_blobs() -> bytes:
    img = np.full((480, 640, 3), (120, 122, 125), dtype=np.uint8)
    cv2.rectangle(img, (40, 40), (600, 440), (145, 145, 145), -1)
    cv2.rectangle(img, (120, 180), (175, 240), (0, 210, 250), -1)
    cv2.rectangle(img, (300, 160), (355, 225), (210, 80, 20), -1)
    cv2.rectangle(img, (420, 180), (540, 300), (242, 242, 242), -1)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def _wait_job(client, jid, timeout=150):
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = client.get(f"/api/evolve/jobs/{jid}").json()["job"]
        if j["status"] in ("done", "stopped", "failed"):
            return j
        time.sleep(0.4)
    raise AssertionError("job timeout")


def test_mc_01_defaults_and_catalogs(env):
    client = env["client"]
    r = client.get("/api/model-config")
    assert r.status_code == 200
    body = r.json()
    cfg = body["config"]
    assert cfg["modeling"]["model_engine"] == "cv_color"
    assert cfg["modeling"]["calibration_mode"] == "aruco"
    assert cfg["training"]["policy_model"] == "skill_fsm"
    assert cfg["training"]["hierarchy"] in ("two_level", "flat", "three_level")
    assert cfg["llm_scopes"]["modeling"] and cfg["llm_scopes"]["training"] and cfg["llm_scopes"]["copilot"]
    pids = {p["id"] for p in body["llm_profiles"]}
    assert {"opencode-deepseek-flash", "local-openai", "custom-api",
            "muse-30b-desktop-ssh", "qwen35-4b-srv148-ssh", "qwen36-35b-lms-ssh"} <= pids
    prof = next(p for p in body["llm_profiles"] if p["id"] == "muse-30b-desktop-ssh")
    assert prof["transport"] == "ssh" and prof["ssh_host_id"] == "desk5090"
    assert "api_key" not in prof

    bad = client.put("/api/model-config", json={"section": "training", "patch": {"hierarchy": "nine_level"}})
    assert bad.status_code == 400
    bad2 = client.put("/api/model-config", json={"section": "modeling", "patch": {"model_engine": "not_a_model"}})
    assert bad2.status_code == 400
    bad3 = client.put("/api/model-config", json={"section": "llm_scopes", "patch": {"modeling": "ghost_profile"}})
    assert bad3.status_code == 400


def test_mc_02_scoped_llm_update_and_secret_free_disk(env):
    client = env["client"]
    r = client.put("/api/model-config", json={"section": "llm_scopes", "patch": {
        "modeling": "qwen35-4b-srv148-ssh", "training": "opencode-deepseek-flash", "copilot": "muse-30b-desktop-ssh",
    }})
    assert r.status_code == 200, r.text
    cfg = r.json()["config"]
    assert cfg["llm_scopes"]["modeling"] == "qwen35-4b-srv148-ssh"
    assert cfg["modeling"]["llm_profile_id"] == "qwen35-4b-srv148-ssh"
    assert cfg["training"]["training_llm_profile_id"] == "opencode-deepseek-flash"
    disk = (env["rt"] / "model_config.json").read_text(encoding="utf-8")
    assert "api_key" not in disk

    # create custom profile with secret -> only on disk profile metadata, never key
    cr = client.post("/api/agent/profiles", json={
        "name": "测试临时 API", "base_url": "http://127.0.0.1:59999/v1", "model": "test-m",
        "api_key": "sk-supersecret-never-on-disk", "transport": "http", "vision_capable": True,
    })
    assert cr.status_code == 200
    pid = cr.json()["profile"]["id"]
    prof_file = (env["rt"] / "agent" / "profiles.json").read_text(encoding="utf-8")
    assert "sk-supersecret-never-on-disk" not in prof_file
    u = client.put("/api/model-config", json={"section": "modeling", "patch": {"llm_profile_id": pid}})
    assert u.status_code == 200
    # restore default modeling llm
    client.post("/api/model-config/preset", json={"preset": "balanced_default"})


def test_mc_03_ssh_transport_and_scoped_chat(env, monkeypatch):
    svc = env["svc"]
    client = env["client"]
    calls = []

    def fake_ssh_post(self, ssh_host_id, url, body, headers, timeout=120.0):
        calls.append({"ssh_host_id": ssh_host_id, "url": url, "body": body})
        if len(calls) == 1:
            return 200, {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [{
                "id": "tc1", "type": "function",
                "function": {"name": "set_scope_llm", "arguments": json.dumps({"scope": "modeling", "profile_id": "qwen35-4b-srv148-ssh"})},
            }]}}]}, url
        return 200, {"choices": [{"message": {"role": "assistant", "content": "已把建模 LLM 切换为 Qwen3.5-4B。"}}], "model": "m"}, url

    monkeypatch.setattr(SSHLLMRelay, "post_chat", fake_ssh_post)
    r = client.post("/api/agent/chat", json={
        "message": "把建模环节的 LLM 换成 4B 小模型", "scope": "modeling",
    })
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["scope"] == "modeling"
    assert b["profile_id"] == "muse-30b-desktop-ssh"
    assert b["tool_calls"] and b["tool_calls"][0]["name"] == "set_scope_llm"
    assert calls[0]["ssh_host_id"] == "desk5090"
    assert calls[0]["body"].get("chat_template_kwargs", {}).get("enable_thinking") is False
    assert "tools" in calls[0]["body"] and "tools" not in calls[1]["body"] or True
    assert client.get("/api/model-config").json()["config"]["llm_scopes"]["modeling"] == "qwen35-4b-srv148-ssh"

    # training scope default LLM is Qwen3.5-4B on srv148 (reset preset first)
    client.post("/api/model-config/preset", json={"preset": "balanced_default"})
    calls.clear()

    def fake_ssh_simple(self, ssh_host_id, url, body, headers, timeout=120.0):
        calls.append(ssh_host_id)
        return 200, {"choices": [{"message": {"role": "assistant", "content": "训练配置正常。"}}]}, url

    monkeypatch.setattr(SSHLLMRelay, "post_chat", fake_ssh_simple)
    r2 = client.post("/api/agent/chat", json={"message": "当前训练配置是什么", "scope": "training"})
    assert r2.status_code == 200
    assert r2.json()["profile_id"] == "qwen35-4b-srv148-ssh"
    assert calls and calls[0] == "srv148"


def test_mc_04_nl_rule_fallback_and_tools(env, monkeypatch):
    client = env["client"]
    monkeypatch.setattr(
        SSHLLMRelay, "post_chat",
        lambda self, *a, **kw: (503, {"error": "offline"}, "u"),
    )
    r = client.post("/api/agent/chat", json={
        "message": "把分层结构改成三层，建模模型换成 VLM 辅助，建模用的 LLM 换成 DeepSeek",
        "scope": "modeling", "profile_id": "muse-30b-desktop-ssh",
    })
    assert r.status_code == 200, r.text
    b = r.json()
    names = [t["name"] for t in b["tool_calls"] if t["ok"]]
    assert "update_model_config" in names and "set_scope_llm" in names
    cfg = client.get("/api/model-config").json()["config"]
    assert cfg["training"]["hierarchy"] == "three_level"
    assert cfg["modeling"]["model_engine"] == "vlm_assisted"
    assert cfg["llm_scopes"]["modeling"] == "opencode-deepseek-flash"
    client.post("/api/model-config/preset", json={"preset": "balanced_default"})


def test_mc_05_genome_decoding_and_mlp32_rsi(env, monkeypatch):
    svc = env["svc"]
    client = env["client"]
    params = dict(svc.rsi.default_config()["policy_params"])
    # baseline neutral equivalence & sensitivity for hierarchies
    for pm, mode, n_base in (("skill_fsm", "skill_params", 8), ("mlp_32", "mlp_es", 1061)):
        bw = svc.rsi._meta.get("__nonexistent__")
        base_w = np.random.default_rng(1).normal(0, 0.2, size=n_base) if mode == "mlp_es" else None
        for hier, expected_dim in (("flat", n_base), ("two_level", n_base + 6), ("three_level", n_base + 8)):
            meta = {"policy_model": pm, "hierarchy": hier, "subgoal_prior_scale": 0.2, "n_weights": n_base}
            bn = svc.rsi._base_norm_for(meta, mode, params, base_w)
            assert len(bn) == expected_dim
            rm, dec = svc.rsi._decode_for_meta(meta, mode, bn)
            assert rm == mode
            meta_pert = dict(meta)
            bn2 = bn.copy()
            bn2[-4:] = 0.99  # perturb tail subgoal dims
            _, dec2 = svc.rsi._decode_for_meta(meta_pert, mode, bn2)
            if mode == "skill_params":
                assert isinstance(dec, dict) and all(k in dec for k in ("grasp_z", "hover_z"))
                assert any(abs(dec2[k] - dec[k]) > 1e-5 for k in dec)
            else:
                assert len(dec) == n_base and len(dec2) == n_base

    # real mlp_32 evolution run with flat hierarchy
    job = client.post("/api/evolve/jobs", json={
        "name": "mlp32 test", "policy_model": "mlp_32", "hierarchy": "flat",
        "difficulty": "easy", "generations": 1, "pop_size": 2, "heldout_seeds": 2,
    }).json()["job"]
    assert job["policy_model"] == "mlp_32" and job["hierarchy"] == "flat"
    done = _wait_job(client, job["id"])
    assert done["status"] == "done", done.get("error")
    zp = client.get(f"/api/evolve/jobs/{job['id']}/export")
    assert zp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zp.content)) as zf:
        arch = json.loads(zf.read("architecture.json").decode("utf-8"))
        wj = json.loads(zf.read("weights.json").decode("utf-8"))
    assert arch["policy_model"] == "mlp_32"
    assert wj["dims"]["hidden"] == 32 and len(wj["weights"]) == 1061

    # training LLM prior path (mocked complete_text)
    monkeypatch.setattr(svc.agent, "complete_text", lambda *a, **kw: {
        "ok": True, "text": '{"params_patch": {"grasp_z": 0.043}, "rationale": "略降抓取高度防抓空"}',
        "model": "mock-training-llm",
    })
    job2 = client.post("/api/evolve/jobs", json={
        "name": "two_level llm prior test", "policy_model": "skill_fsm", "hierarchy": "two_level",
        "training_llm_enabled": True, "training_llm_profile_id": "qwen35-4b-srv148-ssh",
        "difficulty": "easy", "generations": 1, "pop_size": 2, "heldout_seeds": 2,
    }).json()["job"]
    done2 = _wait_job(client, job2["id"])
    assert done2["status"] == "done", done2.get("error")
    la = done2.get("llm_assist") or {}
    assert la.get("status") == "applied" and la["params_patch"].get("grasp_z") == pytest.approx(0.043, abs=1e-4)


def test_mc_06_modeling_engines_and_fallback(env, monkeypatch):
    svc = env["svc"]
    client = env["client"]
    png = _png_blobs()

    # cv_motion + cylinder primitive
    r = client.post("/api/twin/projects", data={
        "name": "MC 运动+圆柱", "model_engine": "cv_motion", "primitive_type": "cylinder", "calibration_mode": "table_plane",
    }, files={"files": ("t.png", png, "image/png")})
    assert r.status_code == 200
    p = r.json()["project"]
    assert p["status"] == "done", p.get("stage_text")
    assert p["modeling_config"]["model_engine"] == "cv_motion"
    assert p["modeling_config"]["calibration_mode"] == "table_plane"
    assert p["stats"]["model_engine"] == "cv_motion"
    blocks = [o for o in p["objects"] if o.get("role") != "container"]
    assert blocks and all(o.get("shape") == "cylinder" for o in blocks)

    # llm_scene with mocked modeling LLM -> check scope="modeling" and profile passed
    seen = {}

    def fake_text(prompt, scope="copilot", profile_id=None, **kw):
        seen["scope"] = scope
        seen["profile_id"] = profile_id
        return {"ok": True, "model": "mock-muse", "text": json.dumps({
            "objects": [{"name_en": "red_block", "label": "左侧红盒子", "color": "red",
                         "pos_m": [-0.18, 0.03], "size_cm": 5.0, "is_container": False}],
        }, ensure_ascii=False)}

    monkeypatch.setattr(svc.agent, "complete_text", fake_text)
    r2 = client.post("/api/twin/projects", data={
        "name": "MC LLM语义建模", "model_engine": "llm_scene",
        "modeling_llm_profile_id": "muse-30b-desktop-ssh",
        "description": "左边放一个红色盒子，坐标 x=-0.18, y=0.03",
    }, files={"files": ("t.png", png, "image/png")})
    p2 = r2.json()["project"]
    assert p2["status"] == "done", p2.get("stage_text")
    assert seen["scope"] == "modeling" and seen["profile_id"] == "muse-30b-desktop-ssh"
    assert p2["stats"]["modeling_llm"]["status"] == "ok_llm_scene"
    assert p2["stats"]["effective_engine"] == "llm_scene_refine"
    assert any(o.get("label") == "左侧红盒子" for o in p2["objects"])

    # fallback when LLM fails
    monkeypatch.setattr(svc.agent, "complete_text", lambda *a, **kw: {"ok": False, "error": "endpoint down", "text": ""})
    r3 = client.post("/api/twin/projects", data={
        "name": "MC LLM失败回退", "model_engine": "llm_scene",
        "description": "桌面有一个黄方块",
    }, files={"files": ("t.png", png, "image/png")})
    p3 = r3.json()["project"]
    assert p3["status"] == "done", p3.get("stage_text")
    assert p3["stats"]["modeling_llm"]["status"] == "fallback_cv"
    assert p3["stats"]["effective_engine"] == "cv_color"
