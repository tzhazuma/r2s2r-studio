# -*- coding: utf-8 -*-
"""Physics rollout wrapper for the dual-PiPER tabletop pick-and-place task.

Two policy families share one MuJoCo scene (built from LocalPiperEnv):

* ``skill_params`` — a parametric phase state machine (hover -> descend -> close
  -> lift -> transfer -> descend/release -> retreat).  Its 8 scalar hyper
  parameters form an evolvable skill vector.
* ``mlp_es`` — a small numpy MLP (27 obs -> 16 tanh -> 5 action) whose weights
  are evolved by Evolutionary Strategies.

Both run on real MuJoCo physics (mj_step).  Domain randomisation (block pose,
yaw, mass, perception noise) is driven by a deterministic per-seed RNG so the
fixed held-out exam set is exactly reproducible.
"""
from __future__ import annotations

import math
import threading
try:
    if threading.stack_size() < 16 * 1024 * 1024:
        threading.stack_size(16 * 1024 * 1024)
except Exception:
    pass
from typing import Any

import mujoco
import numpy as np

from .local_policy_env import (
    BLOCK_HZ,
    GRIP_MAX,
    LocalPiperEnv,
    POS_HIGH,
    POS_LOW,
    STEP_POS,
    SUBSTEPS,
    YAW_MAX_DEG,
)

DEFAULT_POLICY_PARAMS: dict[str, float] = {
    "hover_z": 0.19,
    "grasp_z": 0.048,
    "lift_z": 0.22,
    "place_z": 0.14,
    "xy_gain": 1.0,
    "grip_close": 0.2,
    "grasp_dist": 0.06,
    "release_z": 0.12,
}

PARAM_BOUNDS: dict[str, tuple[float, float]] = {
    "hover_z": (0.12, 0.26),
    "grasp_z": (0.022, 0.080),
    "lift_z": (0.16, 0.28),
    "place_z": (0.09, 0.24),
    "xy_gain": (0.35, 2.0),
    "grip_close": (0.0, 0.60),
    "grasp_dist": (0.015, 0.10),
    "release_z": (0.06, 0.22),
}

PARAM_ORDER: list[str] = list(DEFAULT_POLICY_PARAMS.keys())

# Coefficients that link a failure mode to the skill parameters most likely to
# cure it.  Used by RSI directed mutation (failures steer the next generation).
FAILURE_PARAM_FOCUS: dict[str, dict[str, float]] = {
    "grasp_fail": {"grasp_z": 2.0, "grip_close": 1.8, "grasp_dist": 1.8, "xy_gain": 1.4},
    "miss_basket": {"lift_z": 1.8, "place_z": 1.8, "release_z": 1.8, "xy_gain": 1.6},
    "oob": {"hover_z": 1.4, "lift_z": 1.4, "xy_gain": 1.2},
    "timeout": {"xy_gain": 1.8, "hover_z": 1.4, "grasp_dist": 1.4},
}

DIFFICULTY_SPECS: dict[str, dict[str, Any]] = {
    "easy": dict(
        block_x=(-0.27, -0.14), block_y=(-0.10, 0.10), yaw_deg=12.0,
        basket_x=(0.03, 0.10), basket_y=(-0.05, 0.05),
        mass=(0.06, 0.08), noise_xy=0.004, noise_yaw=3.0, max_ticks=110,
    ),
    "medium": dict(
        block_x=(-0.30, -0.11), block_y=(-0.14, 0.14), yaw_deg=35.0,
        basket_x=(0.02, 0.11), basket_y=(-0.06, 0.06),
        mass=(0.06, 0.16), noise_xy=0.020, noise_yaw=10.0, max_ticks=120,
    ),
    "hard": dict(
        block_x=(-0.33, -0.10), block_y=(-0.16, 0.16), yaw_deg=45.0,
        basket_x=(0.00, 0.12), basket_y=(-0.07, 0.07),
        mass=(0.06, 0.24), noise_xy=0.030, noise_yaw=14.0, max_ticks=130,
    ),
}

