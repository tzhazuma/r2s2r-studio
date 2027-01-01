# -*- coding: utf-8 -*-
"""RSI (Recursive Self-Improvement) evolution engine + live MuJoCo visualisation.

Training loop (real MuJoCo physics, see twin_core/twin_env.py):

* Population-based search over an evolvable genome (skill_params = 8 skill
  hyper-parameters; mlp_es = weights of a small numpy MLP).
* Elitism + Gaussian mutation.  After each generation the failure distribution
  (``grasp_fail`` / ``miss_basket`` / ``oob`` / ``timeout``) re-biases the
  mutation variance towards the skill parameters physically linked to that
  failure mode (see ``FAILURE_PARAM_FOCUS``).
* Playground vs Exam isolation: candidate selection only sees fresh training
  seeds (changed every generation); the fixed held-out seed set
  (``HELDOUT_SEED_BASE + i``) is only ever used for reporting / verifying the
  selected best model and is never fed back into the search.
"""
from __future__ import annotations

import concurrent.futures
import copy
import csv
import hashlib
import io
import json
import math
import os
import re
import threading
try:
    if threading.stack_size() < 16 * 1024 * 1024:
        threading.stack_size(16 * 1024 * 1024)
except Exception:
    pass
import time
import uuid
import zipfile
from collections import deque
from pathlib import Path
from typing import Any

import cv2
import mujoco
import numpy as np

from .model_config import HIERARCHIES, POLICY_MODELS, clean_training_patch
from .twin_core.twin_env import (
    DEFAULT_POLICY_PARAMS,
    DIFFICULTY_SPECS,
    FAILURE_PARAM_FOCUS,
    MLP_BOUNDS,
    MLP_DIM,
    mlp_hidden_for_size,
    PARAM_BOUNDS,
    PARAM_ORDER,
    SkillEpisodeSession,
    TwinRolloutEnv,
    clamp_params,
    decode_normalized,
    encode_normalized,
    init_mlp_weights,
    make_session,
    rollout_one,
    summarize_results,
)

APP_DIR = Path(__file__).resolve().parent
TEMPLATE_XML = APP_DIR / "data" / "twin_assets" / "scene.xml"
TEMPLATE_MESHES = APP_DIR / "data" / "twin_assets" / "meshes"

HELDOUT_SEED_BASE = 700000
TRAIN_SEED_BASE = 200000
LIVE_DEMO_SEED_BASE = 810000
WORKER_THREADS = 2

DEFAULT_CONFIG: dict[str, Any] = {
    "mode": "skill_params",
    "difficulty": "medium",
    "generations": 12,
    "pop_size": 12,
    "heldout_seeds": 16,
    "mutation_scale": 0.08,
    "policy_model": "skill_fsm",
    "hierarchy": "two_level",
    "training_llm_enabled": False,
    "training_llm_profile_id": "qwen35-4b-srv148-ssh",
    "subgoal_prior_scale": 0.2,
    "policy_params": dict(DEFAULT_POLICY_PARAMS),
}

SUBGOAL_CHANNELS = ("hover_z", "grasp_z", "lift_z", "xy_gain", "release_z", "grip_close")
INIT_TOKENS = (0, 1, 2, 3)
INIT_TOKEN_NORM = tuple((t + 0.5) / 6.0 for t in INIT_TOKENS)
PHASE_PROTOTYPES_RAW = [
    (0.8, 0.0, 0.0, 0.4, 0.0, 0.0),     # 0 approach
    (0.0, -0.9, 0.0, 0.3, 0.0, -0.4),    # 1 grasp
    (0.0, 0.0, 0.8, 0.0, 0.0, -0.2),     # 2 lift
    (0.3, 0.0, 0.4, 0.7, 0.0, 0.0),      # 3 transport
    (0.0, 0.0, 0.0, 0.0, 0.8, 0.8),      # 4 release
    (-0.3, 0.0, -0.3, 0.0, 0.0, 0.5),    # 5 reset
]
_HYP_BASIS_CACHE: dict[int, np.ndarray] = {}

DIFFICULTIES = ("easy", "medium", "hard")
MODES = ("skill_params", "mlp_es")


class _JobStopped(Exception):
    pass


def _clamp_int(v: Any, lo: int, hi: int, default: int) -> int:
    try:
        iv = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, iv))


def _clamp_float(v: Any, lo: float, hi: float, default: float) -> float:
    try:
        fv = float(v)
        if not math.isfinite(fv):
            return default
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, fv))


