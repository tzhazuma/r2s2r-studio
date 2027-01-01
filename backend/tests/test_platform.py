# -*- coding: utf-8 -*-
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import cv2
import mujoco
import numpy as np
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.platform_api import register_platform  # noqa: E402

STATE: dict = {}


# --------------------------------------------------------------------- fakes
class _FakeChannel:
    def __init__(self, code=0):
        self._code = code

    def recv_exit_status(self):
        return self._code


class _FakeStdout:
    def __init__(self, data: bytes, code=0):
        self._data = data
        self.channel = _FakeChannel(code)

    def read(self):
        return self._data


class _FakeStderr:
    def __init__(self, data: bytes = b""):
        self._data = data

    def read(self):
        return self._data


class _FakeSFTPFile:
    def __init__(self, path, client):
        self.path = path
        self.client = client

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def write(self, data):
        self.client.ssh.uploaded[self.path] = bytes(data)
        return len(data)


class _FakeSFTP:
    def __init__(self, client):
        self.client = client

    def file(self, path, mode="r"):
        return _FakeSFTPFile(path, self.client)

    def close(self):
        pass


class _FakeClient:
    def __init__(self, ssh):
        self.ssh = ssh

    def open_sftp(self):
        return _FakeSFTP(self)

    def exec_command(self, cmd, timeout=None):
        self.ssh.commands.append(cmd)
        if "controller_runtime.py --dry-run" in cmd:
            canned = json.dumps({"ok": True, "mode": "dry_run", "steps": 20, "note": "fake remote dry-run"})
            return None, _FakeStdout(canned.encode("utf-8"), 0), _FakeStderr()
        if "__KILLED__" in cmd:
            return None, _FakeStdout(b"__KILLED__4242\n", 0), _FakeStderr()
        if "__UNAME__" in cmd:
            out = (
                "__UNAME__Linux fakehost 6.1.0 x86_64\n__PY__Python 3.11.4\n"
                "__SERIAL__/dev/ttyUSB0\n__DISK__204800\n"
            )
            return None, _FakeStdout(out.encode("utf-8"), 0), _FakeStderr()
        return None, _FakeStdout(b"ok\n", 0), _FakeStderr()

    def close(self):
        pass


class FakeSSH:
    def __init__(self):
        self.uploaded: dict = {}
        self.commands: list = []
        self.hosts: list = []

    def connect(self, host_id, timeout_s=None):
        self.hosts.append(host_id)
        return _FakeClient(self)


def _make_synthetic_table_png() -> bytes:
    img = np.full((480, 640, 3), (120, 122, 125), dtype=np.uint8)
    cv2.rectangle(img, (60, 60), (580, 430), (140, 142, 145), -1)
    cv2.rectangle(img, (170, 230), (225, 285), (0, 200, 255), -1)     # yellow block (BGR)
    cv2.rectangle(img, (170, 320), (220, 370), (220, 90, 25), -1)     # blue block
    cv2.rectangle(img, (430, 180), (545, 300), (240, 240, 240), -1)   # white basket
    ok, png = cv2.imencode(".png", img)
    assert ok
    return png.tobytes()


# ------------------------------------------------------------------- fixture
@pytest.fixture(scope="module")
def platform(tmp_path_factory):
    runtime_dir = tmp_path_factory.mktemp("r2s2r_platform_runtime")
    ssh = FakeSSH()
    app = FastAPI()
    register_platform(app, ssh, runtime_dir)
    # idempotency: second call must not duplicate routes
    register_platform(app, ssh, runtime_dir)
    with TestClient(app) as client:
        yield {"client": client, "ssh": ssh, "runtime": runtime_dir, "services": app.state.platform_services}


def _find_project(client, name):
    items = client.get("/api/twin/projects").json()["items"]
    for p in items:
        if p.get("name") == name:
            return p
    return None