# MLP policy (27 -> 16 -> 5)
MLP_HIDDEN = 16
MLP_OBS = 27
MLP_ACT = 5
MLP_DIM = MLP_OBS * MLP_HIDDEN + MLP_HIDDEN + MLP_HIDDEN * MLP_ACT + MLP_ACT
MLP_BOUNDS = (-3.0, 3.0)


def clamp_params(params: dict[str, Any] | None) -> dict[str, float]:
    out = dict(DEFAULT_POLICY_PARAMS)
    if params:
        for k, v in params.items():
            if k in PARAM_BOUNDS:
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                lo, hi = PARAM_BOUNDS[k]
                out[k] = float(min(hi, max(lo, fv)))
    return out


def params_to_vector(params: dict[str, Any] | None) -> np.ndarray:
    p = clamp_params(params)
    return np.array([p[k] for k in PARAM_ORDER], dtype=np.float64)


def vector_to_params(vec: np.ndarray) -> dict[str, float]:
    out: dict[str, float] = {}
    for i, k in enumerate(PARAM_ORDER):
        lo, hi = PARAM_BOUNDS[k]
        out[k] = float(min(hi, max(lo, float(vec[i]))))
    return out


def encode_normalized(params: dict[str, Any] | None) -> np.ndarray:
    p = clamp_params(params)
    out = np.zeros(len(PARAM_ORDER), dtype=np.float64)
    for i, k in enumerate(PARAM_ORDER):
        lo, hi = PARAM_BOUNDS[k]
        out[i] = (p[k] - lo) / max(1e-9, hi - lo)
    return np.clip(out, 0.0, 1.0)


def decode_normalized(vec: np.ndarray) -> dict[str, float]:
    out: dict[str, float] = {}
    for i, k in enumerate(PARAM_ORDER):
        lo, hi = PARAM_BOUNDS[k]
        out[k] = float(lo + min(1.0, max(0.0, float(vec[i]))) * (hi - lo))
    return out


MLP32_HIDDEN = 32
MLP32_DIM = MLP_OBS * MLP32_HIDDEN + MLP32_HIDDEN + MLP32_HIDDEN * MLP_ACT + MLP_ACT


def mlp_hidden_for_size(n: int) -> int:
    return MLP32_HIDDEN if int(n) == MLP32_DIM else MLP_HIDDEN


def init_mlp_weights(seed: int = 0, hidden: int = MLP_HIDDEN) -> np.ndarray:
    h = MLP32_HIDDEN if int(hidden) == MLP32_HIDDEN else MLP_HIDDEN
    rng = np.random.default_rng(20240101 + int(seed))
    w1 = rng.normal(0.0, 0.25, size=(MLP_OBS, h))
    b1 = rng.normal(0.0, 0.05, size=(h,))
    w2 = rng.normal(0.0, 0.20, size=(h, MLP_ACT))
    b2 = np.zeros(MLP_ACT)
    return np.concatenate([w1.reshape(-1), b1, w2.reshape(-1), b2])


def mlp_forward(weights: np.ndarray, obs_features: np.ndarray) -> np.ndarray:
    w = np.asarray(weights, dtype=np.float64).reshape(-1)
    nh = mlp_hidden_for_size(w.size)
    i1 = MLP_OBS * nh
    w1 = w[:i1].reshape(MLP_OBS, nh)
    b1 = w[i1:i1 + nh]
    i2 = i1 + nh
    w2 = w[i2:i2 + nh * MLP_ACT].reshape(nh, MLP_ACT)
    b2 = w[i2 + nh * MLP_ACT:i2 + nh * MLP_ACT + MLP_ACT]
    h = np.tanh(obs_features @ w1 + b1)
    return np.tanh(h @ w2 + b2)


def obs_to_features(obs: np.ndarray) -> np.ndarray:
    o = np.asarray(obs, dtype=np.float64)
    f = np.empty(MLP_OBS, dtype=np.float64)
    f[0:6] = o[0:6]
    f[6:12] = o[6:12]
    f[12:15] = o[12:15] * 4.0
    f[15] = o[15]
    f[16:19] = o[16:19] * 8.0
    f[19:21] = o[19:21] * 4.0
    f[21:23] = o[21:23] * 2.0
    f[23] = o[23] * 10.0
    f[24] = o[24]
    f[25] = o[25]
    f[26] = o[26] * 2.0
    return np.clip(f, -4.0, 4.0)


