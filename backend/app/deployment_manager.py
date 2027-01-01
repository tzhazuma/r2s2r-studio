# -*- coding: utf-8 -*-
"""Real-robot deployment packaging, safety-gated dry-run dispatch and the
real-world feedback -> re-optimisation loop.

Nothing here ever sends motion commands from the backend server.  Dispatch is
always forced to ``--dry-run`` unless the operator explicitly sets
``R2S2R_ALLOW_REAL_DISPATCH=1`` and even then the generated
``controller_runtime.py`` refuses to drive hardware until its
``send_joint_command`` hook is implemented on-site.
"""
from __future__ import annotations

import copy
import io
import json
import os
import re
import shlex
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from .twin_core.twin_env import DEFAULT_POLICY_PARAMS, PARAM_BOUNDS, clamp_params

APP_DIR = Path(__file__).resolve().parent
TEMPLATE_OBJECTS = [
    {"name": "yellow_block", "label": "黄积木", "pos": [-0.2066, 0.0152, 0.0257],
     "size": [0.0466, 0.056, 0.0514], "rgba": [0.92, 0.72, 0.10, 1.0], "role": "block"},
    {"name": "white_basket", "label": "白色篮子", "pos": [0.0708, 0.0104, 0.0],
     "size": [0.3304, 0.3896, 0.10], "rgba": [0.90, 0.90, 0.90, 1.0], "role": "container"},
]
TEMPLATE_BASES = {"baseL": [-0.5, 0.0, 0.0], "baseR": [0.6, 0.0, 0.0]}
FAILURE_REASONS = ("grasp_fail", "miss_basket", "oob", "timeout")
FAILURE_ZH_MAP = [
    ("抓空", "grasp_fail"), ("没抓住", "grasp_fail"), ("抓取失败", "grasp_fail"), ("抓偏", "grasp_fail"),
    ("滑落", "grasp_fail"), ("掉落", "miss_basket"), ("没进篮", "miss_basket"), ("放偏", "miss_basket"),
    ("篮外", "miss_basket"), ("越界", "oob"), ("超时", "timeout"),
]

CONTROLLER_RUNTIME_PY = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R2S2R 真机控制运行时（安全优先，默认 dry-run）。

用法:
    python3 controller_runtime.py                 # 等价于 --dry-run
    python3 controller_runtime.py --dry-run       # 只输出模拟动作与安全壳检查结果
    python3 controller_runtime.py --execute       # 真机执行（需 R2S2R_ENABLE_REAL_ROBOT=1 且已实现 send_joint_command）

设计要点:
* 本脚本只依赖 Python 标准库，可直接在目标主机运行 dry-run。
* 动作目标先经过工作空间裁剪（workspace clamp）、单步位移限制、力估计门控、
  回合超时保护，任何一项超限都会记录 violation 并阻止执行。
* --execute 分支中的 send_joint_command 是唯一硬件出口，默认抛出 RuntimeError，
  必须由现场人员在确认安全后对接厂家 SDK / ROS 接口。