def _wait_job(client, jid, timeout=120.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = client.get(f"/api/evolve/jobs/{jid}")
        assert r.status_code == 200, r.text
        last = r.json()["job"]
        if last["status"] in ("done", "stopped", "failed"):
            return last
        time.sleep(0.4)
    raise AssertionError(f"job {jid} 超时未完成: {last and last.get('status')}")


# --------------------------------------------------------------------- tests
def test_01_default_twin_and_preview(platform):
    client = platform["client"]
    r = client.get("/api/twin/projects")
    assert r.status_code == 200
    items = r.json()["items"]
    ids = [p["id"] for p in items]
    assert "default_lab_twin" in ids
    default = next(p for p in items if p["id"] == "default_lab_twin")
    assert default["status"] == "done"
    assert default["is_active"] is True
    names = [o["name"] for o in default["objects"]]
    assert "yellow_block" in names and "white_basket" in names
    assert default["bases"]["baseL"][0] == -0.5 and default["bases"]["baseR"][0] == 0.6
    assert default["table_size"] == [0.9, 0.7]

    active = client.get("/api/twin/active")
    assert active.status_code == 200
    body = active.json()
    assert body["active_id"] == "default_lab_twin"
    assert body["project"]["id"] == "default_lab_twin"

    persp = client.get("/api/twin/default_lab_twin/file/persp")
    assert persp.status_code == 200
    assert persp.headers["content-type"].startswith("image/jpeg")
    assert persp.content[:2] == b"\xff\xd8"
    assert len(persp.content) > 2000

    top = client.get("/api/twin/default_lab_twin/file/top")
    assert top.status_code == 200 and top.content[:2] == b"\xff\xd8"

    overlay = client.get("/api/twin/default_lab_twin/file/overlay")
    assert overlay.status_code == 200 and overlay.content[:2] == b"\xff\xd8"

    xml_resp = client.get("/api/twin/default_lab_twin/file/xml")
    assert xml_resp.status_code == 200
    assert 'meshdir="meshes"' in xml_resp.text
    xml_path = platform["services"].modeling.scene_xml_path("default_lab_twin")
    m = mujoco.MjModel.from_xml_path(str(xml_path))
    assert mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "yellow_block") >= 0
    assert mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "white_basket") >= 0

    usd = client.get("/api/twin/default_lab_twin/file/usd")
    assert usd.status_code == 200
    assert usd.text.startswith("#usda 1.0")
    assert "metersPerUnit = 1" in usd.text and 'upAxis = "Z"' in usd.text


def test_02_synthetic_image_modeling(platform, tmp_path):
    client = platform["client"]
    png = _make_synthetic_table_png()
    r = client.post(
        "/api/twin/projects",
        files=[("files", ("scene.png", png, "image/png"))],
        data={"name": "合成桌面建模", "description": "黄色方块蓝色方块白色篮子", "square_mm": "25"},
    )
    assert r.status_code == 200, r.text
    project = r.json()["project"]
    assert project["status"] == "done", project.get("stage_text")
    pid = project["id"]
    STATE["image_pid"] = pid
    names = {o["name"]: o for o in project["objects"]}
    assert "yellow_block" in names
    assert "blue_block" in names
    assert "white_basket" in names
    assert names["white_basket"]["role"] == "container"
    assert project["stats"]["frames"] == 1
    assert project["stats"]["calibrated"] is False
    assert project["stats"]["objects_found"] >= 2
    # fallback table-plane mapping: image centre = table origin (0.7 x 0.45 m span)
    yb = names["yellow_block"]
    expected_x = (197.5 - 320) * (0.70 / 640)
    expected_y = -(257.5 - 240) * (0.45 / 480)
    assert abs(yb["pos"][0] - expected_x) < 0.02, yb["pos"]
    assert abs(yb["pos"][1] - expected_y) < 0.02, yb["pos"]
    assert names["white_basket"]["pos"][0] > 0.1

    # previews
    for kind in ("persp", "top", "overlay"):
        fr = client.get(f"/api/twin/{pid}/file/{kind}")
        assert fr.status_code == 200, kind
        assert fr.headers["content-type"].startswith("image/jpeg")
        assert fr.content[:2] == b"\xff\xd8"
        assert len(fr.content) > 1500

    # download zip & real MuJoCo load
    dl = client.get(f"/api/twin/{pid}/download")
    assert dl.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(dl.content))
    names_in_zip = set(zf.namelist())
    for required in ("scene.xml", "scene.usda", "scene.json", "README.md"):
        assert required in names_in_zip, required
    mesh_entries = [n for n in names_in_zip if n.startswith("meshes/") and n.endswith(".STL")]
    assert len(mesh_entries) >= 10, mesh_entries
    # every mesh referenced by scene.xml must be inside the zip
    scene_xml_text = zf.read("scene.xml").decode("utf-8")
    assert 'meshdir="meshes"' in scene_xml_text
    for entry in mesh_entries:
        assert Path(entry).name in scene_xml_text
    usda_text = zf.read("scene.usda").decode("utf-8")
    assert usda_text.startswith("#usda 1.0")
    assert "metersPerUnit = 1" in usda_text
    assert 'upAxis = "Z"' in usda_text
    assert 'def Cube "yellow_block_geom"' in usda_text and "xformOp:translate" in usda_text

    extract_dir = tmp_path / "twin_zip"
    zf.extractall(extract_dir)
    m = mujoco.MjModel.from_xml_path(str(extract_dir / "scene.xml"))
    for body_name in ("yellow_block", "blue_block", "white_basket"):
        assert mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, body_name) >= 0, body_name
    assert mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "orange_block") < 0

    # select as active
    sel = client.post(f"/api/twin/{pid}/select")
    assert sel.status_code == 200
    assert sel.json() == {"ok": True, "active_id": pid}
    assert client.get("/api/twin/active").json()["active_id"] == pid