class TwinRolloutEnv:
    """Owns one private MjModel/MjData (never share across threads)."""

    def __init__(self, xml_path: str):
        self.xml_path = str(xml_path)
        self.env = LocalPiperEnv(self.xml_path)
        self._default_mass = float(self.env.m.body_mass[self.env.b_blk])
        self._q_goal: np.ndarray | None = None
        self._last_p_ref: np.ndarray | None = None
        self._last_yaw_ref: float | None = None
        e = self.env
        self._jacp = np.zeros((3, e.m.nv), dtype=np.float64)
        self._jacr = np.zeros((3, e.m.nv), dtype=np.float64)
        self._damp_eye = np.eye(6) * 0.0025
        self._dL_arr = np.array(e.dL, dtype=np.int64)
        self._qL = list(e.qL)
        self._tcp = e.tcp
        self._ik_data = e.ik_datas[0]
        self._q_lo = e.qlo
        self._q_hi = e.qhi
        self._q_ready = e.q_ready
        self._ik_iters = 12

    @staticmethod
    def _rot_matrix(yaw_deg: float) -> np.ndarray:
        phi = math.radians(yaw_deg)
        c, s = math.cos(phi), math.sin(phi)
        return np.array([[-s, c, 0.0], [c, s, 0.0], [0.0, 0.0, -1.0]])

    def _ik_solve_fast(self, target: np.ndarray, yaw_deg: float, q0: np.ndarray,
                       iters: int | None = None, w_rot: float = 0.05):
        m = self.env.m
        d = self._ik_data
        q = np.array(q0, dtype=np.float64)
        R_des = self._rot_matrix(yaw_deg)
        tcp = self._tcp
        qL = self._qL
        dL = self._dL_arr
        jacp, jacr, I6 = self._jacp, self._jacr, self._damp_eye
        n_it = self._ik_iters if iters is None else iters
        pe = 1.0
        ang = 1.0
        for _ in range(n_it):
            for k in range(6):
                d.qpos[qL[k]] = q[k]
            mujoco.mj_kinematics(m, d)
            mujoco.mj_comPos(m, d)
            ep = target - d.site_xpos[tcp]
            Re = R_des @ d.site_xmat[tcp].reshape(3, 3).T
            tr = Re[0, 0] + Re[1, 1] + Re[2, 2]
            ang = math.acos(min(1.0, max(-1.0, (tr - 1.0) * 0.5)))
            pe2 = float(ep[0] * ep[0] + ep[1] * ep[1] + ep[2] * ep[2])
            if pe2 < 1e-6 and ang < 0.02:
                break
            if ang < 1e-6:
                er = np.zeros(3)
            else:
                sa = math.sin(ang)
                er = np.array([Re[2, 1] - Re[1, 2], Re[0, 2] - Re[2, 0], Re[1, 0] - Re[0, 1]]) * (ang / (2.0 * sa + 1e-9))
            mujoco.mj_jacSite(m, d, jacp, jacr, tcp)
            J = np.empty((6, 6))
            J[0:3] = jacp[:, dL]
            J[3:6] = w_rot * jacr[:, dL]
            ee = np.empty(6)
            ee[0:3] = ep
            ee[3:6] = w_rot * er
            dq = J.T @ np.linalg.solve(J @ J.T + I6, ee)
            np.clip(dq, -0.35, 0.35, out=dq)
            q = np.clip(q + dq, self._q_lo, self._q_hi)
        for k in range(6):
            d.qpos[qL[k]] = q[k]
        mujoco.mj_kinematics(m, d)
        mujoco.mj_comPos(m, d)
        ep = target - d.site_xpos[tcp]
        pe = float(np.sqrt(ep[0] * ep[0] + ep[1] * ep[1] + ep[2] * ep[2]))
        Re = R_des @ d.site_xmat[tcp].reshape(3, 3).T
        ang = math.acos(min(1.0, max(-1.0, (float(Re[0, 0] + Re[1, 1] + Re[2, 2]) - 1.0) * 0.5)))
        return q, pe, ang

    def _fast_ik_fast(self, target: np.ndarray, yaw_deg: float) -> np.ndarray:
        sd = self.env.datas[0]
        qcur = np.array([sd.qpos[a] for a in self._qL], dtype=np.float64)
        q, pe, ang = self._ik_solve_fast(target, yaw_deg, qcur)
        if pe > 0.006 or ang > 0.25:
            q2, pe2, ang2 = self._ik_solve_fast(target, yaw_deg, self._q_ready)
            if pe2 + 0.02 * ang2 < pe + 0.02 * ang:
                q = q2
        return q

    def _skill_step(self, target: np.ndarray, grip: float, yaw_deg: float,
                    xy_gain: float) -> tuple[float, dict[str, Any]]:
        """Equivalent to LocalPiperEnv.step() for a skill action, but reuses the
        IK solution when the Cartesian set-point is unchanged (fewer IK solves)."""
        env = self.env
        d = env.datas[0]
        delta = target - env.p_ref
        a = np.zeros(5, dtype=np.float64)
        a[0] = np.clip(delta[0] * xy_gain / STEP_POS, -1.0, 1.0)
        a[1] = np.clip(delta[1] * xy_gain / STEP_POS, -1.0, 1.0)
        a[2] = np.clip(delta[2] / STEP_POS, -1.0, 1.0)
        a[3] = 2.0 * grip - 1.0
        a[4] = float(np.clip(yaw_deg / YAW_MAX_DEG, -1.0, 1.0))
        env.p_ref = np.clip(env.p_ref + a[:3] * STEP_POS, POS_LOW, POS_HIGH)
        env.yaw_ref = float(a[4] * YAW_MAX_DEG)
        grip_cmd = min(1.0, max(0.0, 0.5 * float(a[3]) + 0.5))
        env.grip_cmd = grip_cmd
        if (self._q_goal is None or self._last_p_ref is None
                or float(np.max(np.abs(env.p_ref - self._last_p_ref))) > 1e-6
                or abs(env.yaw_ref - float(self._last_yaw_ref or 0.0)) > 1e-6):
            self._q_goal = self._fast_ik_fast(env.p_ref, env.yaw_ref)
            self._last_p_ref = env.p_ref.copy()
            self._last_yaw_ref = env.yaw_ref
        for k in range(6):
            d.ctrl[env.aL[k]] = self._q_goal[k]
        d.ctrl[env.aL[6]] = grip_cmd * GRIP_MAX
        d.ctrl[env.aL[7]] = -grip_cmd * GRIP_MAX
        for _ in range(SUBSTEPS):
            mujoco.mj_step(env.m, d)
        env.steps += 1
        r, done, info = env._reward(grip_cmd)
        return float(r), info

    def reset_ik_cache(self):
        self._q_goal = None
        self._last_p_ref = None
        self._last_yaw_ref = None

    # ------------------------------------------------------------------ seeds
    @staticmethod
    def sample_episode(seed: int, difficulty: str = "medium") -> dict[str, Any]:
        spec = DIFFICULTY_SPECS.get(difficulty, DIFFICULTY_SPECS["medium"])
        rng = np.random.default_rng((int(seed) & 0x7FFFFFFF) + 17)
        bx = float(rng.uniform(*spec["block_x"]))
        by = float(rng.uniform(*spec["block_y"]))
        yaw = float(rng.uniform(-spec["yaw_deg"], spec["yaw_deg"]))
        tx = float(rng.uniform(*spec["basket_x"]))
        ty = float(rng.uniform(*spec["basket_y"]))
        mass = float(rng.uniform(*spec["mass"]))
        return dict(
            seed=int(seed), difficulty=difficulty,
            bx=bx, by=by, yaw=yaw, tx=tx, ty=ty, mass=mass,
            noise_xy=float(spec["noise_xy"]), noise_yaw=float(spec["noise_yaw"]),
            max_ticks=int(spec["max_ticks"]),
        )

    # ---------------------------------------------------------------- rollouts
    def rollout(self, params: dict[str, Any], seed: int, difficulty: str = "medium",
                trace: bool = False) -> dict[str, Any]:
        ep = self.sample_episode(seed, difficulty)
        return self.rollout_episode(params, ep, trace=trace)

    def rollout_episode(self, params: dict[str, Any], ep: dict[str, Any],
                        trace: bool = False) -> dict[str, Any]:
        sess = SkillEpisodeSession(self, params, ep, trace=trace)
        while not sess.done:
            sess.step()
        return sess.result()

    def rollout_mlp(self, weights: np.ndarray, seed: int, difficulty: str = "medium",
                    trace: bool = False) -> dict[str, Any]:
        ep = self.sample_episode(seed, difficulty)
        sess = MLPEpisodeSession(self, weights, ep, trace=trace)
        while not sess.done:
            sess.step()
        return sess.result()