"""
import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_json(path, default):
    p = Path(path)
    if not p.is_absolute():
        p = HERE / p
    if not p.exists():
        return default
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def clip_scalar(v, lo, hi):
    return max(lo, min(hi, v))


def clip_to_workspace(xyz, safety):
    b = safety.get("workspace_bounds") or {}
    xlo, xhi = (b.get("x") or [-0.42, 0.26])
    ylo, yhi = (b.get("y") or [-0.22, 22 / 100.0])
    zlo, zhi = (b.get("z") or [0.035, 0.30])
    return [
        clip_scalar(float(xyz[0]), float(xlo), float(xhi)),
        clip_scalar(float(xyz[1]), float(ylo), float(yhi)),
        clip_scalar(float(xyz[2]), float(zlo), float(zhi)),
    ]


def estimate_force_n(target_xyz, grip, safety):
    """Simplified contact-force estimate (N) used by the safety shell.

    * Table/object penetration model: F = k_env * max(0, -z), k_env = 900 N/m.
    * Gripper squeeze model: base preload + gain * closing amount.
    """
    k_env = 900.0
    f_contact = k_env * max(0.0, -float(target_xyz[2]))
    squeeze = 0.0
    if grip < 0.7:
        squeeze = 8.0 + 35.0 * max(0.0, 0.35 - float(grip))
    return float(max(f_contact, squeeze))


def safety_gate(target_xyz, grip, prev_xyz, safety, force_est):
    violations = []
    if prev_xyz is not None:
        step = math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(target_xyz, prev_xyz)))
        max_step = float(safety.get("max_cartesian_step_m", 0.015))
        if step > max_step + 1e-6:
            violations.append("step_limit_exceeded:%.4f>%.4f" % (step, max_step))
    force_limit = float(safety.get("force_limit_n", 19.0))
    if force_est > force_limit + 1e-6:
        violations.append("force_limit_exceeded:%.2f>%.2f" % (force_est, force_limit))
    if not (0.0 <= float(grip) <= 1.0):
        violations.append("grip_out_of_range")
    b = safety.get("workspace_bounds") or {}
    xlo, xhi = (b.get("x") or [-0.42, 0.26])
    ylo, yhi = (b.get("y") or [-0.22, 0.22])
    zlo, zhi = (b.get("z") or [0.035, 0.30])
    x, y, z = [float(v) for v in target_xyz]
    if not (float(xlo) - 1e-9 <= x <= float(xhi) + 1e-9
            and float(ylo) - 1e-9 <= y <= float(yhi) + 1e-9
            and float(zlo) - 1e-9 <= z <= float(zhi) + 1e-9):
        violations.append("workspace_bounds_exceeded")
    return (len(violations) == 0), violations


def _find_obj(layout, name, default_pos):
    for o in layout.get("objects") or []:
        if o.get("name") == name:
            try:
                return [float(o["pos"][0]), float(o["pos"][1]), float(o["pos"][2])]
            except Exception:
                pass
    return list(default_pos)


def build_full_trajectory(policy, layout, safety):
    mode = policy.get("mode", "skill_params")
    params = dict(DEFAULT_PARAMS)
    raw = policy.get("params")
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in params:
                try:
                    params[k] = float(v)
                except Exception:
                    pass
    notes = []
    if mode != "skill_params":
        notes.append("policy 非 skill_params 模式，dry-run 以参数化技能轨迹演示安全壳（真机需配套策略推理管线）")
    block = _find_obj(layout, "yellow_block", [-0.2066, 0.0152, 0.0257])
    basket = _find_obj(layout, "white_basket", [0.0708, 0.0104, 0.0])
    bx, by = block[0], block[1]
    tx, ty = basket[0], basket[1]
    max_step = float(safety.get("max_cartesian_step_m", 0.015))
    start = clip_to_workspace([-0.20, 0.01, 0.16], safety)
    segments = [
        ("approach_hover", [bx, by, params["hover_z"]], 1.0, 0),
        ("descend_grasp", [bx, by, params["grasp_z"]], 1.0, 0),
        ("close_gripper", [bx, by, params["grasp_z"]], params["grip_close"], 3),
        ("lift", [bx, by, params["lift_z"]], params["grip_close"], 0),
        ("transfer", [tx, ty, params["lift_z"]], params["grip_close"], 0),
        ("descend_place", [tx, ty, params["release_z"]], params["grip_close"], 0),
        ("release_gripper", [tx, ty, params["release_z"]], 1.0, 3),
        ("retreat", [tx, ty, params["place_z"]], 1.0, 0),
    ]
    cur = list(start)
    ticks = []
    for phase, target_raw, grip, hold in segments:
        target = clip_to_workspace(target_raw, safety)
        dist = math.sqrt(sum((target[i] - cur[i]) ** 2 for i in range(3)))
        n = max(1, int(math.ceil(dist / max(max_step, 1e-6))))
        for i in range(1, n + 1):
            alpha = float(i) / float(n)
            pos = [cur[j] + (target[j] - cur[j]) * alpha for j in range(3)]
            pos = clip_to_workspace(pos, safety)
            ticks.append({"phase": phase, "target_xyz": pos, "grip": float(grip)})
        for _ in range(int(hold)):
            ticks.append({"phase": phase, "target_xyz": list(target), "grip": float(grip)})
        cur = list(target)
    # integrate step from the actual start pose
    prev = None
    sequence = []
    prev_pos = list(start)
    for t in ticks:
        # subdivide so each recorded action stays within max_step
        tgt = t["target_xyz"]
        d = math.sqrt(sum((tgt[i] - prev_pos[i]) ** 2 for i in range(3)))
        steps = max(1, int(math.ceil(d / max(max_step, 1e-6))))
        for s in range(1, steps + 1):
            a = float(s) / float(steps)
            pos = [prev_pos[j] + (tgt[j] - prev_pos[j]) * a for j in range(3)]
            sequence.append({"phase": t["phase"], "target_xyz": pos, "grip": t["grip"]})
        prev_pos = list(tgt)
    return sequence, params, notes


def dry_run_summary(policy, layout, safety):
    full, params, notes = build_full_trajectory(policy, layout, safety)
    actions = []
    violations_all = []
    prev = None
    max_step = float(safety.get("max_cartesian_step_m", 0.015))
    # first run the safety shell over EVERY control tick of the episode
    checked = []
    for t in full:
        xyz = clip_to_workspace(t["target_xyz"], safety)
        grip = float(t["grip"])
        force = estimate_force_n(xyz, grip, safety)
        ok, viol = safety_gate(xyz, grip, prev, safety, force)
        step = 0.0 if prev is None else math.sqrt(sum((xyz[j] - prev[j]) ** 2 for j in range(3)))
        if not ok:
            violations_all.extend(viol)
        checked.append({
            "phase": t["phase"], "target_xyz": xyz, "grip": grip,
            "step_m": step, "est_force_n": force, "safety_ok": bool(ok),
        })
        prev = xyz
    # then emit 20 representative actions evenly sampled across the inspected episode
    total = len(checked)
    n_out = min(20, total)
    sample_idx = [int(round(i * (total - 1) / float(max(1, n_out - 1)))) for i in range(n_out)]
    for idx, si in enumerate(sample_idx):
        c = checked[si]
        actions.append({
            "step": idx,
            "phase": c["phase"],
            "target_xyz": [round(float(v), 4) for v in c["target_xyz"]],
            "grip": round(float(c["grip"]), 3),
            "step_m": round(float(c["step_m"]), 4),
            "est_force_n": round(float(c["est_force_n"]), 2),
            "safety_ok": bool(c["safety_ok"]),
        })
    duration = round(total / max(1.0, float(safety.get("control_hz", 20))), 2)
    timeout_s = float(safety.get("episode_timeout_s", 40.0))
    if duration > timeout_s:
        violations_all.append("episode_timeout:%.2f>%.2f" % (duration, timeout_s))
    return {
        "ok": len(violations_all) == 0,
        "mode": "dry_run",
        "generated_by": "R2S2R controller_runtime.py",
        "policy_mode": policy.get("mode", "skill_params"),
        "policy_job_id": policy.get("job_id"),
        "robot_type": layout.get("robot_type", "dual_piper"),
        "control_hz": int(safety.get("control_hz", 20)),
        "steps_in_episode": total,
        "steps": len(actions),
        "duration_s": duration,
        "max_step_m": max_step,
        "safety": {
            "safety_harness": bool(safety.get("safety_harness", True)),
            "force_limit_n": float(safety.get("force_limit_n", 19.0)),
            "violations": len(violations_all),
            "violation_details": violations_all[:10],
        },
        "actions": actions,
        "notes": notes,
        "note": "dry-run 仅输出模拟动作序列与安全壳检查，不连接任何真机/串口。",
    }


def send_joint_command(joint_targets, state):
    """真机唯一硬件出口（现场适配钩子）。默认拒绝发送任何指令。"""
    raise RuntimeError(
        "未适配真机 SDK：请在现场确认安全授权后实现 send_joint_command（串口/CAN/ROS），"
        "默认拒绝向机械臂发送任何运动指令。"
    )


DEFAULT_PARAMS = {
    "hover_z": 0.19, "grasp_z": 0.048, "lift_z": 0.22, "place_z": 0.14,
    "xy_gain": 1.0, "grip_close": 0.2, "grasp_dist": 0.06, "release_z": 0.12,
}


def run_execute(policy, layout, safety):
    if os.environ.get("R2S2R_ENABLE_REAL_ROBOT") != "1":
        raise RuntimeError("安全门禁：真机执行需要显式设置环境变量 R2S2R_ENABLE_REAL_ROBOT=1 并由现场人员确认")
    full, params, notes = build_full_trajectory(policy, layout, safety)
    state = {"t": 0.0, "est_force_n": 0.0, "prev_xyz": None}
    hz = max(1.0, float(safety.get("control_hz", 20)))
    timeout_s = float(safety.get("episode_timeout_s", 40.0))
    for i, t in enumerate(full):
        xyz = clip_to_workspace(t["target_xyz"], safety)
        force = estimate_force_n(xyz, t["grip"], safety)
        ok, viol = safety_gate(xyz, t["grip"], state["prev_xyz"], safety, force)
        state["t"] = i / hz
        state["est_force_n"] = force
        if state["t"] > timeout_s:
            raise RuntimeError("回合超时保护触发，停止发送指令")
        if not ok:
            raise RuntimeError("安全壳拦截动作: %s" % ";".join(viol))
        send_joint_command({"tcp_target": xyz, "grip": t["grip"], "phase": t["phase"]}, state)
        state["prev_xyz"] = xyz
        time.sleep(1.0 / hz)
    return {"mode": "execute", "steps": len(full)}


def main(argv=None):
    parser = argparse.ArgumentParser(description="R2S2R 真机控制运行时（默认 dry-run）")
    parser.add_argument("--config", default="policy_params.json", help="策略参数 JSON（或 weights.json 目录）")
    parser.add_argument("--safety", default="safety_config.json", help="安全壳配置 JSON")
    parser.add_argument("--dry-run", action="store_true", default=False, help="只做安全壳 dry-run（默认行为）")
    parser.add_argument("--execute", action="store_true", default=False, help="真机执行（需环境变量授权 + 实现 send_joint_command）")
    args = parser.parse_args(argv)

    safety = load_json(args.safety, {})
    policy = load_json(args.config, {})
    if not policy or "mode" not in policy:
        alt = load_json("weights.json", None)
        if alt is not None:
            policy = alt
        else:
            policy = {"mode": "skill_params", "params": dict(DEFAULT_PARAMS)}
    layout = load_json("scene_layout.json", {})
    dry_run = not bool(args.execute)

    if dry_run:
        summary = dry_run_summary(policy, layout, safety)
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if summary.get("ok") else 1
    try:
        res = run_execute(policy, layout, safety)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    except RuntimeError as e:
        sys.stderr.write("执行被安全门禁阻止: %s\n" % str(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
'''

COLLECT_FEEDBACK_PY = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""汇总一次真机运行反馈为 JSON，可上传到 POST /api/deploy/feedback。

用法:
    python3 collect_feedback.py --success false --failure-reason grasp_fail --notes "第3次抓取打滑"
    python3 collect_feedback.py --records trial_records.jsonl --notes "批量记录"
输出: 当前目录 feedback_record.json 以及标准输出 JSON。
"""
import argparse
import json
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAILURE_WORDS = [
    ("抓空", "grasp_fail"), ("没抓住", "grasp_fail"), ("抓取失败", "grasp_fail"),
    ("掉落", "miss_basket"), ("没进篮", "miss_basket"), ("越界", "oob"), ("超时", "timeout"),
]