def test_03_modify_objects_and_text_modeling(platform, tmp_path):
    client = platform["client"]
    pid = STATE.get("image_pid")
    if pid is None:
        proj = _find_project(client, "合成桌面建模")
        assert proj is not None
        pid = proj["id"]
    r = client.post(f"/api/twin/{pid}/objects", json={
        "update": [{"name": "yellow_block", "pos": [-0.25, 0.05, 0.0257]}],
        "add": [{"name": "red_block", "pos": [-0.10, -0.08, 0.025], "size": [0.046, 0.046, 0.05], "rgba": [0.85, 0.15, 0.12, 1.0]}],
        "container_pos": [0.12, 0.02],
    })
    assert r.status_code == 200, r.text
    project = r.json()["project"]
    objs = {o["name"]: o for o in project["objects"]}
    assert objs["yellow_block"]["pos"] == pytest.approx([-0.25, 0.05, 0.0257])
    assert "red_block" in objs
    assert objs["red_block"]["pos"] == pytest.approx([-0.10, -0.08, 0.025])
    assert objs["white_basket"]["pos"][:2] == pytest.approx([0.12, 0.02])

    # XML actually rebuilt and reloadable with the new body
    xml_path = platform["services"].modeling.scene_xml_path(pid)
    m = mujoco.MjModel.from_xml_path(str(xml_path))
    rid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "red_block")
    assert rid >= 0
    yid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "yellow_block")
    assert m.body_pos[yid][0] == pytest.approx(-0.25, abs=1e-4)

    # previews re-rendered after edit
    persp = client.get(f"/api/twin/{pid}/file/persp")
    assert persp.status_code == 200 and persp.content[:2] == b"\xff\xd8"
    overlay = client.get(f"/api/twin/{pid}/file/overlay")
    assert overlay.status_code == 200 and overlay.content[:2] == b"\xff\xd8"

    # natural-language instruction via objects endpoint
    r2 = client.post(f"/api/twin/{pid}/objects", json={"instruction": "把黄块往左移 5cm"})
    assert r2.status_code == 200, r2.text
    yellow = next(o for o in r2.json()["project"]["objects"] if o["name"] == "yellow_block")
    assert yellow["pos"][0] == pytest.approx(-0.30, abs=1e-3)

    # text-only modeling (no files)
    r3 = client.post(
        "/api/twin/projects",
        data={"name": "文本描述建模", "description": "左边放一个红方块，右边放一个蓝盒子，中间放篮子"},
    )
    assert r3.status_code == 200, r3.text
    p3 = r3.json()["project"]
    assert p3["status"] == "done", p3.get("stage_text")
    STATE["text_pid"] = p3["id"]
    objs3 = {o["name"]: o for o in p3["objects"]}
    assert "red_block" in objs3 and "blue_box" in objs3
    assert "yellow_block" in objs3  # training anchor always kept
    assert "white_basket" in objs3
    assert objs3["red_block"]["pos"][0] < -0.1
    assert objs3["blue_box"]["pos"][0] > 0.1
    assert objs3["white_basket"]["pos"][:2] == pytest.approx([0.0, 0.0], abs=1e-6)
    persp3 = client.get(f"/api/twin/{p3['id']}/file/persp")
    assert persp3.status_code == 200 and persp3.content[:2] == b"\xff\xd8"
    # restore default active for later tests
    client.post("/api/twin/default_lab_twin/select")