class _BaseEpisodeSession:
    mode = "skill_params"

    def __init__(self, env: TwinRolloutEnv, ep: dict[str, Any], trace: bool = False):
        self.env = env
        self.ep = dict(ep)
        self.max_ticks = int(ep.get("max_ticks", 120))
        self.ticks = 0
        self.reward = 0.0
        self.success = False
        self.oob = False
        self.done = False
        self.max_blk_z = -1.0
        self.reached_basket = False
        self.fail: str | None = None
        self.trace = [] if trace else None
        self.last_blk = None
        self.last_state = 0

    @property
    def data(self):
        return self.env.env.datas[0]

    def _trace(self, grip: float):
        if self.trace is None:
            return
        env = self.env.env
        d = self.data
        self.trace.append({
            "t": self.ticks, "state": self.last_state,
            "tcp": [round(float(x), 4) for x in d.site_xpos[env.tcp]],
            "block": [round(float(x), 4) for x in d.xpos[env.b_blk]],
            "basket": [round(float(x), 4) for x in d.xpos[env.b_bas]],
            "grip": round(float(grip), 3),
        })

    def _finish(self):
        self.done = True
        self.env.env.m.body_mass[self.env.env.b_blk] = self.env._default_mass
        if self.success:
            self.fail = None
        elif self.oob:
            self.fail = "oob"
        elif self.max_blk_z < 0.06:
            self.fail = "grasp_fail"
        elif not self.reached_basket:
            self.fail = "timeout"
        else:
            self.fail = "miss_basket"

    def positions(self) -> dict[str, Any]:
        env = self.env.env
        d = self.data
        return {
            "tcp": [float(x) for x in d.site_xpos[env.tcp]],
            "block": [float(x) for x in d.xpos[env.b_blk]],
            "basket": [float(x) for x in d.xpos[env.b_bas]],
            "grip": float(getattr(env, "grip_cmd", 0.5)),
        }

    def result(self) -> dict[str, Any]:
        env = self.env.env
        d = self.data
        res: dict[str, Any] = {
            "seed": int(self.ep["seed"]),
            "success": bool(self.success),
            "fail": self.fail,
            "reward": float(self.reward),
            "ticks": int(self.ticks),
            "stage": int(self.last_state),
            "_oob": bool(self.oob),
            "mode": self.mode,
        }
        if self.trace is not None:
            res["trace"] = self.trace
            res["block_final"] = [float(x) for x in d.xpos[env.b_blk]]
            res["basket_final"] = [float(x) for x in d.xpos[env.b_bas]]
            res["tcp_final"] = [float(x) for x in d.site_xpos[env.tcp]]
        return res