def normalize_reason(text):
    t = (text or "").strip().lower()
    if not t:
        return ""
    for key in ("grasp_fail", "miss_basket", "oob", "timeout"):
        if key in t:
            return key
    for zh, key in FAILURE_WORDS:
        if zh in (text or ""):
            return key
    return t[:40]


def load_records(path):
    p = Path(path)
    if not p.is_absolute():
        p = HERE / p
    text = p.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("records"), list):
            return data["records"]
        if isinstance(data, dict):
            return [data]
    except Exception:
        pass
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def main():
    ap = argparse.ArgumentParser(description="R2S2R 真机反馈采集脚本")
    ap.add_argument("--success", default="", choices=["", "true", "false", "1", "0"])
    ap.add_argument("--failure-reason", default="")
    ap.add_argument("--notes", default="")
    ap.add_argument("--records", default="", help="JSON/JSONL 逐次试验记录路径")
    ap.add_argument("--out", default=str(HERE / "feedback_record.json"))
    args = ap.parse_args()
    records = load_records(args.records) if args.records else []
    if records:
        trials = []
        for r in records:
            if not isinstance(r, dict):
                continue
            trials.append({
                "success": bool(r.get("success")),
                "failure_reason": normalize_reason(str(r.get("failure_reason") or r.get("reason") or "")),
                "notes": str(r.get("notes") or ""),
            })
        n = max(1, len(trials))
        ok = sum(1 for t in trials if t["success"])
        reasons = [t["failure_reason"] for t in trials if (not t["success"]) and t["failure_reason"]]
        top = max(set(reasons), key=reasons.count) if reasons else ""
        payload = {
            "success": (ok / n) >= 0.5,
            "success_rate": round(ok / n, 4),
            "failure_reason": top,
            "notes": args.notes,
            "records": trials,
        }
    else:
        success = args.success in ("true", "1", "True")
        payload = {
            "success": success,
            "failure_reason": normalize_reason(args.failure_reason),
            "notes": args.notes,
        }
    payload["collected_at"] = time.time()
    out = Path(args.out)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