def test_04_live_sim_state_and_frame(platform):
    client = platform["client"]
    r = client.get("/api/sim/live/state")
    assert r.status_code == 200
    st = r.json()
    for key in ("frame_seq", "mode", "camera", "job_id", "policy_label", "step", "episode", "live_sr",
                "best_heldout_sr", "baseline_sr", "tcp_pos", "block_pos", "basket_pos", "grip", "status_text"):
        assert key in st, key

    fr = client.get("/api/sim/frame.jpg")
    assert fr.status_code == 200, fr.text
    assert fr.headers["content-type"].startswith("image/jpeg")
    assert fr.content[:2] == b"\xff\xd8"
    assert len(fr.content) > 2000
    img = cv2.imdecode(np.frombuffer(fr.content, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None and img.shape[0] == 360 and img.shape[1] == 640

    cfg = client.post("/api/sim/live/config", json={"mode": "compare", "camera": "persp", "speed": 2.0})
    assert cfg.status_code == 200
    st2 = cfg.json()
    assert st2["mode"] == "compare" and st2["camera"] == "persp"
    # frame_seq advances and compare frame is 1280x360
    time.sleep(1.2)
    fr2 = client.get("/api/sim/frame.jpg")
    assert fr2.status_code == 200
    img2 = cv2.imdecode(np.frombuffer(fr2.content, np.uint8), cv2.IMREAD_COLOR)
    assert img2.shape == (360, 1280, 3), img2.shape
    st3 = client.get("/api/sim/live/state").json()
    assert st3["frame_seq"] > st["frame_seq"]
    assert st3["mode"] == "compare"

    cfg3 = client.post("/api/sim/live/config", json={"mode": "best", "camera": "topcam"})
    assert cfg3.status_code == 200
    assert cfg3.json()["camera"] == "topcam"
    client.post("/api/sim/live/config", json={"mode": "best", "camera": "persp", "speed": 1.0})


def test_05_evolution_small_budget(platform):
    client = platform["client"]
    r = client.post("/api/evolve/jobs", json={
        "name": "单元测试小预算进化",
        "generations": 2, "pop_size": 3, "heldout_seeds": 3, "mode": "skill_params",
    })
    assert r.status_code == 200, r.text
    job = r.json()["job"]
    jid = job["id"]
    STATE["evo_job"] = jid
    assert job["status"] in ("running", "done")
    assert job["generations"] == 2 and job["pop_size"] == 3

    done = _wait_job(client, jid, timeout=120.0)
    assert done["status"] == "done", done
    assert done["error"] is None
    assert len(done["history"]) >= 2
    assert "heldout_sr" in done["best"]
    assert "heldout_sr" in done["baseline"]
    assert done["best"]["heldout_sr"] >= 0.0
    assert done["current_gen"] == 2
    assert done["progress"] == 100.0
    assert done["best"]["params"]["grasp_z"] is not None
    assert len(done["best"]["params"]) == 8
    print(f"[evolution small] baseline={done['baseline']} best={done['best']}")
    STATE["evo_baseline_sr"] = done["baseline"]["heldout_sr"]
    STATE["evo_best_sr"] = done["best"]["heldout_sr"]

    # job list contains it (newest first)
    jobs = client.get("/api/evolve/jobs").json()["items"]
    assert any(j["id"] == jid for j in jobs)

    exp = client.get(f"/api/evolve/jobs/{jid}/export")
    assert exp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(exp.content))
    znames = set(zf.namelist())
    for required in ("policy_params.json", "evolution_history.json", "history.csv", "eval_report.json", "scene.xml", "README.md"):
        assert required in znames, required
    assert len([n for n in znames if n.startswith("meshes/") and n.endswith(".STL")]) >= 10
    pp = json.loads(zf.read("policy_params.json"))
    assert pp["mode"] == "skill_params" and "grasp_z" in pp["params"]
    report = json.loads(zf.read("eval_report.json"))
    assert "baseline" in report and "best" in report and "heldout_improvement" in report
    hist = json.loads(zf.read("evolution_history.json"))
    assert len(hist["history"]) >= 2
    assert b"gen,train_sr,heldout_sr" in zf.read("history.csv")

    # default-config roundtrip (partial merge)
    cfg0 = client.get("/api/evolve/default-config").json()["config"]
    assert cfg0["policy_params"]["grasp_z"] == 0.048
    put = client.put("/api/evolve/default-config", json={"difficulty": "medium", "policy_params": {"hover_z": 0.19}})
    assert put.status_code == 200
    assert put.json()["config"]["policy_params"]["hover_z"] == 0.19


def test_06_agent_tools_and_chat(platform, monkeypatch):
    client = platform["client"]
    svc = platform["services"]
    cfg_before = client.get("/api/evolve/default-config").json()["config"]
    g0 = cfg_before["policy_params"]["grasp_z"]

    # --- direct tool: delta modification
    res = svc.agent.execute_tool("modify_policy_model", {
        "target": "skill_policy",
        "params_patch": {"grasp_z_delta": -0.01},
        "explanation": "单元测试：降低抓取高度 1cm",
    })
    assert res["ok"] is True, res
    changes = {c["key"]: c for c in res["result"]["changes"]}
    assert "grasp_z" in changes
    assert changes["grasp_z"]["after"] == pytest.approx(round(g0 - 0.01, 6))
    assert res["result"]["job"] is None
    cfg_after = client.get("/api/evolve/default-config").json()["config"]
    assert cfg_after["policy_params"]["grasp_z"] == pytest.approx(round(g0 - 0.01, 6))
    assert "grasp_z" in res["summary"]

    # --- direct tool: start small training then stop (keeps suite fast)
    res2 = svc.agent.execute_tool("start_evolution_training", {
        "generations": 1, "pop_size": 2, "heldout_seeds": 2, "mode": "skill_params", "difficulty": "easy",
    })
    assert res2["ok"] is True, res2
    tiny_id = res2["result"]["job"]["id"]
    stop = client.post(f"/api/evolve/jobs/{tiny_id}/stop")
    assert stop.status_code == 200
    assert stop.json()["job"]["status"] in ("stopped", "done")

    # --- overview tool
    ov = svc.agent.execute_tool("get_platform_overview", {})
    assert ov["ok"] is True
    assert ov["result"]["active_twin"] == "default_lab_twin"
    assert "recent_jobs" in ov["result"] and "feedback_summary" in ov["result"]

    # --- modify twin scene through tool (instruction form)
    mt = svc.agent.execute_tool("modify_twin_scene", {
        "instruction": "把 yellow_block 放到 (-0.18, 0.03)", "project_id": "default_lab_twin",
    })
    assert mt["ok"] is True, mt
    yellow = next(o for o in mt["result"]["project"]["objects"] if o["name"] == "yellow_block")
    assert yellow["pos"][0] == pytest.approx(-0.18) and yellow["pos"][1] == pytest.approx(0.03)
    # restore template position
    svc.modeling.update_objects("default_lab_twin", {"update": [{"name": "yellow_block", "pos": [-0.2066, 0.0152, 0.0257]}]})

    # --- profiles API: memory-only key
    profs = client.get("/api/agent/profiles")
    assert profs.status_code == 200
    items = profs.json()["items"]
    ids = [p["id"] for p in items]
    assert "opencode-deepseek-flash" in ids and "local-openai" in ids and "custom-api" in ids
    for p in items:
        assert "api_key" not in p
    fake_key = "unit-test-fake-key-not-a-real-secret"
    putp = client.put("/api/agent/profiles/local-openai", json={"base_url": "http://127.0.0.1:18010/v1", "api_key": fake_key})
    assert putp.status_code == 200
    assert putp.json()["profile"]["has_key"] is True
    profiles_disk = (Path(platform["runtime"]) / "agent" / "profiles.json").read_text(encoding="utf-8")
    assert fake_key not in profiles_disk
    # second update without api_key keeps key in memory
    putp2 = client.put("/api/agent/profiles/local-openai", json={"model": "m"})
    assert putp2.json()["profile"]["has_key"] is True
    # test endpoint with mocked httpx
    calls = []

    class _FakeResp:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    active = {"list": [_FakeResp({"choices": [{"message": {"role": "assistant", "content": "pong"}}]})]}
    _orig_post = httpx.Client.post

    def fake_post(self, url, json=None, headers=None, **kwargs):
        u = str(url)
        if not (u.startswith("https://opencode.ai") or u.startswith("http://127.0.0.1:18010")):
            return _orig_post(self, url, json=json, headers=headers, **kwargs)
        calls.append({"url": u, "json": json, "headers": headers or {}})
        lst = active["list"]
        idx = min(len(calls) - 1, len(lst) - 1)
        return lst[idx]

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    t = client.post("/api/agent/test", json={"profile_id": "local-openai"})
    assert t.status_code == 200
    tb = t.json()
    assert tb["ok"] is True and tb["reply_preview"] == "pong" and "latency_ms" in tb

    # --- chat with native tool_calls loop
    g_before_chat = client.get("/api/evolve/default-config").json()["config"]["policy_params"]["grasp_z"]
    calls.clear()
    active["list"] = [
        _FakeResp({"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": "modify_policy_model",
                         "arguments": json.dumps({"target": "skill_policy",
                                                  "params_patch": {"grasp_z_delta": -0.01},
                                                  "explanation": "按用户要求降低抓取高度 1cm"})},
        }]}}]}),
        _FakeResp({"choices": [{"message": {"role": "assistant", "content": "已将 grasp_z 降低 0.01 米并更新默认配置。"}}]}),
    ]
    chat = client.post("/api/agent/chat", json={"message": "把抓取高度降低 1 厘米", "profile_id": "opencode-deepseek-flash"})
    assert chat.status_code == 200, chat.text
    body = chat.json()
    assert body["reply"] and "grasp_z" in body["reply"]
    assert body["session_id"].startswith("sess_")
    assert len(body["tool_calls"]) == 1
    tc = body["tool_calls"][0]
    assert tc["name"] == "modify_policy_model" and tc["ok"] is True
    assert "grasp_z" in tc["result_summary"]
    snap = body["snapshot"]
    assert set(["active_twin", "running_jobs", "best_job_sr"]).issubset(snap.keys())
    # two LLM round trips: first with native tools schema, second after tool result
    assert len(calls) == 2
    assert "tools" in calls[0]["json"] and calls[0]["json"]["tool_choice"] == "auto"
    assert calls[0]["json"]["messages"][0]["role"] == "system"
    assert calls[1]["json"]["messages"][-1]["role"] == "tool"
    g_after_chat = client.get("/api/evolve/default-config").json()["config"]["policy_params"]["grasp_z"]
    assert g_after_chat == pytest.approx(round(g_before_chat - 0.01, 6))

    # --- JSON-block fallback protocol when endpoint rejects tools (HTTP 400)
    calls.clear()
    active["list"] = [
        _FakeResp({"error": "tools not supported"}, status_code=422),
        _FakeResp({"choices": [{"message": {"role": "assistant", "content": "```json\n{\"tool\": \"get_training_status\", \"args\": {}}\n```"}}]}),
        _FakeResp({"choices": [{"message": {"role": "assistant", "content": "当前训练任务状态已查询。"}}]}),
    ]
    chat2 = client.post("/api/agent/chat", json={"message": "看下最新训练状态", "profile_id": "local-openai"})
    assert chat2.status_code == 200, chat2.text
    b2 = chat2.json()
    assert b2["tool_calls"] and b2["tool_calls"][0]["name"] == "get_training_status"
    assert b2["tool_calls"][0]["ok"] is True
    assert b2["reply"]
    # retry without tools happened: second round request has no tools
    assert all("tools" not in c["json"] for c in calls[1:])

    # restore grasp_z to original default for later tests
    client.put("/api/evolve/default-config", json={"policy_params": {"grasp_z": g0}})