class SkillEpisodeSession(_BaseEpisodeSession):
    """Step-by-step parametric skill state machine (skill_params mode)."""

    mode = "skill_params"

    def __init__(self, env: TwinRolloutEnv, params: dict[str, Any], ep: dict[str, Any], trace: bool = False):
        super().__init__(env, ep, trace)
        self.p = clamp_params(params)
        env.env.m.body_mass[env.env.b_blk] = float(ep.get("mass", env._default_mass))
        env.env.reset(ep["bx"], ep["by"], ep["yaw"], ep["tx"], ep["ty"])
        env.reset_ik_cache()
        self.rng = np.random.default_rng((int(ep["seed"]) & 0x7FFFFFFF) ^ 0x5DEECE66)
        self.noise_xy = float(ep.get("noise_xy", 0.0))
        self.noise_yaw = float(ep.get("noise_yaw", 0.0))
        self.state = 0
        self.st_ticks = 0
        self.last_state = 0
        self.last_grip = 1.0

    def step(self) -> float:
        if self.done:
            return 0.0
        env = self.env
        d = self.data
        p = self.p
        ep = self.ep
        if self.state == 7 and self.st_ticks > 15:
            self._finish()
            return 0.0
        tcp = d.site_xpos[env.env.tcp].copy()
        blk = d.xpos[env.env.b_blk].copy()
        self.last_blk = blk
        if blk[2] > self.max_blk_z:
            self.max_blk_z = float(blk[2])
        grasp_dist = p["grasp_dist"]
        est = np.array([blk[0] + self.rng.normal(0.0, self.noise_xy), blk[1] + self.rng.normal(0.0, self.noise_xy)])
        eyaw = float(ep["yaw"] + self.rng.normal(0.0, self.noise_yaw))

        if self.state == 0:  # approach hover above block
            target = np.array([est[0], est[1], p["hover_z"]])
            grip = 1.0
            if (np.linalg.norm(tcp[:2] - est) < max(0.008, grasp_dist * 0.3)
                    and abs(tcp[2] - target[2]) < 0.025) or self.st_ticks > 45:
                self.state, self.st_ticks = 1, 0
        elif self.state == 1:  # descend to grasp height
            target = np.array([est[0], est[1], p["grasp_z"]])
            grip = 1.0
            if (abs(tcp[2] - target[2]) < 0.015 and np.linalg.norm(tcp[:2] - est) < grasp_dist * 0.5) or self.st_ticks > 32:
                self.state, self.st_ticks = 2, 0
        elif self.state == 2:  # close gripper
            target = np.array([est[0], est[1], p["grasp_z"]])
            grip = p["grip_close"]
            if self.st_ticks >= 10:
                self.state, self.st_ticks = 3, 0
        elif self.state == 3:  # lift
            target = np.array([ep["bx"], ep["by"], p["lift_z"]])
            grip = p["grip_close"]
            if (tcp[2] > p["lift_z"] - 0.025 and blk[2] > 0.06) or self.st_ticks > 25:
                self.state, self.st_ticks = 4, 0
        elif self.state == 4:  # transfer above basket
            target = np.array([ep["tx"], ep["ty"], p["lift_z"]])
            grip = p["grip_close"]
            if np.linalg.norm(tcp[:2] - target[:2]) < max(0.010, grasp_dist * 0.3) or self.st_ticks > 40:
                self.reached_basket = True
                self.state, self.st_ticks = 5, 0
        elif self.state == 5:  # descend into basket
            target = np.array([ep["tx"], ep["ty"], p["release_z"]])
            grip = p["grip_close"]
            if abs(tcp[2] - target[2]) < 0.02 or self.st_ticks > 22:
                self.state, self.st_ticks = 6, 0
        elif self.state == 6:  # open gripper (release)
            target = np.array([ep["tx"], ep["ty"], p["release_z"]])
            grip = 1.0
            if self.st_ticks >= 8:
                self.state, self.st_ticks = 7, 0
        else:  # retreat and confirm
            target = np.array([ep["tx"], ep["ty"], p["place_z"]])
            grip = 1.0
        self.last_state = self.state
        self.last_grip = grip
        r, info = env._skill_step(target, grip, eyaw, p["xy_gain"])
        self.reward += float(r)
        self.ticks += 1
        self.st_ticks += 1
        self._trace(grip)
        if info.get("success"):
            self.success = True
            self._finish()
        elif info.get("oob"):
            self.oob = True
            self._finish()
        elif self.ticks >= self.max_ticks or env.env.steps >= 150:
            self._finish()
        return float(r)