DEPLOY_REMOTE_SH = r'''#!/usr/bin/env bash
# R2S2R 真机部署执行脚本（默认 dry-run）
set -euo pipefail
cd "$(dirname "$0")"
MODE="${1:---dry-run}"
if [ "$MODE" = "--execute" ]; then
  if [ "${R2S2R_ENABLE_REAL_ROBOT:-0}" != "1" ]; then
    echo "安全门禁：真机执行需先设置 R2S2R_ENABLE_REAL_ROBOT=1 并由现场人员确认" >&2
    exit 2
  fi
  python3 controller_runtime.py --execute
else
  python3 controller_runtime.py --dry-run
fi
'''


def _clamp_int(v: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def _clamp_float(v: Any, lo: float, hi: float, default: float) -> float:
    try:
        fv = float(v)
        return max(lo, min(hi, fv))
    except (TypeError, ValueError):
        return default


def normalize_failure_reason(text: Any) -> str | None:
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    low = raw.lower()
    for key in FAILURE_REASONS:
        if key in low:
            return key
    for zh, key in FAILURE_ZH_MAP:
        if zh in raw:
            return key
    return raw[:60]


class DeploymentService:
    def __init__(self, runtime_dir: str | Path, modeling=None, rsi=None, ssh_mgr=None):
        self.runtime_dir = Path(runtime_dir)
        self.deploy_dir = self.runtime_dir / "deploy"
        self.packages_dir = self.deploy_dir / "packages"
        self.packages_dir.mkdir(parents=True, exist_ok=True)
        self.modeling = modeling
        self.rsi = rsi
        self.ssh_mgr = ssh_mgr
        self._lock = threading.RLock()
        self._packages: dict[str, dict[str, Any]] = {}
        self._feedback: list[dict[str, Any]] = []
        self._load()

    # ----------------------------------------------------------- persistence
    def _load(self):
        pfile = self.deploy_dir / "packages.json"
        if pfile.exists():
            try:
                for p in json.loads(pfile.read_text(encoding="utf-8")):
                    if isinstance(p, dict) and p.get("id"):
                        self._packages[p["id"]] = p
            except Exception:
                pass
        ffile = self.deploy_dir / "feedback.json"
        if ffile.exists():
            try:
                data = json.loads(ffile.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._feedback = [x for x in data if isinstance(x, dict)]
            except Exception:
                pass

    def _save_packages(self):
        pfile = self.deploy_dir / "packages.json"
        tmp = pfile.with_suffix(".tmp")
        tmp.write_text(json.dumps(list(self._packages.values()), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(pfile)

    def _save_feedback(self):
        ffile = self.deploy_dir / "feedback.json"
        tmp = ffile.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._feedback, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(ffile)

    # -------------------------------------------------------------- packages
    def list_packages(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [copy.deepcopy(p) for p in self._packages.values()]
        items.sort(key=lambda p: p.get("created_at", 0), reverse=True)
        return items

    def get_package(self, pid: str) -> dict[str, Any]:
        with self._lock:
            if pid not in self._packages:
                raise KeyError(f"部署包不存在: {pid}")
            return copy.deepcopy(self._packages[pid])

    def _resolve_model(self, job_id: str | None) -> dict[str, Any]:
        info = None
        if self.rsi is not None:
            if job_id:
                info = self.rsi.job_model_info(job_id)
            else:
                best = self.rsi.best_completed_job()
                if best is not None:
                    info = self.rsi.job_model_info(best["id"])
        if info is not None:
            params = info.get("params") if info.get("mode") == "skill_params" else None
            return {
                "job_id": info["job"].get("id"),
                "mode": info.get("mode") or "skill_params",
                "params": clamp_params(params or info.get("baseline_params") or DEFAULT_POLICY_PARAMS),
                "weights": info.get("weights"),
                "baseline_weights": info.get("baseline_weights"),
                "heldout_sr": info.get("heldout_sr"),
                "train_sr": info.get("train_sr"),
                "difficulty": info.get("difficulty"),
                "scene_id": info.get("scene_id"),
                "adjustment_notes": info.get("adjustment_notes") or [],
            }
        cfg_params = dict(DEFAULT_POLICY_PARAMS)
        if self.rsi is not None:
            cfg_params = clamp_params(self.rsi.default_config().get("policy_params") or cfg_params)
        return {
            "job_id": None, "mode": "skill_params", "params": cfg_params, "weights": None,
            "baseline_weights": None, "heldout_sr": None, "train_sr": None,
            "difficulty": None, "scene_id": None, "adjustment_notes": [],
        }

    def _scene_layout(self, scene_id: str | None) -> dict[str, Any]:
        if self.modeling is not None and scene_id:
            try:
                proj = self.modeling.get_project(scene_id)
                return {
                    "scene_id": scene_id,
                    "objects": copy.deepcopy(proj.get("objects") or []),
                    "bases": copy.deepcopy(proj.get("bases") or TEMPLATE_BASES),
                    "table_size": proj.get("table_size") or [0.9, 0.7],
                }
            except Exception:
                pass
        return {
            "scene_id": scene_id or "default_lab_twin",
            "objects": copy.deepcopy(TEMPLATE_OBJECTS),
            "bases": copy.deepcopy(TEMPLATE_BASES),
            "table_size": [0.9, 0.7],
        }

    def create_package(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        robot_type = str(body.get("robot_type") or "dual_piper")
        control_hz = _clamp_int(body.get("control_hz"), 5, 100, 20)
        force_limit_n = _clamp_float(body.get("force_limit_n"), 2.0, 80.0, 19.0)
        safety_harness = bool(body.get("safety_harness", True))
        model = self._resolve_model(body.get("job_id"))
        scene_id = body.get("scene_id") or model.get("scene_id") or (
            self.modeling.active_id() if self.modeling is not None else "default_lab_twin"
        )
        layout = self._scene_layout(scene_id)
        layout["robot_type"] = robot_type
        layout["source_job_id"] = model.get("job_id")

        pid = "pkg_" + uuid.uuid4().hex[:8]
        now = time.time()
        pdir = self.packages_dir / pid
        pdir.mkdir(parents=True, exist_ok=True)

        safety = {
            "control_hz": control_hz,
            "force_limit_n": force_limit_n,
            "safety_harness": safety_harness,
            "workspace_bounds": {"x": [-0.42, 0.26], "y": [-0.22, 0.22], "z": [0.035, 0.30]},
            "max_cartesian_step_m": 0.015,
            "max_velocity_mps": round(0.015 * control_hz, 3),
            "episode_timeout_s": 40.0,
            "force_torque_limit_nm": 2.5,
            "note": "默认安全壳：工作空间裁剪 + 单步位移限制 + 接触力估计门控 + 回合超时保护；真机执行需现场授权",
        }
        policy_payload = {
            "mode": model["mode"],
            "params": model["params"],
            "job_id": model.get("job_id"),
            "scene_id": scene_id,
            "heldout_sr": model.get("heldout_sr"),
            "train_sr": model.get("train_sr"),
            "difficulty": model.get("difficulty"),
            "note": "参数化技能状态机（与 MuJoCo 训练一致的 8 维技能超参）",
        }
        weights_payload = {
            "mode": "mlp_es",
            "job_id": model.get("job_id"),
            "heldout_sr": model.get("heldout_sr"),
            "weights": model.get("weights") or [],
            "baseline_weights": model.get("baseline_weights") or [],
            "dims": {"obs": 27, "hidden": 16, "act": 5},
            "note": "MLP 策略权重（mlp_es 模式）；真机执行需配套观测管线",
        }
        files: dict[str, bytes] = {
            "controller_runtime.py": CONTROLLER_RUNTIME_PY.encode("utf-8"),
            "policy_params.json": json.dumps(policy_payload, ensure_ascii=False, indent=2).encode("utf-8"),
            "weights.json": json.dumps(weights_payload, ensure_ascii=False, indent=2).encode("utf-8"),
            "safety_config.json": json.dumps(safety, ensure_ascii=False, indent=2).encode("utf-8"),
            "scene_layout.json": json.dumps(layout, ensure_ascii=False, indent=2).encode("utf-8"),
            "collect_feedback.py": COLLECT_FEEDBACK_PY.encode("utf-8"),
            "deploy_remote.sh": DEPLOY_REMOTE_SH.encode("utf-8"),
            "README.md": self._package_readme(pid, model, scene_id, robot_type, control_hz, force_limit_n, safety_harness).encode("utf-8"),
        }
        for name, content in files.items():
            (pdir / name).write_bytes(content)
        zbytes = self._zip_files(files)
        zpath = self.packages_dir / f"{pid}.zip"
        zpath.write_bytes(zbytes)

        meta = {
            "id": pid,
            "job_id": model.get("job_id"),
            "scene_id": scene_id,
            "robot_type": robot_type,
            "control_hz": control_hz,
            "force_limit_n": force_limit_n,
            "safety_harness": safety_harness,
            "created_at": now,
            "download_url": f"/api/deploy/packages/{pid}/download",
            "status": "ready",
            "mode": model["mode"],
            "heldout_sr": model.get("heldout_sr"),
        }
        with self._lock:
            self._packages[pid] = meta
            self._save_packages()
        return copy.deepcopy(meta)

    @staticmethod
    def _zip_files(files: dict[str, bytes]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, content in files.items():
                zf.writestr(name, content)
        return buf.getvalue()

    def _package_readme(self, pid: str, model: dict[str, Any], scene_id: str, robot_type: str,
                        control_hz: int, force_limit_n: float, safety_harness: bool) -> str:
        params = model.get("params") or {}
        lines = [
            f"# R2S2R 真机部署包 · {pid}",
            "",
            f"- 来源训练任务: {model.get('job_id') or '（无任务，使用默认/当前配置参数）'}",
            f"- 场景: {scene_id} · 机器人: {robot_type} · 控制频率: {control_hz} Hz",
            f"- 模型模式: {model.get('mode')} · heldout SR: {model.get('heldout_sr')}",
            f"- 安全壳: {'开启' if safety_harness else '关闭'} · 力上限: {force_limit_n} N",
            "",
            "## 文件清单",
            "- `controller_runtime.py`: 可独立运行的控制运行时（仅标准库，默认 `--dry-run`）",
            "- `policy_params.json` / `weights.json`: 策略参数或 MLP 权重",
            "- `safety_config.json`: 安全壳阈值（工作空间、单步位移、力上限、超时）",
            "- `scene_layout.json`: 场景物体布局（米制）",
            "- `collect_feedback.py`: 生成真机反馈 JSON 供平台再优化",
            "- `deploy_remote.sh`: 远端执行脚本（默认 dry-run）",
            "",
            "## 技能参数（skill_params）",
        ]
        for k, v in params.items():
            lines.append(f"- `{k}` = {v}")
        lines += [
            "",
            "## 安全使用流程",
            "1. 先在目标主机跑 dry-run（不会连接机械臂）：",
            "   ```bash",
            "   python3 controller_runtime.py --dry-run",
            "   ```",
            "   输出 JSON 包含 20 步模拟动作、步长、估计接触力与安全壳 violations。",
            "2. 真机执行前必须由现场人员确认急停可用，并在 `controller_runtime.py` 中实现",
            "   `send_joint_command` 硬件出口（默认 raise RuntimeError 拒绝发送运动指令）。",
            "3. 执行需要显式环境变量：`R2S2R_ENABLE_REAL_ROBOT=1 python3 controller_runtime.py --execute`。",
            "4. 运行后把结果上传反馈：",
            "   ```bash",
            "   python3 collect_feedback.py --success false --failure-reason grasp_fail --notes '第3次打滑'",
            "   # 然后在平台 POST /api/deploy/reoptimize 触发新一轮 RSI 训练",
            "   ```",
            "",
            "## 安全壳检查项",
            "- 工作空间裁剪（x∈[-0.42,0.26], y∈[-0.22,0.22], z∈[0.035,0.30] m）",
            "- 单步笛卡尔位移 ≤ 0.015 m（等效限速）",
            "- 接触/夹持力估计 ≤ 力上限",
            "- 回合超时保护（40 s）",
            "",
        ]
        if model.get("adjustment_notes"):
            lines.append("## 真机反馈修正记录")
            for n in model["adjustment_notes"]:
                lines.append(f"- {n}")
            lines.append("")
        return "\n".join(lines)

    def package_zip_bytes(self, pid: str) -> bytes:
        with self._lock:
            if pid not in self._packages:
                raise KeyError(f"部署包不存在: {pid}")
        zpath = self.packages_dir / f"{pid}.zip"
        if zpath.exists():
            return zpath.read_bytes()
        pdir = self.packages_dir / pid
        files = {p.name: p.read_bytes() for p in pdir.iterdir() if p.is_file()}
        if not files:
            raise KeyError(f"部署包文件缺失: {pid}")
        return self._zip_files(files)

    # --------------------------------------------------------------- remote
    def _require_ssh(self):
        if self.ssh_mgr is None:
            raise RuntimeError("SSH 管理器未配置")
        return self.ssh_mgr

    def preflight(self, package_id: str, host_id: str) -> dict[str, Any]:
        self.get_package(package_id)
        ssh = self._require_ssh()
        cli = None
        cmd = (
            "echo __UNAME__$(uname -a 2>&1); echo __PY__$(python3 --version 2>&1); "
            "(sh -c 'ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null' || true) | sed 's/^/__SERIAL__/'; "
            "echo __DISK__$(df -Pm /tmp 2>/dev/null | awk 'NR==2{print $4}')"
        )
        try:
            cli = ssh.connect(host_id)
            _, stdout, stderr = cli.exec_command(cmd, timeout=25)
            out = stdout.read().decode("utf-8", "ignore")
            err = stderr.read().decode("utf-8", "ignore")
            report: dict[str, Any] = {
                "host_id": host_id, "package_id": package_id, "checked_at": time.time(),
                "uname": "", "python_version": "", "serial_devices": [], "disk_free_mb": None,
                "read_only_checks": True,
            }
            for line in out.splitlines():
                line = line.strip()
                if line.startswith("__UNAME__"):
                    report["uname"] = line[9:].strip()
                elif line.startswith("__PY__"):
                    report["python_version"] = line[6:].strip()
                elif line.startswith("__SERIAL__"):
                    dev = line[10:].strip()
                    if dev:
                        report["serial_devices"].append(dev)
                elif line.startswith("__DISK__"):
                    raw = line[8:].strip()
                    if raw.isdigit():
                        report["disk_free_mb"] = int(raw)
            raw_tail = (out + ("\n[stderr]\n" + err if err.strip() else ""))[-2000:]
            return {"ok": True, "report": report, "raw_tail": raw_tail}
        except Exception as e:
            return {"ok": False, "error": str(e)[:400], "report": {}, "raw_tail": ""}
        finally:
            if cli is not None:
                try:
                    cli.close()
                except Exception:
                    pass

    def dispatch(self, package_id: str, host_id: str, confirm: bool = False, mode: str = "dry_run") -> dict[str, Any]:
        if confirm is not True:
            raise PermissionError("安全门禁：需显式 confirm=true")
        pkg = self.get_package(package_id)
        zbytes = self.package_zip_bytes(package_id)
        ssh = self._require_ssh()
        effective_mode = "dry_run"
        if mode == "execute" and os.environ.get("R2S2R_ALLOW_REAL_DISPATCH") == "1":
            effective_mode = "execute"
        remote_zip = f"/tmp/r2s2r_deploy_{package_id}.zip"
        remote_dir = f"/tmp/r2s2r_deploy_{package_id}"
        cli = None
        try:
            cli = ssh.connect(host_id)
            sftp = cli.open_sftp()
            try:
                with sftp.file(remote_zip, "wb") as f:
                    f.write(zbytes)
            finally:
                try:
                    sftp.close()
                except Exception:
                    pass
            if effective_mode == "execute":
                run_cmd = f"cd {shlex.quote(remote_dir)} && R2S2R_ENABLE_REAL_ROBOT=1 python3 controller_runtime.py --execute"
            else:
                run_cmd = f"cd {shlex.quote(remote_dir)} && python3 controller_runtime.py --dry-run"
            cmd = (
                f"rm -rf {shlex.quote(remote_dir)} && mkdir -p {shlex.quote(remote_dir)} && "
                f"python3 -m zipfile -e {shlex.quote(remote_zip)} {shlex.quote(remote_dir)} && " + run_cmd
            )
            _, stdout, stderr = cli.exec_command(cmd, timeout=120)
            out = stdout.read().decode("utf-8", "ignore")
            err = stderr.read().decode("utf-8", "ignore")
            exit_code = None
            try:
                ch = getattr(stdout, "channel", None)
                if ch is not None and hasattr(ch, "recv_exit_status"):
                    exit_code = int(ch.recv_exit_status())
            except Exception:
                exit_code = None
            combined = out + (("\n[stderr]\n" + err) if err.strip() else "")
            tail = combined[-4000:]
            ok = (exit_code in (None, 0)) and ("Traceback (most recent call last)" not in combined)
            return {
                "ok": bool(ok), "mode": effective_mode, "output_tail": tail,
                "exit_code": exit_code, "package_id": package_id, "host_id": host_id,
                "robot_type": pkg.get("robot_type"),
                "remote_dir": remote_dir,
            }
        except Exception as e:
            return {"ok": False, "mode": effective_mode, "output_tail": "", "error": str(e)[:400]}
        finally:
            if cli is not None:
                try:
                    cli.close()
                except Exception:
                    pass

    def stop_remote(self, host_id: str) -> dict[str, Any]:
        ssh = self._require_ssh()
        program = (
            "import glob,os,signal\n"
            "killed=[]\n"
            "me=os.getpid()\n"
            "for p in glob.glob('/proc/[0-9]*'):\n"
            "    try:\n"
            "        pid=int(p.rsplit('/',1)[1])\n"
            "        if pid==me: continue\n"
            "        with open(p+'/cmdline','rb') as f:\n"
            "            parts=f.read().split(b'\\x00')\n"
            "        args=[x.decode('utf-8','ignore') for x in parts if x]\n"
            "        if len(args)>=2 and os.path.basename(args[0]).startswith('python') and any(os.path.basename(a)=='controller_runtime.py' for a in args[1:]):\n"
            "            os.kill(pid, signal.SIGTERM)\n"
            "            killed.append(pid)\n"
            "    except Exception:\n"
            "        pass\n"
            "print('__KILLED__'+','.join(str(x) for x in killed))\n"
        )
        cmd = "python3 -c " + shlex.quote(program)
        cli = None
        try:
            cli = ssh.connect(host_id)
            _, stdout, stderr = cli.exec_command(cmd, timeout=25)
            out = stdout.read().decode("utf-8", "ignore")
            err = stderr.read().decode("utf-8", "ignore")
            killed: list[int] = []
            for line in out.splitlines():
                if line.startswith("__KILLED__"):
                    raw = line[10:].strip()
                    killed = [int(x) for x in raw.split(",") if x.strip().isdigit()]
            return {"ok": True, "killed": killed, "output_tail": (out + err)[-1500:]}
        except Exception as e:
            return {"ok": False, "error": str(e)[:400]}
        finally:
            if cli is not None:
                try:
                    cli.close()
                except Exception:
                    pass

    # -------------------------------------------------------------- feedback
    def _summarize(self) -> dict[str, Any]:
        with self._lock:
            items = list(self._feedback)
        total_trials = 0
        ok_trials = 0
        fail_counts: dict[str, int] = {}
        for it in items:
            recs = it.get("records") or []
            if recs:
                for r in recs:
                    if not isinstance(r, dict):
                        continue
                    total_trials += 1
                    if r.get("success"):
                        ok_trials += 1
                    else:
                        reason = normalize_failure_reason(r.get("failure_reason") or r.get("reason")) or it.get("failure_reason") or "unknown"
                        fail_counts[reason] = fail_counts.get(reason, 0) + 1
            else:
                total_trials += 1
                if it.get("success"):
                    ok_trials += 1
                else:
                    reason = normalize_failure_reason(it.get("failure_reason")) or "unknown"
                    fail_counts[reason] = fail_counts.get(reason, 0) + 1
        top_failure = None
        if fail_counts:
            top_failure = sorted(fail_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        return {
            "total": total_trials,
            "items": len(items),
            "success_rate": round(ok_trials / total_trials, 4) if total_trials else 0.0,
            "top_failure": top_failure,
            "failure_counts": fail_counts,
        }

    def list_feedback(self) -> dict[str, Any]:
        with self._lock:
            items = [copy.deepcopy(x) for x in self._feedback]
        items.sort(key=lambda x: x.get("timestamp", 0), reverse=True)
        return {"items": items, "summary": self._summarize()}

    def add_feedback(self, payload: dict[str, Any], source: str = "manual") -> dict[str, Any]:
        payload = payload or {}
        records_in = payload.get("records")
        records: list[dict[str, Any]] = []
        if isinstance(records_in, list):
            for r in records_in:
                if not isinstance(r, dict):
                    continue
                try:
                    success = bool(r.get("success"))
                except Exception:
                    success = False
                records.append({
                    "success": success,
                    "failure_reason": normalize_failure_reason(r.get("failure_reason") or r.get("reason")),
                    "notes": str(r.get("notes") or "")[:500],
                })
        explicit_success = payload.get("success")
        explicit_reason = normalize_failure_reason(payload.get("failure_reason"))
        notes = str(payload.get("notes") or "")
        if records:
            ok = sum(1 for r in records if r["success"])
            rate = ok / max(1, len(records))
            success = bool(explicit_success) if explicit_success is not None else (rate >= 0.5)
            if explicit_reason is None:
                reasons = [r["failure_reason"] for r in records if (not r["success"]) and r["failure_reason"]]
                explicit_reason = max(set(reasons), key=reasons.count) if reasons else None
        else:
            success = bool(explicit_success)
        item = {
            "id": "fb_" + uuid.uuid4().hex[:8],
            "timestamp": time.time(),
            "source": source,
            "success": bool(success),
            "failure_reason": explicit_reason,
            "notes": notes[:2000],
            "records_count": len(records),
            "records": records[:200],
        }
        with self._lock:
            self._feedback.append(item)
            self._save_feedback()
        return {"item": copy.deepcopy(item), "summary": self._summarize()}

    def add_feedback_file(self, filename: str, data: bytes, notes: str = "") -> dict[str, Any]:
        text = data.decode("utf-8-sig", "ignore").strip()
        records: list[dict[str, Any]] = []
        payload: dict[str, Any] = {"notes": notes}
        parsed_ok = False
        try:
            obj = json.loads(text)
            parsed_ok = True
            if isinstance(obj, list):
                records = obj
            elif isinstance(obj, dict):
                if isinstance(obj.get("records"), list):
                    records = obj["records"]
                    payload.update({k: v for k, v in obj.items() if k in ("success", "failure_reason", "notes")})
                elif any(k in obj for k in ("success", "failure_reason", "result")):
                    payload.update(obj)
                else:
                    records = [obj]
        except Exception:
            parsed_ok = False
        if not parsed_ok:
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        records.append(obj)
                except Exception:
                    continue
        if records:
            payload["records"] = records
        if notes and not payload.get("notes"):
            payload["notes"] = notes
        return self.add_feedback(payload, source=f"upload:{filename[:80]}")

    # ----------------------------------------------------------- reoptimize
    def reoptimize(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        if self.rsi is None:
            raise RuntimeError("进化引擎未配置，无法启动再优化训练")
        cfg = self.rsi.default_config()
        generations = _clamp_int(body.get("generations") or 10, 1, 60, 10)
        pop_size = _clamp_int(body.get("pop_size") or cfg.get("pop_size", 12), 2, 32, 12)
        summary = self._summarize()
        failure_counts = summary.get("failure_counts") or {}
        top = summary.get("top_failure")
        params = clamp_params(cfg.get("policy_params") or DEFAULT_POLICY_PARAMS)
        difficulty = cfg.get("difficulty", "medium")
        mutation_scale = float(cfg.get("mutation_scale", 0.08))
        focus_hint = None
        notes: list[str] = []

        if summary.get("total", 0) == 0:
            notes.append("暂无真机反馈记录：按当前默认配置与难度启动新一轮训练")
        else:
            sr = float(summary.get("success_rate", 0.0))
            total_fail = sum(failure_counts.values())
            if top == "grasp_fail":
                old = params["grasp_z"]
                params["grasp_z"] = max(PARAM_BOUNDS["grasp_z"][0], round(old - 0.004, 4))
                old_gc = params["grip_close"]
                params["grip_close"] = max(0.0, round(old_gc - 0.05, 3))
                difficulty = "hard"
                focus_hint = "grasp_fail"
                notes.append(
                    f"真机反馈中 grasp_fail 最多（{failure_counts.get('grasp_fail', 0)}/{total_fail}，整体成功率 {sr:.2f}）："
                    f"初始 grasp_z 由 {old:.4f} m 下调到 {params['grasp_z']:.4f} m（更贴近桌面抓取高度），"
                    f"grip_close 由 {old_gc:.2f} 收紧到 {params['grip_close']:.2f}；训练难度提升为 hard，"
                    "并在变异中加大 grasp_z/grip_close/grasp_dist/xy_gain 的定向扰动权重"
                )
            elif top == "miss_basket":
                old_rz = params["release_z"]
                params["release_z"] = max(PARAM_BOUNDS["release_z"][0], round(old_rz - 0.010, 4))
                old_xy = params["xy_gain"]
                params["xy_gain"] = max(PARAM_BOUNDS["xy_gain"][0], round(old_xy * 0.85, 3))
                old_pl = params["place_z"]
                params["place_z"] = min(PARAM_BOUNDS["place_z"][1], round(old_pl + 0.01, 4))
                difficulty = "hard"
                focus_hint = "miss_basket"
                notes.append(
                    f"真机反馈中 miss_basket 最多（{failure_counts.get('miss_basket', 0)}/{total_fail}，整体成功率 {sr:.2f}）："
                    f"释放高度 release_z 由 {old_rz:.4f} 降到 {params['release_z']:.4f} m、"
                    f"xy_gain 由 {old_xy:.2f} 降到 {params['xy_gain']:.2f}（降低摆动/碰撞篮筐风险）、"
                    f"抬升高度 place_z 提高到 {params['place_z']:.4f} m；难度提升为 hard，"
                    "变异重点偏向 lift_z/place_z/release_z/xy_gain"
                )
            elif top == "oob":
                old_lift = params["lift_z"]
                params["lift_z"] = max(PARAM_BOUNDS["lift_z"][0], round(old_lift - 0.02, 4))
                old_hover = params["hover_z"]
                params["hover_z"] = max(PARAM_BOUNDS["hover_z"][0], round(old_hover - 0.01, 4))
                difficulty = "medium"
                focus_hint = "oob"
                notes.append(
                    f"真机反馈中 oob（越界/撞出台面）最多（{failure_counts.get('oob', 0)}/{total_fail}）："
                    f"下调 lift_z {old_lift:.4f}→{params['lift_z']:.4f} m、hover_z {old_hover:.4f}→{params['hover_z']:.4f} m，"
                    "难度保持 medium 并加强安全边界附近的定向变异"
                )
            elif top == "timeout":
                old_xy = params["xy_gain"]
                params["xy_gain"] = min(PARAM_BOUNDS["xy_gain"][1], round(old_xy * 1.25, 3))
                old_hover = params["hover_z"]
                params["hover_z"] = max(PARAM_BOUNDS["hover_z"][0], round(old_hover - 0.01, 4))
                difficulty = "medium"
                focus_hint = "timeout"
                notes.append(
                    f"真机反馈中 timeout 最多（{failure_counts.get('timeout', 0)}/{total_fail}）："
                    f"提高 xy_gain {old_xy:.2f}→{params['xy_gain']:.2f} 加快趋近速度、"
                    f"降低 hover_z 到 {params['hover_z']:.4f} m 缩短动作时长，难度保持 medium"
                )
            else:
                notes.append(
                    f"真机反馈主要失败类型为 {top or '未分类'}（整体成功率 {sr:.2f}），未匹配内置物理归因映射；"
                    "保持初始技能参数，提高变异探索幅度并让失败分布统计在训练中自动调整方向"
                )
                mutation_scale = min(0.25, round(mutation_scale * 1.2, 4))

            if sr >= 0.8:
                if difficulty != "hard":
                    difficulty = "hard"
                mutation_scale = min(0.25, round(mutation_scale * 1.15, 4))
                notes.append(
                    f"真机成功率达到 {sr:.2f}（≥0.8），自动提升训练难度为 {difficulty} 并将变异尺度调整为 {mutation_scale:.4f}，继续挖掘鲁棒性"
                )
            if len(failure_counts) > 1:
                dist_txt = "、".join(f"{k}:{v}" for k, v in sorted(failure_counts.items(), key=lambda kv: -kv[1]))
                notes.append(f"反馈失败分布：{dist_txt}；次要失败类型会在每代失败统计中持续获得定向变异偏置")
            if body.get("generations_note"):
                notes.append(f"用户备注：{str(body['generations_note'])[:200]}")

        # persist the adjusted prior as default config so future manual runs inherit it
        try:
            self.rsi.update_default_config({
                "policy_params": params,
                "difficulty": difficulty,
                "mutation_scale": mutation_scale,
            })
        except Exception:
            pass
        job = self.rsi.create_job({
            "name": f"真机反馈再优化 · {top or '综合'}",
            "generations": generations,
            "pop_size": pop_size,
            "difficulty": difficulty,
            "policy_params": params,
            "mutation_scale": mutation_scale,
            "focus_hint": focus_hint,
            "source": "feedback_reoptimize",
            "adjustment_notes": notes,
            "task_nl": "把方块放进篮子（真机反馈再优化）",
        })
        return {"job": job, "feedback_summary": summary, "adjustment_notes": notes}