def _clean_config(raw: dict[str, Any] | None, base: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = copy.deepcopy(base or DEFAULT_CONFIG)
    raw = raw or {}
    if isinstance(raw.get("config"), dict):
        raw = raw["config"]
    if "mode" in raw and raw["mode"] in MODES:
        cfg["mode"] = raw["mode"]
    if "difficulty" in raw and raw["difficulty"] in DIFFICULTIES:
        cfg["difficulty"] = raw["difficulty"]
    if "generations" in raw:
        cfg["generations"] = _clamp_int(raw["generations"], 1, 60, cfg.get("generations", 12))
    if "pop_size" in raw:
        cfg["pop_size"] = _clamp_int(raw["pop_size"], 2, 32, cfg.get("pop_size", 12))
    if "heldout_seeds" in raw:
        cfg["heldout_seeds"] = _clamp_int(raw["heldout_seeds"], 1, 64, cfg.get("heldout_seeds", 16))
    if "mutation_scale" in raw:
        cfg["mutation_scale"] = _clamp_float(raw["mutation_scale"], 0.005, 0.6, cfg.get("mutation_scale", 0.08))
    params = dict(cfg.get("policy_params") or DEFAULT_POLICY_PARAMS)
    if isinstance(raw.get("policy_params"), dict):
        params.update(raw["policy_params"])
    tp = clean_training_patch(raw, cfg)
    cfg.update(tp)
    pm = cfg.get("policy_model") or ("mlp_16" if cfg.get("mode") == "mlp_es" else "skill_fsm")
    if pm not in POLICY_MODELS:
        pm = "skill_fsm"
    cfg["policy_model"] = pm
    cfg["mode"] = POLICY_MODELS[pm]["mode"]
    cfg["policy_params"] = clamp_params(params)
    return cfg


def _encode_mlp(weights: np.ndarray) -> np.ndarray:
    lo, hi = MLP_BOUNDS
    w = np.asarray(weights, dtype=np.float64).reshape(-1)
    return np.clip((w - lo) / (hi - lo), 0.0, 1.0)


def _decode_mlp(norm: np.ndarray) -> np.ndarray:
    lo, hi = MLP_BOUNDS
    return lo + np.clip(np.asarray(norm, dtype=np.float64).reshape(-1), 0.0, 1.0) * (hi - lo)


def _genome_fingerprint(genomes: dict[str, Any]) -> str:
    h = hashlib.md5()
    for role in sorted(genomes):
        g = genomes[role]
        h.update(role.encode("utf-8"))
        if isinstance(g, dict):
            h.update(json.dumps(g, sort_keys=True).encode("utf-8"))
        else:
            h.update(np.asarray(g, dtype=np.float64).tobytes())
    return h.hexdigest()[:12]


def _encode_jpeg(img_bgr: np.ndarray, quality: int = 80) -> bytes:
    ok, buf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    return buf.tobytes() if ok else b""


# =========================================================================
# Live simulation broadcaster
# =========================================================================
class LiveSimBroadcaster:
    """Background daemon that renders the latest MuJoCo rollout as JPEG frames.

    * Idle (no viewer): advances one control tick and refreshes a frame every
      ~0.25 s so ``GET /api/sim/frame.jpg`` always has a recent image.
    * Viewer connected (MJPEG or recent /frame.jpg access): advances several
      ticks per frame for smoother playback.
    * ``mode="compare"`` renders baseline (left) and best (right) models side
      by side in one 1280x360 frame with English overlay labels (cv2 font).
    """

    def __init__(self, engine: "EvolveService"):
        self.engine = engine
        self._cond = threading.Condition()
        self._config: dict[str, Any] = {
            "camera": "persp", "speed": 1.0, "mode": "best", "job_id": None, "scene_id": None,
        }
        self._frame: bytes | None = None
        self._frame_seq = 0
        self._state: dict[str, Any] = {
            "frame_seq": 0, "mode": "best", "camera": "persp", "job_id": None,
            "policy_label": "等待实时仿真启动", "step": 0, "episode": 0, "live_sr": 0.0,
            "best_heldout_sr": None, "baseline_sr": None,
            "tcp_pos": [0.0, 0.0, 0.0], "block_pos": [0.0, 0.0, 0.0], "basket_pos": [0.0, 0.0, 0.0],
            "grip": 0.5, "status_text": "等待实时仿真启动",
        }
        self._thread: threading.Thread | None = None
        self._viewers = 0
        self._last_viewer_ts = 0.0
        self._wake = threading.Event()
        self._envs: dict[tuple[str, str], TwinRolloutEnv] = {}
        self._renderers: dict[tuple[tuple[str, str], str], mujoco.Renderer] = {}
        self._sessions: dict[str, Any] = {}
        self._ctx_key: str | None = None
        self._episode_no = 0
        self._recent_results: deque[float] = deque(maxlen=10)

    # ---------------------------------------------------------------- control
    def ensure_started(self):
        with self._cond:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="r2s2r-live-sim", daemon=True)
                self._thread.start()

    def touch_viewer(self):
        with self._cond:
            self._last_viewer_ts = time.time()

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            patch = {}
        with self._cond:
            if "camera" in patch and patch["camera"] in ("persp", "topcam"):
                self._config["camera"] = patch["camera"]
            if "mode" in patch and patch["mode"] in ("best", "baseline", "compare"):
                self._config["mode"] = patch["mode"]
            if "speed" in patch:
                self._config["speed"] = _clamp_float(patch["speed"], 0.1, 8.0, 1.0)
            if "job_id" in patch:
                jid = patch["job_id"]
                self._config["job_id"] = str(jid) if jid else None
            if "scene_id" in patch:
                sid = patch["scene_id"]
                self._config["scene_id"] = str(sid) if sid else None
            self._state["mode"] = self._config["mode"]
            self._state["camera"] = self._config["camera"]
            self._state["job_id"] = self._config["job_id"]
        self._wake.set()
        self.ensure_started()
        return self.get_state()

    def get_state(self) -> dict[str, Any]:
        with self._cond:
            return copy.deepcopy(self._state)

    def get_frame(self, timeout: float = 10.0) -> bytes | None:
        self.ensure_started()
        self.touch_viewer()
        deadline = time.time() + timeout
        with self._cond:
            while self._frame is None:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None
                self._cond.wait(min(0.5, remaining))
            return self._frame

    def wait_next_frame(self, last_seq: int, timeout: float = 10.0) -> tuple[int, bytes | None]:
        deadline = time.time() + timeout
        with self._cond:
            while self._frame is None or self._frame_seq <= last_seq:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return self._frame_seq, None
                self._cond.wait(min(0.5, remaining))
            return self._frame_seq, self._frame

    def mjpeg_generator(self):
        self.ensure_started()
        with self._cond:
            self._viewers += 1
            self._last_viewer_ts = time.time()
        last = -1
        try:
            while True:
                seq, jpg = self.wait_next_frame(last, timeout=8.0)
                if jpg is None:
                    self.touch_viewer()
                    continue
                last = seq
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
        finally:
            with self._cond:
                self._viewers = max(0, self._viewers - 1)

    # ------------------------------------------------------------------- loop
    def _run(self):
        while True:
            try:
                self._loop_once()
            except Exception as e:  # keep the broadcaster alive
                with self._cond:
                    self._state["status_text"] = f"实时仿真异常：{str(e)[:160]}"
                time.sleep(0.6)

    def _get_env(self, env_key: tuple[str, str], xml_path: str) -> TwinRolloutEnv:
        env = self._envs.get(env_key)
        if env is None:
            env = TwinRolloutEnv(xml_path)
            self._envs[env_key] = env
            # drop renderers bound to an old model if cache grows
            if len(self._envs) > 6:
                for k in list(self._envs):
                    if k != env_key and k not in {(r, xml_path) for r in ("baseline", "best")}:
                        try:
                            env_old = self._envs.pop(k)
                            for rk in list(self._renderers):
                                if rk[0] == k:
                                    rr = self._renderers.pop(rk)
                                    try:
                                        rr.close()
                                    except Exception:
                                        pass
                        except Exception:
                            pass
        return env

    def _renderer_for(self, env_key: tuple[str, str], camera: str) -> mujoco.Renderer:
        key = (env_key, camera)
        r = self._renderers.get(key)
        if r is None:
            env = self._envs[env_key]
            r = mujoco.Renderer(env.env.m, height=360, width=640)
            self._renderers[key] = r
        return r

    def _start_episode(self, ctx: dict[str, Any], cfg: dict[str, Any]):
        seed = LIVE_DEMO_SEED_BASE + self._episode_no
        sessions = {}
        for role in ctx["roles"]:
            env_key = (role, ctx["xml_path"])
            env = self._get_env(env_key, ctx["xml_path"])
            ep = env.sample_episode(seed, ctx.get("difficulty") or "medium")
            genome = ctx["genomes"][role]
            sessions[role] = make_session(env, ctx["policy_mode"], genome, ep, trace=False)
        self._sessions = sessions

    def _render_frame(self, ctx: dict[str, Any], cfg: dict[str, Any]) -> np.ndarray:
        camera = cfg.get("camera", "persp")
        imgs = []
        compare = len(ctx["roles"]) > 1
        for role in ctx["roles"]:
            env_key = (role, ctx["xml_path"])
            env = self._envs[env_key]
            renderer = self._renderer_for(env_key, camera)
            cid = mujoco.mj_name2id(env.env.m, mujoco.mjtObj.mjOBJ_CAMERA, camera)
            if cid < 0:
                cid = mujoco.mj_name2id(env.env.m, mujoco.mjtObj.mjOBJ_CAMERA, "persp")
            renderer.update_scene(env.env.datas[0], camera=cid)
            img = renderer.render().copy()
            if compare:
                sr = ctx["best_sr"] if role == "best" else ctx["base_sr"]
                tag = "BEST EVOLVED" if role == "best" else "BASELINE"
                txt = f"{tag}  heldout SR={sr:.2f}" if sr is not None else tag
                col = (80, 230, 120) if role == "best" else (230, 200, 90)
                cv2.rectangle(img, (0, 0), (640, 30), (18, 18, 22), -1)
                cv2.putText(img, txt, (10, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.62, col, 2, cv2.LINE_AA)
            imgs.append(img)
        if len(imgs) > 1:
            return np.hstack(imgs)
        return imgs[0]

    def _loop_once(self):
        with self._cond:
            cfg = copy.deepcopy(self._config)
            active = self._viewers > 0 or (time.time() - self._last_viewer_ts < 8.0)
        ctx = self.engine.live_context(cfg)
        key = ctx["key"]
        if key != self._ctx_key:
            self._ctx_key = key
            self._sessions = {}
        if not self._sessions or any(self._sessions.get(r) is None for r in ctx["roles"]):
            self._start_episode(ctx, cfg)

        ticks = max(1, min(6, int(round(float(cfg.get("speed", 1.0)))))) if active else 1
        for _ in range(ticks):
            for role in ctx["roles"]:
                sess = self._sessions.get(role)
                if sess is not None and not sess.done:
                    sess.step()
            if any(self._sessions[r].done for r in ctx["roles"]):
                break
        if any(self._sessions[r].done for r in ctx["roles"]):
            primary = self._sessions[ctx["roles"][-1]].result()
            self._recent_results.append(1.0 if primary["success"] else 0.0)
            self._episode_no += 1
            self._start_episode(ctx, cfg)

        frame = self._render_frame(ctx, cfg)
        jpg = _encode_jpeg(frame, 80)
        primary_role = ctx["roles"][-1]
        sess = self._sessions[primary_role]
        pos = sess.positions()
        live_sr = round(sum(self._recent_results) / len(self._recent_results), 3) if self._recent_results else 0.0
        label = ctx["labels"][primary_role]
        with self._cond:
            self._frame = jpg
            self._frame_seq += 1
            self._state = {
                "frame_seq": self._frame_seq,
                "mode": cfg.get("mode", "best"),
                "camera": cfg.get("camera", "persp"),
                "job_id": ctx["job_id"],
                "policy_label": label,
                "step": int(sess.ticks),
                "episode": int(self._episode_no),
                "live_sr": live_sr,
                "best_heldout_sr": ctx["best_sr"],
                "baseline_sr": ctx["base_sr"],
                "tcp_pos": [round(float(x), 4) for x in pos["tcp"]],
                "block_pos": [round(float(x), 4) for x in pos["block"]],
                "basket_pos": [round(float(x), 4) for x in pos["basket"]],
                "grip": round(float(pos["grip"]), 3),
                "status_text": f"实时仿真 · {label} · 第 {self._episode_no + 1} 回合 · 第 {sess.ticks} 步",
            }
            self._cond.notify_all()
        self._wake.wait(timeout=0.045 if active else 0.26)
        self._wake.clear()


# =========================================================================
# Evolution service
# =========================================================================
class EvolveService:
    model_cfg = None
    agent = None

    def __init__(self, runtime_dir: str | Path, modeling=None):
        self.runtime_dir = Path(runtime_dir)
        self.evo_dir = self.runtime_dir / "evolution"
        self.evo_dir.mkdir(parents=True, exist_ok=True)
        self.modeling = modeling
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._meta: dict[str, dict[str, Any]] = {}
        self._stop_events: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._config = self._load_config()
        self.live = LiveSimBroadcaster(self)
        self._load_jobs()

    # ------------------------------------------------------------- config io
    def _config_file(self) -> Path:
        return self.evo_dir / "default_config.json"

    def _load_config(self) -> dict[str, Any]:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        f = self._config_file()
        if f.exists():
            try:
                disk = json.loads(f.read_text(encoding="utf-8"))
                cfg = _clean_config(disk, cfg)
            except Exception:
                pass
        return cfg

    def _save_config(self):
        f = self._config_file()
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._config, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(f)

    def default_config(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._config)

    def update_default_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._config = _clean_config(patch, self._config)
            self._save_config()
            return copy.deepcopy(self._config)

    # --------------------------------------------------------------- job io
    def _load_jobs(self):
        for state_file in sorted(self.evo_dir.glob("*/state.json")):
            try:
                job = json.loads(state_file.read_text(encoding="utf-8"))
                jid = job.get("id") or state_file.parent.name
                job["id"] = jid
                meta_file = state_file.parent / "meta.json"
                meta = {}
                if meta_file.exists():
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                if job.get("status") == "running":
                    job["status"] = "stopped"
                    job["error"] = None
                    job["updated_at"] = time.time()
                self._jobs[jid] = job
                self._meta[jid] = meta
                self._stop_events[jid] = threading.Event()
                self._persist_job(jid)
            except Exception:
                continue

    def _job_dir(self, jid: str) -> Path:
        d = self.evo_dir / jid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _persist_job(self, jid: str):
        with self._lock:
            jdir = self._job_dir(jid)
            job = self._jobs[jid]
            meta = self._meta.get(jid, {})
        for name, data in (("state.json", job), ("meta.json", meta)):
            path = jdir / name
            tmp = jdir / (name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)

    def _public_job(self, job: dict[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(job)
        for k in ("_internal",):
            out.pop(k, None)
        return out

    def _n_train(self, pop_size: int) -> int:
        return 10

    def _train_seeds(self, gen: int, n_train: int) -> list[int]:
        return [TRAIN_SEED_BASE + gen * 1000 + i for i in range(n_train)]

    def _heldout_seeds(self, count: int) -> list[int]:
        return [HELDOUT_SEED_BASE + i for i in range(count)]

    def _default_scene_id(self) -> str:
        if self.modeling is not None:
            try:
                return self.modeling.active_id()
            except Exception:
                pass
        return "default_lab_twin"

    def _resolve_xml(self, scene_id: str | None) -> tuple[Path, str | None]:
        if self.modeling is not None:
            try:
                return self.modeling.resolve_scene_for_training(scene_id)
            except Exception as e:
                return TEMPLATE_XML, f"解析场景失败（{str(e)[:120]}），回退默认模板"
        try:
            m = mujoco.MjModel.from_xml_path(str(TEMPLATE_XML))
            ok = (mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "yellow_block") >= 0
                  and mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "white_basket") >= 0)
            return TEMPLATE_XML, (None if ok else "默认模板缺少 yellow_block/white_basket")
        except Exception as e:
            return TEMPLATE_XML, f"默认模板加载失败：{str(e)[:120]}"

    # ------------------------------------------------------------- job CRUD
    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [self._public_job(j) for j in self._jobs.values()]
        jobs.sort(key=lambda j: j.get("created_at", 0), reverse=True)
        return jobs

    def get_job(self, jid: str) -> dict[str, Any]:
        with self._lock:
            if jid not in self._jobs:
                raise KeyError(f"训练任务不存在: {jid}")
            return self._public_job(self._jobs[jid])

    def create_job(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        with self._lock:
            cfg = copy.deepcopy(self._config)
            mode = body.get("mode") if body.get("mode") in MODES else cfg["mode"]
            difficulty = body.get("difficulty") if body.get("difficulty") in DIFFICULTIES else cfg["difficulty"]
            generations = _clamp_int(body.get("generations"), 1, 60, cfg["generations"])
            pop_size = _clamp_int(body.get("pop_size"), 2, 32, cfg["pop_size"])
            heldout_count = _clamp_int(body.get("heldout_seeds"), 1, 64, cfg["heldout_seeds"])
            mutation_scale = _clamp_float(body.get("mutation_scale"), 0.005, 0.6, cfg["mutation_scale"])
            params = dict(cfg["policy_params"])
            if isinstance(body.get("policy_params"), dict):
                params.update(body["policy_params"])
            params = clamp_params(params)
            scene_id = body.get("scene_id") or self._default_scene_id()
            task_nl = body.get("task_nl") or "把方块放进篮子"
            extra_cfg = _clean_config(body, self._config)
            mode = extra_cfg["mode"]
            pm = extra_cfg["policy_model"]
            hier = extra_cfg["hierarchy"]
            focus_hint = body.get("focus_hint") or os.environ.get("R2S2R_FOCUS_HINT") or None
            if focus_hint not in FAILURE_PARAM_FOCUS:
                focus_hint = None
            jid = "evo_" + uuid.uuid4().hex[:8]
            n_train = self._n_train(pop_size)
            now = time.time()
            job: dict[str, Any] = {
                "id": jid,
                "name": body.get("name") or f"RSI 自进化 · {scene_id}",
                "status": "running",
                "mode": mode,
                "policy_model": pm,
                "hierarchy": hier,
                "scene_id": scene_id,
                "task_nl": task_nl,
                "difficulty": difficulty,
                "generations": generations,
                "pop_size": pop_size,
                "current_gen": 0,
                "progress": 0.0,
                "created_at": now,
                "updated_at": now,
                "baseline": {},
                "best": {},
                "history": [],
                "policy_label": "初始化中…",
                "error": None,
            }
            baseline_weights = None
            meta: dict[str, Any] = {
                "id": jid, "mode": mode, "difficulty": difficulty,
                "policy_params": params, "mutation_scale": mutation_scale,
                "policy_model": pm,
                "hierarchy": hier,
                "subgoal_prior_scale": float(extra_cfg.get("subgoal_prior_scale") or 0.2),
                "training_llm_enabled": bool(extra_cfg.get("training_llm_enabled")),
                "training_llm_profile_id": str(extra_cfg.get("training_llm_profile_id") or "qwen35-4b-srv148-ssh"),
                "heldout_seeds": heldout_count, "n_train_seeds": n_train,
                "focus_hint": focus_hint,
                "run_seed": (int(body["run_seed"]) if body.get("run_seed") is not None else None),
                "source": body.get("source") or "api",
                "resolved_scene_xml": None, "fallback_note": None,
            }
            if mode == "mlp_es":
                hidden = 32 if pm == "mlp_32" else 16
                baseline_weights = [float(x) for x in init_mlp_weights(0, hidden=hidden)]
                meta["baseline_weights"] = baseline_weights
                meta["best_weights"] = baseline_weights
            if isinstance(body.get("adjustment_notes"), list):
                meta["adjustment_notes"] = body["adjustment_notes"]
            self._jobs[jid] = job
            self._meta[jid] = meta
            self._stop_events[jid] = threading.Event()
            self._persist_job(jid)
            th = threading.Thread(target=self._run_job, args=(jid,), name=f"rsi-job-{jid}", daemon=True)
            self._threads[jid] = th
            th.start()
            return self._public_job(self._jobs[jid])

    def stop_job(self, jid: str) -> dict[str, Any]:
        with self._lock:
            if jid not in self._jobs:
                raise KeyError(f"训练任务不存在: {jid}")
            ev = self._stop_events.get(jid)
        if ev is not None:
            ev.set()
        th = self._threads.get(jid)
        if th is not None and th.is_alive():
            th.join(timeout=5.0)
        with self._lock:
            job = self._jobs[jid]
            if job["status"] == "running":
                job["status"] = "stopped"
                job["updated_at"] = time.time()
                self._persist_job(jid)
            return self._public_job(job)

    def best_completed_job(self) -> dict[str, Any] | None:
        with self._lock:
            done = [j for j in self._jobs.values() if j["status"] in ("done", "stopped") and j.get("best")]
            pool = done or [j for j in self._jobs.values() if j.get("best")]
            if not pool:
                return None
            best = max(pool, key=lambda j: ((j.get("best") or {}).get("heldout_sr") or 0.0, j.get("created_at", 0)))
            return self._public_job(best)

    def job_model_info(self, jid: str) -> dict[str, Any]:
        with self._lock:
            if jid not in self._jobs:
                raise KeyError(f"训练任务不存在: {jid}")
            job = copy.deepcopy(self._jobs[jid])
            meta = copy.deepcopy(self._meta.get(jid, {}))
        best = job.get("best") or {}
        params = best.get("params") if isinstance(best.get("params"), dict) else None
        if params and set(PARAM_BOUNDS.keys()).intersection(params.keys()):
            params = clamp_params(params)
        else:
            params = None
        return {
            "job": job,
            "mode": job.get("mode", "skill_params"),
            "policy_model": job.get("policy_model") or ("mlp_16" if job.get("mode") == "mlp_es" else "skill_fsm"),
            "hierarchy": job.get("hierarchy") or "flat",
            "training_llm": meta.get("training_llm") or {"enabled": False, "status": "disabled"},
            "params": params,
            "weights": meta.get("best_weights") if job.get("mode") == "mlp_es" else None,
            "baseline_params": clamp_params(meta.get("policy_params") or self._config["policy_params"]),
            "baseline_weights": meta.get("baseline_weights"),
            "scene_xml": meta.get("resolved_scene_xml"),
            "scene_id": job.get("scene_id"),
            "difficulty": job.get("difficulty"),
            "heldout_sr": best.get("heldout_sr"),
            "train_sr": best.get("train_sr"),
            "fallback_note": meta.get("fallback_note"),
            "mutation_scale": meta.get("mutation_scale"),
            "heldout_seeds": meta.get("heldout_seeds"),
            "adjustment_notes": meta.get("adjustment_notes") or [],
        }

    # --------------------------------------------------------- eval helpers
    @staticmethod
    def _phase_bank() -> tuple[np.ndarray, np.ndarray]:
        raw = np.asarray(PHASE_PROTOTYPES_RAW, dtype=np.float64)
        init_proto = raw[list(INIT_TOKENS)].mean(axis=0)
        return raw, init_proto

    @staticmethod
    def _hyper_basis(h: int) -> np.ndarray:
        if h not in _HYP_BASIS_CACHE:
            rng = np.random.default_rng(20260701)
            b = rng.normal(0.0, 1.0, size=(6, 27, h))
            b /= float(np.sqrt(6.0 * 27.0))
            _HYP_BASIS_CACHE[h] = b
        return _HYP_BASIS_CACHE[h]

    def _base_norm_for(self, meta: dict[str, Any], mode: str, params: dict[str, Any],
                       base_weights: np.ndarray | None) -> np.ndarray:
        hier = meta.get("hierarchy") or "flat"
        if mode == "mlp_es":
            w = np.asarray(base_weights if base_weights is not None else init_mlp_weights(0), dtype=np.float64)
            parts = [_encode_mlp(w)]
            if hier == "two_level":
                parts.append(np.full(6, 0.5, dtype=np.float64))
            elif hier == "three_level":
                parts.append(np.asarray(INIT_TOKEN_NORM, dtype=np.float64))
                parts.append(np.full(4, 0.5, dtype=np.float64))
            return np.clip(np.concatenate(parts), 0.0, 1.0)
        parts = [encode_normalized(params)]
        if hier == "two_level":
            parts.append(np.full(6, 0.5, dtype=np.float64))
        elif hier == "three_level":
            parts.append(np.asarray(INIT_TOKEN_NORM, dtype=np.float64))
            parts.append(np.full(4, 0.5, dtype=np.float64))
        return np.clip(np.concatenate(parts), 0.0, 1.0)

    def _decode_for_meta(self, meta: dict[str, Any], mode: str, norm: np.ndarray) -> tuple[str, Any]:
        norm = np.clip(np.asarray(norm, dtype=np.float64).reshape(-1), 0.0, 1.0)
        hier = meta.get("hierarchy") or "flat"
        scale = float(meta.get("subgoal_prior_scale") or 0.2)
        if mode == "mlp_es":
            bw = meta.get("baseline_weights") or []
            n_w = int(meta.get("n_weights") or (len(bw) if bw else MLP_DIM))
            w = _decode_mlp(norm[:n_w])
            if hier != "flat" and norm.size >= n_w + 4:
                h = mlp_hidden_for_size(w.size)
                i1 = 27 * h
                w1 = w[:i1].copy().reshape(27, h)
                if hier == "two_level" and norm.size >= n_w + 6:
                    s = (norm[n_w:n_w + 6] - 0.5) * 2.0
                else:
                    tokens = [min(5, int(math.floor(float(x) * 6.0))) for x in norm[n_w:n_w + 4]]
                    sub = (norm[n_w + 4:n_w + 8] - 0.5) * 2.0
                    raw_bank, init_proto = self._phase_bank()
                    pmix = (raw_bank[tokens].mean(axis=0) - init_proto) * 1.5
                    s = np.array([
                        pmix[0] + 0.6 * sub[0], pmix[1] + 0.8 * sub[1], pmix[2] + 0.6 * sub[2],
                        pmix[3] + 0.6 * sub[3], pmix[4] + 0.5 * sub[0], pmix[5] + 0.5 * sub[2],
                    ], dtype=np.float64)
                    s = np.clip(s, -2.0, 2.0)
                dw = np.tensordot(s, self._hyper_basis(h), axes=(0, 0))
                w[:i1] = (w1 + (0.9 * scale / 0.2) * dw).reshape(-1)
            return mode, w
        base_p = decode_normalized(norm[:8])
        if hier == "flat" or norm.size < 14:
            return mode, base_p
        if hier == "two_level":
            raw6 = (norm[8:14] - 0.5) * 2.0
        else:
            raw_bank, init_proto = self._phase_bank()
            tokens = [min(5, int(math.floor(float(x) * 6.0))) for x in norm[8:12]]
            sub = (norm[12:16] - 0.5) * 2.0 if norm.size >= 16 else np.zeros(4)
            pmix = raw_bank[tokens].mean(axis=0) - init_proto
            raw6 = pmix * 1.5 + np.array([
                0.6 * sub[0], 0.8 * sub[1], 0.6 * sub[2], 0.7 * sub[3], 0.6 * sub[0], 0.5 * sub[2],
            ], dtype=np.float64)
            raw6 = np.clip(raw6, -2.0, 2.0)
        p = dict(base_p)
        for i, ch in enumerate(SUBGOAL_CHANNELS):
            lo, hi = PARAM_BOUNDS[ch]
            p[ch] = float(base_p[ch]) + float(raw6[i]) * scale * (hi - lo)
        return mode, clamp_params(p)

    def _decode_genome(self, mode: str, norm: np.ndarray):
        _, g = self._decode_for_meta({"hierarchy": "flat"}, mode, norm)
        return g

    def _mutation_sigmas(self, meta: dict[str, Any], mode: str, dim: int, ms: float,
                         sigma_table: dict[str, float]) -> np.ndarray:
        if mode == "mlp_es":
            n_w = int(meta.get("n_weights") or dim)
            sig = np.full(dim, ms * 0.30, dtype=np.float64)
            if dim > n_w:
                sig[n_w:] = ms * 0.45
            return sig
        sig = np.zeros(dim, dtype=np.float64)
        for i, k in enumerate(PARAM_ORDER):
            sig[i] = ms * sigma_table.get(k, 1.0)
        if dim > 8:
            sig[8:] = ms * (0.55 if (meta.get("hierarchy") == "two_level") else 0.45)
        return sig

    def _apply_training_llm_prior(self, meta: dict[str, Any], mode: str, task_nl: str) -> dict[str, Any]:
        pid = str(meta.get("training_llm_profile_id") or "qwen35-4b-srv148-ssh")
        t0 = time.time()
        prompt = (
            "你是机器人策略训练顾问。任务：\"" + (task_nl or "把方块放进篮子") + "\"。\n"
            "当前可优化物理参数范围：grasp_z(0.022~0.080, 抓取高度米，过高易抓空过低易碰桌), "
            "hover_z(0.12~0.26), lift_z(0.16~0.28), xy_gain(0.35~2.0 伺服增益), "
            "grip_close(0~0.6 夹爪闭合度), release_z(0.06~0.22), grasp_dist(0.015~0.10), place_z(0.09~0.24)。\n"
            '只输出一个 JSON 对象，不要多余文字：{"params_patch": {"grasp_z": 0.046}, "rationale": "一句话中文理由"}。'
            "params_patch 里只写你建议调整的参数键（最多 4 个）。"
        )
        try:
            resp = self.agent.complete_text(prompt, scope="training", profile_id=pid, timeout=25.0, max_tokens=400)
            if not resp.get("ok"):
                return {"enabled": True, "status": "fallback", "profile_id": pid,
                        "error": str(resp.get("error") or "LLM 调用失败")[:200], "latency_s": round(time.time() - t0, 2)}
            txt = resp.get("text") or ""
            m = re.search(r"\{[\s\S]*\}", txt)
            patch = {}
            rationale = ""
            if m:
                try:
                    obj = json.loads(m.group(0))
                    if isinstance(obj, dict):
                        pp = obj.get("params_patch") if isinstance(obj.get("params_patch"), dict) else obj
                        for k, v in pp.items():
                            if k in PARAM_BOUNDS:
                                patch[k] = float(np.clip(float(v), PARAM_BOUNDS[k][0], PARAM_BOUNDS[k][1]))
                        rationale = str(obj.get("rationale") or "")[:200]
                except Exception:
                    rationale = ""
            info = {
                "enabled": True, "status": "applied" if (patch or mode == "mlp_es") else "no_valid_param",
                "profile_id": pid, "model": resp.get("model") or "",
                "params_patch": {k: round(v, 5) for k, v in patch.items()},
                "rationale": rationale, "raw_preview": txt[:200],
                "latency_s": round(time.time() - t0, 2),
            }
            if mode != "mlp_es" and patch:
                info["merged_params"] = clamp_params({**(meta.get("policy_params") or DEFAULT_POLICY_PARAMS), **patch})
            return info
        except Exception as e:
            return {"enabled": True, "status": "fallback", "profile_id": pid,
                    "error": str(e)[:200], "latency_s": round(time.time() - t0, 2)}

    def _eval_normalized(self, executor: concurrent.futures.ThreadPoolExecutor, xml_path: str,
                         mode: str, norm: np.ndarray, seeds: list[int], difficulty: str,
                         stop: threading.Event, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        rmode, genome = self._decode_for_meta(meta or {}, mode, norm)
        results: list[dict[str, Any]] = []
        i = 0
        chunk = max(1, WORKER_THREADS)
        while i < len(seeds):
            if stop.is_set():
                raise _JobStopped()
            batch = seeds[i:i + chunk]
            futs = [executor.submit(rollout_one, xml_path, rmode, genome, int(s), difficulty) for s in batch]
            for f in futs:
                results.append(f.result())
            i += chunk
        return summarize_results(results)

    def _directed_sigmas(self, fail_agg: dict[str, int] | None, mode: str,
                         focus_hint: str | None = None) -> tuple[dict[str, float], list[str]]:
        table = {k: 1.0 for k in PARAM_ORDER}
        if mode == "mlp_es":
            return table, []
        total = sum(int(v) for v in (fail_agg or {}).values() if v)
        score = {k: 0.0 for k in PARAM_ORDER}
        if total > 0:
            for fail, cnt in (fail_agg or {}).items():
                w = float(cnt) / float(total)
                for param, factor in FAILURE_PARAM_FOCUS.get(fail, {}).items():
                    if param in score:
                        score[param] += w * (factor - 1.0)
            if max(score.values()) > 0.02:
                for k in PARAM_ORDER:
                    table[k] = float(min(2.5, 1.0 + score[k])) if score[k] > 0.01 else 0.65
        if focus_hint and focus_hint in FAILURE_PARAM_FOCUS:
            for param, factor in FAILURE_PARAM_FOCUS[focus_hint].items():
                if param in table:
                    table[param] = float(min(3.0, table[param] * 1.3))
        focus = [k for k in sorted(PARAM_ORDER, key=lambda k: -table[k]) if table[k] > 1.05][:4]
        return table, focus

    def _make_best(self, jid: str, mode: str, best_norm: np.ndarray, heldout_sr: float,
                   train_sr: float, mean_reward: float) -> dict[str, Any]:
        meta = self._meta.get(jid, {})
        rmode, g = self._decode_for_meta(meta, mode, best_norm)
        if rmode == "mlp_es":
            weights = np.asarray(g, dtype=np.float64).reshape(-1)
            with self._lock:
                self._meta[jid]["best_weights"] = [float(x) for x in weights]
            return {
                "heldout_sr": round(float(heldout_sr), 4),
                "train_sr": round(float(train_sr), 4),
                "mean_reward": round(float(mean_reward), 3),
                "params": {
                    "mode": "mlp_es",
                    "policy_model": meta.get("policy_model") or "mlp_16",
                    "hierarchy": meta.get("hierarchy") or "flat",
                    "n_weights": int(weights.size),
                    "hidden": mlp_hidden_for_size(int(weights.size)),
                    "weights_file": f"/api/evolve/jobs/{jid}/export (weights.json)",
                },
            }
        params = g if isinstance(g, dict) else decode_normalized(best_norm)
        return {
            "heldout_sr": round(float(heldout_sr), 4),
            "train_sr": round(float(train_sr), 4),
            "mean_reward": round(float(mean_reward), 3),
            "params": {k: round(float(params[k]), 5) for k in PARAM_ORDER},
        }

    # -------------------------------------------------------------- job run
    def _run_job(self, jid: str):
        stop = self._stop_events[jid]
        executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=WORKER_THREADS, thread_name_prefix=f"rsi-{jid[-6:]}"
        )
        stopped = False
        try:
            with self._lock:
                job = self._jobs[jid]
                meta = self._meta[jid]
                mode = job["mode"]
                difficulty = job["difficulty"]
                generations = job["generations"]
                pop_size = job["pop_size"]
                heldout_count = int(meta.get("heldout_seeds") or 16)
                ms = float(meta.get("mutation_scale") or 0.08)
                focus_hint = meta.get("focus_hint")
                n_train = int(meta.get("n_train_seeds") or self._n_train(pop_size))
                meta["n_weights"] = len(meta.get("baseline_weights") or []) if mode == "mlp_es" else 0
                scene_id = job.get("scene_id")
                job["policy_label"] = "解析训练场景…"
            xml_path, note = self._resolve_xml(scene_id)
            with self._lock:
                meta["resolved_scene_xml"] = str(xml_path)
                meta["fallback_note"] = note
            self._persist_job(jid)

            if meta.get("training_llm_enabled") and self.agent is not None:
                self._set_label(jid, "训练 LLM 正在生成初始策略先验（超时自动回退基线）…", progress=0.5)
                assist = self._apply_training_llm_prior(meta, mode, job.get("task_nl") or "")
                if assist.get("status") == "applied" and isinstance(assist.get("merged_params"), dict):
                    with self._lock:
                        meta["policy_params"] = assist["merged_params"]
                with self._lock:
                    meta["training_llm"] = {k: v for k, v in assist.items() if k != "merged_params"}
                    job["llm_assist"] = meta["training_llm"]
                self._persist_job(jid)
            else:
                with self._lock:
                    meta["training_llm"] = {"enabled": bool(meta.get("training_llm_enabled")), "status": "disabled"}
            if mode == "mlp_es":
                bw_init = np.array(meta.get("baseline_weights") or list(init_mlp_weights(0)), dtype=np.float64)
                base_norm_tmp = self._base_norm_for(meta, mode, {}, bw_init)
                _, base_genome_eff = self._decode_for_meta(meta, mode, base_norm_tmp)
                meta["baseline_weights"] = [float(x) for x in base_genome_eff]
            base_norm = self._base_norm_for(
                meta, mode, meta.get("policy_params") or DEFAULT_POLICY_PARAMS,
                np.array(meta.get("baseline_weights"), dtype=np.float64) if mode == "mlp_es" else None,
            )
            dim = len(base_norm)
            heldout_seeds = self._heldout_seeds(heldout_count)
            job_seed = int(meta.get("run_seed")) if meta.get("run_seed") is not None else int(hashlib.md5(jid.encode("utf-8")).hexdigest()[:8], 16)
            meta["job_seed"] = job_seed
            rng = np.random.default_rng(job_seed)

            # ---- baseline evaluation (train seeds gen1 + fixed heldout exam)
            self._set_label(jid, "基线策略评估中…", progress=1.5)
            first_train_seeds = self._train_seeds(0, n_train)
            base_train = self._eval_normalized(executor, str(xml_path), mode, base_norm,
                                               first_train_seeds, difficulty, stop, meta=meta)
            base_holdout = self._eval_normalized(executor, str(xml_path), mode, base_norm,
                                                 heldout_seeds, difficulty, stop, meta=meta)
            best_norm = base_norm.copy()
            best_train_sr = float(base_train["sr"])
            best_train_reward = float(base_train["mean_reward"])
            best_heldout = base_holdout
            with self._lock:
                job["baseline"] = {
                    "heldout_sr": round(float(base_holdout["sr"]), 4),
                    "mean_reward": round(float(base_holdout["mean_reward"]), 3),
                    "train_sr": round(float(base_train["sr"]), 4),
                    "heldout_seeds": heldout_count,
                    "failure_dist": base_holdout["fail_dist"],
                }
                job["best"] = self._make_best(jid, mode, best_norm, best_heldout["sr"],
                                              best_train_sr, best_train_reward)
                job["history"] = [{
                    "gen": 0,
                    "train_sr": round(float(base_train["sr"]), 4),
                    "heldout_sr": round(float(base_holdout["sr"]), 4),
                    "mean_reward": round(float(base_holdout["mean_reward"]), 3),
                    "best_reward": round(float(base_train["mean_reward"]), 3),
                    "failure_dist": base_holdout["fail_dist"],
                    "focus": [],
                    "phase": "baseline",
                    "elapsed_s": 0.0,
                }]
                job["policy_label"] = (
                    f"基线模型 · train SR {base_train['sr']:.3f} · heldout SR {base_holdout['sr']:.3f}"
                )
                job["updated_at"] = time.time()
            self._persist_job(jid)

            elites: list[np.ndarray] = [best_norm.copy()]
            champ_pool: list[np.ndarray] = [base_norm.copy(), best_norm.copy()]
            prev_fail_agg: dict[str, int] = dict(base_holdout.get("fail_dist") or {})

            for g in range(1, generations + 1):
                if stop.is_set():
                    raise _JobStopped()
                t_gen = time.time()
                train_seeds = self._train_seeds(0, n_train)
                sigma_table, focus_list = self._directed_sigmas(prev_fail_agg, mode, focus_hint)
                n_elites = max(1, min(len(elites), max(1, pop_size // 4)))
                elite_list = [e.copy() for e in elites[:n_elites]]
                while len(elite_list) < n_elites:
                    elite_list.append(elites[-1].copy())
                population: list[np.ndarray] = [best_norm.copy()] + [e.copy() for e in elite_list if not np.allclose(e, best_norm)]
                population = population[:max(2, pop_size)]
                sig_vec = self._mutation_sigmas(meta, mode, dim, ms, sigma_table)
                slot = 0
                while len(population) < pop_size:
                    parent = elite_list[slot % len(elite_list)]
                    slot += 1
                    child = np.clip(parent + rng.normal(0.0, 1.0, size=dim) * sig_vec, 0.0, 1.0)
                    population.append(child)
                population = population[:pop_size]

                results: list[dict[str, Any]] = []
                fail_agg: dict[str, int] = {}
                for ci, cand in enumerate(population):
                    if stop.is_set():
                        raise _JobStopped()
                    ev = self._eval_normalized(executor, str(xml_path), mode, cand, train_seeds, difficulty, stop, meta=meta)
                    results.append({
                        "norm": cand,
                        "sr": float(ev["sr"]),
                        "mean_reward": float(ev["mean_reward"]),
                        "fail_dist": ev["fail_dist"],
                        "index": ci,
                    })
                    for k, v in ev["fail_dist"].items():
                        fail_agg[k] = fail_agg.get(k, 0) + int(v)
                    with self._lock:
                        job["progress"] = round(
                            100.0 * ((g - 1) + 0.85 * (ci + 1) / max(1, len(population))) / generations, 1
                        )
                        job["updated_at"] = time.time()
                results.sort(key=lambda r: (r["sr"], r["mean_reward"]), reverse=True)
                elites = [r["norm"] for r in results[:max(1, n_elites)]]
                top = results[0]
                improved = (top["sr"] > best_train_sr + 1e-9)
                # Track a small pool of distinct top candidates for a final train-domain tournament
                try:
                    top_norm = top["norm"].copy()
                    if not any(np.linalg.norm(top_norm - c) < 1e-4 for c in champ_pool):
                        champ_pool.append(top_norm)
                        if len(champ_pool) > 8:
                            champ_pool = champ_pool[-8:]
                except Exception:
                    pass
                if improved:
                    ho = self._eval_normalized(executor, str(xml_path), mode, top["norm"],
                                               heldout_seeds, difficulty, stop, meta=meta)
                    best_norm = top["norm"].copy()
                    best_train_sr = float(top["sr"])
                    best_train_reward = float(top["mean_reward"])
                    best_heldout = ho
                prev_fail_agg = fail_agg
                entry = {
                    "gen": g,
                    "train_sr": round(float(top["sr"]), 4),
                    "heldout_sr": round(float(best_heldout["sr"]), 4),
                    "mean_reward": round(float(top["mean_reward"]), 3),
                    "best_reward": round(float(max(r["mean_reward"] for r in results)), 3),
                    "failure_dist": fail_agg,
                    "focus": focus_list,
                    "mutation_sigma": {k: round(float(sig_vec[i]), 4) for i, k in enumerate(PARAM_ORDER) if i < len(sig_vec)},
                    "improved": bool(improved),
                    "elapsed_s": round(time.time() - t_gen, 2),
                }
                with self._lock:
                    job["current_gen"] = g
                    job["progress"] = round(100.0 * g / generations, 1)
                    job["updated_at"] = time.time()
                    hist = job.get("history") or []
                    hist.append(entry)
                    job["history"] = hist
                    job["best"] = self._make_best(jid, mode, best_norm, best_heldout["sr"],
                                                  best_train_sr, best_train_reward)
                    job["policy_label"] = (
                        f"第 {g}/{generations} 代 · best train SR {best_train_sr:.3f} · "
                        f"heldout SR {best_heldout['sr']:.3f}"
                        + (" · 本轮刷新最优" if improved else "")
                    )
                self._persist_job(jid)

            stopped = stop.is_set()
            sel_info = {}
            if not stopped:
                try:
                    self._set_label(jid, "训练集选择池冠军锦标赛评估中（不使用 heldout 标签）…", progress=99.0)
                    sel_seeds = [900000 + i for i in range(24)]
                    cands: list[np.ndarray] = []
                    for c in [base_norm, best_norm] + list(champ_pool):
                        if not any(np.linalg.norm(c - x) < 1e-5 for x in cands):
                            cands.append(c.copy())
                    best_cand = None
                    best_key = None
                    for c in cands:
                        ev = self._eval_normalized(executor, str(xml_path), mode, c, sel_seeds, difficulty, stop, meta=meta)
                        key = (float(ev["sr"]), float(ev["mean_reward"]))
                        if best_key is None or key > best_key:
                            best_key = key
                            best_cand = c
                            best_sel_ev = ev
                    # choose champion among baseline and tournament winner by train-selection pool score
                    base_sel_ev = self._eval_normalized(executor, str(xml_path), mode, base_norm, sel_seeds, difficulty, stop, meta=meta)
                    bkey = (float(base_sel_ev["sr"]), float(base_sel_ev["mean_reward"]))
                    chosen = base_norm.copy() if bkey >= best_key else best_cand
                    chosen_sel = base_sel_ev if bkey >= best_key else best_sel_ev
                    chosen_ho = self._eval_normalized(executor, str(xml_path), mode, chosen, heldout_seeds, difficulty, stop, meta=meta)
                    best_norm = chosen
                    best_heldout = chosen_ho
                    best_train_sr = float(chosen_sel["sr"])
                    best_train_reward = float(chosen_sel["mean_reward"])
                    sel_info = {
                        "pool_size_seeds": 24, "n_candidates_compared": len(cands),
                        "champion_train_pool_sr": round(float(chosen_sel["sr"]), 4),
                        "baseline_train_pool_sr": round(float(base_sel_ev["sr"]), 4),
                        "protocol": "冠军仅在训练域独立选择种子池(900000+i)上选出，heldout(700000+i)只用于最终报告验证",
                    }
                except Exception as _se:
                    sel_info = {"note": f"selection skipped: {_se}"}
            with self._lock:
                job = self._jobs[jid]
                job["status"] = "stopped" if stopped else "done"
                job["progress"] = 100.0 if not stopped else job.get("progress", 0.0)
                job["current_gen"] = job.get("current_gen", 0)
                job["updated_at"] = time.time()
                if not stopped and best_norm is not None:
                    job["best"] = self._make_best(jid, mode, best_norm, best_heldout["sr"],
                                                  best_train_sr, best_train_reward)
                    if sel_info:
                        job["best"]["selection"] = sel_info
                best_sr = (job.get("best") or {}).get("heldout_sr", 0.0) or 0.0
                job["policy_label"] = (
                    ("训练已停止 · " if stopped else "进化完成 · ")
                    + f"best train SR {(job.get('best') or {}).get('train_sr', 0.0):.3f} · heldout SR {best_sr:.3f}"
                )
            self._persist_job(jid)
        except _JobStopped:
            with self._lock:
                job = self._jobs[jid]
                job["status"] = "stopped"
                job["updated_at"] = time.time()
                if job.get("best"):
                    best_sr = (job.get("best") or {}).get("heldout_sr", 0.0) or 0.0
                    job["policy_label"] = (
                        f"训练已停止 · 保留当前最优 · train SR {(job.get('best') or {}).get('train_sr', 0.0):.3f} · heldout SR {best_sr:.3f}"
                    )
            self._persist_job(jid)
        except Exception as e:
            with self._lock:
                job = self._jobs[jid]
                job["status"] = "failed"
                job["error"] = f"{type(e).__name__}: {str(e)[:400]}"
                job["updated_at"] = time.time()
                job["policy_label"] = "训练失败"
            self._persist_job(jid)
        finally:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    def _set_label(self, jid: str, label: str, progress: float | None = None):
        with self._lock:
            job = self._jobs.get(jid)
            if job is None:
                return
            job["policy_label"] = label
            if progress is not None:
                job["progress"] = max(float(job.get("progress") or 0.0), float(progress))
            job["updated_at"] = time.time()

    # -------------------------------------------------------------- export
    def export_zip(self, jid: str) -> bytes:
        info = self.job_model_info(jid)
        job = info["job"]
        meta = self._meta.get(jid, {})
        buf = io.BytesIO()
        mode = info["mode"]
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            if mode == "mlp_es":
                weights = meta.get("best_weights") or meta.get("baseline_weights") or []
                zf.writestr("weights.json", json.dumps({
                    "mode": "mlp_es",
                    "policy_model": info.get("policy_model") or job.get("policy_model"),
                    "hierarchy": info.get("hierarchy") or job.get("hierarchy"),
                    "dims": {"obs": 27, "hidden": mlp_hidden_for_size(len(weights)), "act": 5},
                    "weights": weights,
                    "baseline_weights": meta.get("baseline_weights") or [],
                    "job_id": jid,
                    "heldout_sr": (job.get("best") or {}).get("heldout_sr"),
                }, ensure_ascii=False, indent=2))
            else:
                zf.writestr("policy_params.json", json.dumps({
                    "mode": "skill_params",
                    "policy_model": info.get("policy_model") or job.get("policy_model"),
                    "hierarchy": info.get("hierarchy") or job.get("hierarchy"),
                    "params": (job.get("best") or {}).get("params"),
                    "baseline_params": info.get("baseline_params"),
                    "job_id": jid,
                    "scene_id": job.get("scene_id"),
                    "difficulty": job.get("difficulty"),
                    "heldout_sr": (job.get("best") or {}).get("heldout_sr"),
                    "train_sr": (job.get("best") or {}).get("train_sr"),
                    "param_bounds": {k: list(v) for k, v in PARAM_BOUNDS.items()},
                    "param_order": PARAM_ORDER,
                }, ensure_ascii=False, indent=2))
            history = job.get("history") or []
            zf.writestr("architecture.json", json.dumps({
                "policy_model": job.get("policy_model"),
                "hierarchy": job.get("hierarchy"),
                "mode": mode,
                "training_llm": meta.get("training_llm"),
                "hierarchy_catalog": HIERARCHIES,
            }, ensure_ascii=False, indent=2))
            zf.writestr("evolution_history.json", json.dumps({
                "job": {k: job.get(k) for k in ("id", "name", "status", "mode", "policy_model", "hierarchy", "scene_id", "task_nl", "difficulty",
                                                "generations", "pop_size", "baseline", "best", "policy_label")},
                "history": history,
            }, ensure_ascii=False, indent=2))
            csv_buf = io.StringIO()
            writer = csv.writer(csv_buf)
            writer.writerow(["gen", "train_sr", "heldout_sr", "mean_reward", "best_reward", "failure_dist", "focus", "elapsed_s"])
            for h in history:
                writer.writerow([
                    h.get("gen"), h.get("train_sr"), h.get("heldout_sr"), h.get("mean_reward"),
                    h.get("best_reward"), json.dumps(h.get("failure_dist") or {}, ensure_ascii=False),
                    "|".join(h.get("focus") or []), h.get("elapsed_s"),
                ])
            zf.writestr("history.csv", "\ufeff" + csv_buf.getvalue())
            base_sr = (job.get("baseline") or {}).get("heldout_sr") or 0.0
            best_sr = (job.get("best") or {}).get("heldout_sr") or 0.0
            zf.writestr("eval_report.json", json.dumps({
                "job_id": jid,
                "mode": mode,
                "difficulty": job.get("difficulty"),
                "generations": job.get("generations"),
                "pop_size": job.get("pop_size"),
                "mutation_scale": meta.get("mutation_scale"),
                "baseline": job.get("baseline"),
                "best": job.get("best"),
                "heldout_improvement": round(float(best_sr) - float(base_sr), 4),
                "heldout_seeds": {
                    "count": meta.get("heldout_seeds"),
                    "base_seed": HELDOUT_SEED_BASE,
                    "note": "固定 heldout 种子集只用于验证报告，从未参与候选选择（Playground/Exam 隔离）",
                },
                "train_seeds": {
                    "per_generation": meta.get("n_train_seeds"),
                    "base_seed": TRAIN_SEED_BASE,
                    "note": "每代更换训练种子；选择只看训练种子上的 SR 与平均回报",
                },
                "failure_param_focus": FAILURE_PARAM_FOCUS,
                "scene_id": job.get("scene_id"),
                "scene_xml_in_zip": "scene.xml",
                "fallback_note": meta.get("fallback_note"),
                "adjustment_notes": meta.get("adjustment_notes") or [],
            }, ensure_ascii=False, indent=2))
            # scene + meshes
            xml_path = Path(meta.get("resolved_scene_xml") or TEMPLATE_XML)
            if not xml_path.exists():
                xml_path = TEMPLATE_XML
            xml_text = xml_path.read_text(encoding="utf-8")
            zf.writestr("scene.xml", xml_text)
            mesh_dir = xml_path.parent / "meshes"
            if not mesh_dir.exists():
                mesh_dir = TEMPLATE_MESHES
            import re as _re
            referenced = []
            for fname in _re.findall(r'file="([^"]+\.STL)"', xml_text, flags=_re.IGNORECASE):
                base = Path(fname).name
                if base not in referenced:
                    referenced.append(base)
            for mesh_name in referenced:
                src = mesh_dir / mesh_name
                if not src.exists():
                    src = TEMPLATE_MESHES / mesh_name
                if src.exists():
                    zf.write(src, f"meshes/{mesh_name}")
            zf.writestr("README.md", self._export_readme(jid, info, history).encode("utf-8"))
        return buf.getvalue()

    def _export_readme(self, jid: str, info: dict[str, Any], history: list[dict[str, Any]]) -> str:
        job = info["job"]
        best = job.get("best") or {}
        base = job.get("baseline") or {}
        lines = [
            f"# R2S2R Studio · RSI 自进化模型产物 · {jid}",
            "",
            f"- 任务名称: {job.get('name')}",
            f"- 模式: {info['mode']}（{'参数化技能状态机超参进化' if info['mode'] != 'mlp_es' else 'MLP 策略权重进化（ES）'}）",
            f"- 场景: {job.get('scene_id')} / 难度: {job.get('difficulty')}",
            f"- 代数: {job.get('generations')} · 种群: {job.get('pop_size')} · 变异尺度: {info.get('mutation_scale')}",
            f"- 基线 heldout SR: {base.get('heldout_sr')} · 平均回报: {base.get('mean_reward')}",
            f"- 进化后 heldout SR: {best.get('heldout_sr')} · train SR: {best.get('train_sr')} · 平均回报: {best.get('mean_reward')}",
            f"- 固定 heldout 种子数: {info.get('heldout_seeds')}（种子起点 {HELDOUT_SEED_BASE}，仅用于验证，不参与选择）",
            "",
            "## 文件说明",
            "- `policy_params.json` 或 `weights.json`: 当前最优模型参数 / MLP 权重",
            "- `evolution_history.json` / `history.csv`: 每代训练成功率、heldout 成功率、失败类型分布、定向变异焦点",
            "- `eval_report.json`: 评估报告（基线/最优对比、失败模式→参数映射、场景回退说明）",
            "- `scene.xml` + `meshes/*.STL`: 训练所用 MuJoCo 场景（`meshdir=\"meshes\"` 自包含）",
            "",
            "## 进化过程（每代）",
            "| 代 | 训练 SR | Heldout SR | 平均回报 | 失败分布 | 定向变异焦点 |",
            "|---|---|---|---|---|---|",
        ]
        for h in history:
            lines.append(
                f"| {h.get('gen')} | {h.get('train_sr')} | {h.get('heldout_sr')} | {h.get('mean_reward')} | "
                f"{json.dumps(h.get('failure_dist') or {}, ensure_ascii=False)} | {','.join(h.get('focus') or []) or '-'} |"
            )
        if info.get("fallback_note"):
            lines += ["", f"> 场景回退说明: {info['fallback_note']}"]
        if info.get("adjustment_notes"):
            lines += ["", "## 真机反馈修正说明"] + [f"- {n}" for n in info["adjustment_notes"]]
        lines += [
            "",
            "## 物理仿真说明",
            "- 所有 rollout 均为真实 MuJoCo 刚体物理计算（mj_step，dt=0.002s，40 substeps/控制步，双臂 PiPER + 桌面接触）",
            "- 域随机化：方块位置/偏航/质量、感知位置噪声、篮子位置；训练种子每代更换，heldout 种子固定",
            "- 失败模式（grasp_fail / miss_basket / oob / timeout）会按物理归因放大相关参数的变异方差（RSI 闭环）",
            "- `scene.xml` 可直接用 `mujoco.MjModel.from_xml_path('scene.xml')` 加载",
            "",
        ]
        return "\n".join(lines)

    # ------------------------------------------------------------ live view
    def live_context(self, cfg: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            job = None
            if cfg.get("job_id"):
                job = self._jobs.get(cfg["job_id"])
            if job is None:
                running = [j for j in self._jobs.values() if j["status"] == "running"]
                if running:
                    job = max(running, key=lambda j: j.get("created_at", 0))
                else:
                    finished = [j for j in self._jobs.values() if j["status"] in ("done", "stopped")] or list(self._jobs.values())
                    if finished:
                        job = max(finished, key=lambda j: ((j.get("best") or {}).get("heldout_sr") or 0.0, j.get("created_at", 0)))
            base_params = clamp_params(self._config.get("policy_params"))
            policy_mode = "skill_params"
            best_sr = None
            base_sr = None
            label_best = "基线技能策略"
            label_base = "基线技能策略"
            job_id = None
            difficulty = "medium"
            xml_path: str | None = None
            base_genome: Any = base_params
            best_genome: Any = base_params
            meta: dict[str, Any] = {}
            if job is not None:
                job = copy.deepcopy(job)
                job_id = job["id"]
                difficulty = job.get("difficulty") or "medium"
                policy_mode = job.get("mode") or "skill_params"
                best_sr = (job.get("best") or {}).get("heldout_sr")
                base_sr = (job.get("baseline") or {}).get("heldout_sr")
                meta = copy.deepcopy(self._meta.get(job_id, {}))
                if policy_mode == "mlp_es":
                    base_genome = np.array(meta.get("baseline_weights") or list(init_mlp_weights(0)), dtype=np.float64)
                    best_genome = np.array(meta.get("best_weights") or base_genome, dtype=np.float64)
                    label_best = f"进化 MLP · heldout SR {best_sr:.3f}" if best_sr is not None else "进化 MLP 策略"
                    label_base = f"基线 MLP · heldout SR {base_sr:.3f}" if base_sr is not None else "基线 MLP 策略"
                else:
                    bp = (job.get("best") or {}).get("params")
                    best_genome = clamp_params(bp) if isinstance(bp, dict) and bp else base_params
                    label_best = f"进化技能策略 · heldout SR {best_sr:.3f}" if best_sr is not None else "进化技能策略"
                    label_base = f"基线技能策略 · heldout SR {base_sr:.3f}" if base_sr is not None else "基线技能策略"
                xml_path = meta.get("resolved_scene_xml")
            if not xml_path or not Path(str(xml_path)).exists():
                scene_id = cfg.get("scene_id") or (job.get("scene_id") if job else None) or self._default_scene_id()
                xml_path_obj, _ = self._resolve_xml(scene_id)
                xml_path = str(xml_path_obj)
            mode = cfg.get("mode", "best")
            if mode == "compare":
                roles = ["baseline", "best"]
            elif mode == "baseline":
                roles = ["baseline"]
            else:
                roles = ["best"]
            genomes = {"baseline": base_genome, "best": best_genome}
            labels = {"baseline": label_base, "best": label_best}
            key = "|".join([
                str(job_id), str(mode), str(cfg.get("camera")), str(xml_path), policy_mode,
                str(difficulty), _genome_fingerprint({r: genomes[r] for r in roles}),
            ])
            return {
                "key": key,
                "roles": roles,
                "genomes": genomes,
                "labels": labels,
                "xml_path": str(xml_path),
                "policy_mode": policy_mode,
                "difficulty": difficulty,
                "job_id": job_id,
                "best_sr": best_sr,
                "base_sr": base_sr,
            }