class MLPEpisodeSession(_BaseEpisodeSession):
    """Step-by-step MLP policy session (mlp_es mode)."""

    mode = "mlp_es"

    def __init__(self, env: TwinRolloutEnv, weights, ep: dict[str, Any], trace: bool = False):
        super().__init__(env, ep, trace)
        w = np.asarray(weights, dtype=np.float64).reshape(-1)
        if w.size not in (MLP_DIM, MLP32_DIM):
            w = np.resize(w, MLP_DIM).astype(np.float64)
        self.weights = w
        env.env.m.body_mass[env.env.b_blk] = float(ep.get("mass", env._default_mass))
        env.env.reset(ep["bx"], ep["by"], ep["yaw"], ep["tx"], ep["ty"])
        env.reset_ik_cache()
        self.last_state = -1

    def step(self) -> float:
        if self.done:
            return 0.0
        env = self.env
        d = self.data
        obs = env.env.obs()
        a = np.clip(mlp_forward(self.weights, obs_to_features(obs)), -1.0, 1.0)
        _, r, _, info = env.env.step(a)
        self.reward += float(r)
        self.ticks += 1
        blk = d.xpos[env.env.b_blk].copy()
        self.last_blk = blk
        if blk[2] > self.max_blk_z:
            self.max_blk_z = float(blk[2])
        tcp = d.site_xpos[env.env.tcp].copy()
        if np.linalg.norm(tcp[:2] - np.array([self.ep["tx"], self.ep["ty"]])) < 0.06:
            self.reached_basket = True
        grip = float(0.5 * a[3] + 0.5)
        self._trace(grip)
        if info.get("success"):
            self.success = True
            self._finish()
        elif info.get("oob"):
            self.oob = True
            self._finish()
        elif self.ticks >= self.max_ticks or env.env.steps >= 150:
            self._finish()
        return float(r)