def test_07_deploy_package_dry_run_and_feedback(platform, tmp_path):
    client = platform["client"]
    ssh: FakeSSH = platform["ssh"]

    r = client.post("/api/deploy/packages", json={})
    assert r.status_code == 200, r.text
    pkg = r.json()["package"]
    STATE["pkg_id"] = pkg["id"]
    assert pkg["id"].startswith("pkg_")
    assert pkg["robot_type"] == "dual_piper"
    assert pkg["control_hz"] == 20 and pkg["force_limit_n"] == 19.0
    assert pkg["safety_harness"] is True and pkg["status"] == "ready"
    assert pkg["download_url"] == f"/api/deploy/packages/{pkg['id']}/download"

    dl = client.get(pkg["download_url"])
    assert dl.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(dl.content))
    znames = set(zf.namelist())
    for required in ("controller_runtime.py", "policy_params.json", "safety_config.json",
                     "scene_layout.json", "collect_feedback.py", "deploy_remote.sh", "README.md"):
        assert required in znames, required
    extract = tmp_path / "deploy_pkg"
    zf.extractall(extract)
    assert (extract / "controller_runtime.py").exists()
    layout = json.loads((extract / "scene_layout.json").read_text(encoding="utf-8"))
    assert any(o["name"] == "yellow_block" for o in layout["objects"])
    safety = json.loads((extract / "safety_config.json").read_text(encoding="utf-8"))
    assert safety["force_limit_n"] == 19.0 and safety["safety_harness"] is True

    # run controller_runtime.py locally: default is dry-run, exit code 0
    proc = subprocess.run(
        [sys.executable, "controller_runtime.py", "--dry-run"],
        cwd=str(extract), capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    out_line = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()][-1]
    summary = json.loads(out_line)
    assert summary["ok"] is True
    assert summary["mode"] == "dry_run"
    assert summary["steps"] == 20 and len(summary["actions"]) == 20
    assert summary["safety"]["violations"] == 0
    assert summary["actions"][0]["safety_ok"] is True
    assert len(summary["actions"][0]["target_xyz"]) == 3
    assert summary["control_hz"] == 20
    # default without flags must also be dry-run
    proc_default = subprocess.run([sys.executable, "controller_runtime.py"], cwd=str(extract),
                                  capture_output=True, text=True, timeout=60)
    assert proc_default.returncode == 0
    assert json.loads(proc_default.stdout.strip().splitlines()[-1])["mode"] == "dry_run"

    # collect_feedback.py standalone
    fb_proc = subprocess.run(
        [sys.executable, "collect_feedback.py", "--success", "false", "--failure-reason", "grasp_fail", "--notes", "本地测试"],
        cwd=str(extract), capture_output=True, text=True, timeout=30,
    )
    assert fb_proc.returncode == 0
    fb_json = json.loads(fb_proc.stdout.strip().splitlines()[-1])
    assert fb_json["success"] is False and fb_json["failure_reason"] == "grasp_fail"

    # dispatch safety gate: confirm!=true -> 400 with exact detail
    bad = client.post("/api/deploy/dispatch", json={"package_id": pkg["id"], "host_id": "fake-host"})
    assert bad.status_code == 400
    assert bad.json()["detail"] == "安全门禁：需显式 confirm=true"
    bad2 = client.post("/api/deploy/dispatch", json={"package_id": pkg["id"], "host_id": "fake-host", "confirm": False})
    assert bad2.status_code == 400
    assert not ssh.commands  # nothing was sent to the "host"

    # dispatch with confirm=true is forced to dry_run
    ssh.commands.clear()
    ok = client.post("/api/deploy/dispatch", json={
        "package_id": pkg["id"], "host_id": "fake-host", "confirm": True, "mode": "execute",
    })
    assert ok.status_code == 200, ok.text
    ob = ok.json()
    assert ob["ok"] is True and ob["mode"] == "dry_run"
    assert "dry_run" in ob["output_tail"]
    assert any("controller_runtime.py --dry-run" in c for c in ssh.commands)
    assert ssh.uploaded, "package zip should be uploaded via SFTP"
    up_key = next(iter(ssh.uploaded))
    assert up_key.startswith("/tmp/r2s2r_deploy_") and up_key.endswith(".zip")
    assert zipfile.ZipFile(io.BytesIO(ssh.uploaded[up_key])).namelist()

    # preflight read-only
    pf = client.post("/api/deploy/preflight", json={"package_id": pkg["id"], "host_id": "fake-host"})
    assert pf.status_code == 200
    pfb = pf.json()
    assert pfb["ok"] is True
    assert "/dev/ttyUSB0" in pfb["report"]["serial_devices"]
    assert "Python" in pfb["report"]["python_version"]
    assert "fakehost" in pfb["report"]["uname"]

    # stop remote
    st = client.post("/api/deploy/stop", json={"host_id": "fake-host"})
    assert st.status_code == 200
    assert st.json()["ok"] is True and st.json()["killed"] == [4242]

    # feedback JSON + summary
    fb = client.post("/api/deploy/feedback", json={
        "success": False, "failure_reason": "grasp_fail", "notes": "真机第3次抓取打滑",
        "records": [
            {"success": False, "failure_reason": "grasp_fail"},
            {"success": False, "failure_reason": "grasp_fail"},
            {"success": True},
        ],
    })
    assert fb.status_code == 200, fb.text
    fbb = fb.json()
    assert fbb["item"]["failure_reason"] == "grasp_fail"
    assert fbb["item"]["records_count"] == 3
    assert fbb["summary"]["total"] >= 1
    assert fbb["summary"]["top_failure"] == "grasp_fail"

    # feedback multipart JSONL upload
    jsonl = b'{"success": false, "failure_reason": "miss_basket"}\n{"success": true}\n'
    fb2 = client.post("/api/deploy/feedback", files=[("file", ("records.jsonl", jsonl, "application/json"))], data={"notes": "批量上传"})
    assert fb2.status_code == 200, fb2.text
    assert fb2.json()["item"]["source"].startswith("upload:")
    assert fb2.json()["item"]["records_count"] == 2
    assert fb2.json()["item"]["failure_reason"] == "miss_basket"

    listing = client.get("/api/deploy/feedback")
    assert listing.status_code == 200
    lb = listing.json()
    assert len(lb["items"]) >= 2 and lb["summary"]["total"] >= 4
    assert lb["summary"]["top_failure"] == "grasp_fail"

    # reoptimize: creates a real RSI job from feedback
    ro = client.post("/api/deploy/reoptimize", json={"generations": 2, "pop_size": 2, "generations_note": "测试反馈再优化"})
    assert ro.status_code == 200, ro.text
    rob = ro.json()
    assert rob["job"]["id"].startswith("evo_")
    assert rob["job"]["status"] in ("running", "done", "stopped")
    assert rob["job"]["generations"] == 2 and rob["job"]["pop_size"] == 2
    assert rob["feedback_summary"]["top_failure"] == "grasp_fail"
    assert len(rob["adjustment_notes"]) >= 1
    joined = " ".join(rob["adjustment_notes"])
    assert "grasp_fail" in joined and "grasp_z" in joined
    jobs = client.get("/api/evolve/jobs").json()["items"]
    assert any(j["id"] == rob["job"]["id"] for j in jobs)
    STOP = client.post(f"/api/evolve/jobs/{rob['job']['id']}/stop")
    assert STOP.status_code == 200 and STOP.json()["job"]["status"] in ("stopped", "done")

    # packages listing
    pk = client.get("/api/deploy/packages").json()["items"]
    assert any(p["id"] == pkg["id"] for p in pk)