def make_session(env: TwinRolloutEnv, mode: str, genome: Any, ep: dict[str, Any],
                 trace: bool = False) -> _BaseEpisodeSession:
    if mode == "mlp_es":
        return MLPEpisodeSession(env, genome, ep, trace=trace)
    return SkillEpisodeSession(env, genome, ep, trace=trace)


# --------------------------------------------------------------- env registry
_ENV_LOCAL = threading.local()


def get_thread_env(xml_path: str) -> TwinRolloutEnv:
    """Return a thread-local TwinRolloutEnv for xml_path (safe for worker pools)."""
    key = str(xml_path)
    cache = getattr(_ENV_LOCAL, "envs", None)
    if cache is None:
        cache = {}
        _ENV_LOCAL.envs = cache
    env = cache.get(key)
    if env is None:
        env = TwinRolloutEnv(key)
        cache[key] = env
    return env


def rollout_one(xml_path: str, mode: str, genome: Any, seed: int, difficulty: str) -> dict[str, Any]:
    env = get_thread_env(xml_path)
    if mode == "mlp_es":
        return env.rollout_mlp(np.asarray(genome, dtype=np.float64), seed, difficulty)
    return env.rollout(genome, seed, difficulty)


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    fail_dist: dict[str, int] = {}
    n_ok = 0
    rewards = []
    for r in results:
        rewards.append(float(r["reward"]))
        if r["success"]:
            n_ok += 1
        elif r.get("fail"):
            fail_dist[r["fail"]] = fail_dist.get(r["fail"], 0) + 1
    n = max(1, len(results))
    return {
        "n": len(results),
        "sr": n_ok / n,
        "mean_reward": float(sum(rewards) / n),
        "fail_dist": fail_dist,
        "results": results,
    }


def evaluate_genome(xml_path: str, mode: str, genome: Any, seeds: list[int],
                    difficulty: str, executor=None) -> dict[str, Any]:
    """Evaluate a policy over seeds; returns SR, mean reward, failure distribution."""
    seeds = [int(s) for s in seeds]

    def _one(seed):
        return rollout_one(xml_path, mode, genome, seed, difficulty)

    if executor is not None and len(seeds) > 1:
        results = list(executor.map(_one, seeds))
    else:
        results = [_one(s) for s in seeds]
    return summarize_results(results)
