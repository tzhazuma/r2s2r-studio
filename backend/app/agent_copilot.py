# -*- coding: utf-8 -*-
"""Backend tool-calling Copilot agent.

Talks to any OpenAI-compatible ``/chat/completions`` endpoint with native
``tools`` function calling; when an endpoint rejects ``tools`` (HTTP 400/422)
it retries without ``tools`` and falls back to a JSON-block protocol
```json {"tool": "...", "args": {...}}``` inside the assistant text.

API keys and extra headers live only in process memory (never persisted).
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from .twin_core.twin_env import DEFAULT_POLICY_PARAMS, PARAM_BOUNDS, PARAM_ORDER, clamp_params

MEM_PROFILES = {
    "opencode-deepseek-flash": {
        "id": "opencode-deepseek-flash",
        "name": "OpenCode Go · DeepSeek V4.1 Flash",
        "kind": "api",
        "base_url": "https://opencode.ai/zen/go/v1",
        "model": "deepseek-v4.1-flash",
        "builtin": True,
    },
    "local-openai": {
        "id": "local-openai",
        "name": "本地 OpenAI 兼容端点",
        "kind": "api",
        "base_url": "http://127.0.0.1:18010/v1",
        "model": "m",
        "builtin": True,
    },
    "custom-api": {
        "id": "custom-api",
        "name": "自定义 OpenAI 兼容 API",
        "kind": "api",
        "base_url": "",
        "model": "",
        "builtin": True,
    },
}

PARAM_DESCRIPTIONS = {
    "hover_z": "抓取前悬停高度（米），范围 0.12–0.26，默认 0.19",
    "grasp_z": "抓取时 TCP 目标高度（米），范围 0.022–0.080，默认 0.048；降低 1.5cm 即 grasp_z_delta=-0.015",
    "lift_z": "抓取后抬升高度（米），范围 0.16–0.28，默认 0.22",
    "place_z": "释放后抬离确认高度（米），范围 0.09–0.24，默认 0.14",
    "xy_gain": "水平位置伺服增益（无量纲），范围 0.35–2.0，默认 1.0；过高会追逐感知噪声",
    "grip_close": "夹爪闭合指令（0=全闭，1=全开），范围 0.0–0.6，默认 0.2",
    "grasp_dist": "抓取/放置到位判定阈值（米），范围 0.015–0.10，默认 0.06",
    "release_z": "在篮筐上方的释放高度（米），范围 0.06–0.22，默认 0.12",
}


def _fn_tool(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


TOOLS: list[dict[str, Any]] = [
    _fn_tool(
        "get_platform_overview",
        "只读查询平台现状：当前激活场景、默认训练配置、最近训练任务与最佳模型、部署包数量、真机反馈汇总。",
        {},
    ),
    _fn_tool(
        "start_modeling",
        "启动 Real2Sim 自动建模：根据自然语言描述生成/修改桌面双臂场景（含积木与白色篮子）。可传已有 project_id 修改该场景。",
        {
            "name": {"type": "string", "description": "新场景名称"},
            "description": {"type": "string", "description": "自然语言场景描述，如“左边放一个红方块，右边放一个蓝盒子，中间放篮子”"},
            "project_id": {"type": "string", "description": "可选：已有场景 ID（传入则在其上修改）"},
        },
    ),
    _fn_tool(
        "modify_twin_scene",
        "修改场景物体布局并实时重算 MJCF、重渲染预览。支持结构化 update/add/remove/container_pos，或自然语言 instruction（如“把黄块往左移 5cm”）。",
        {
            "project_id": {"type": "string", "description": "可选，默认当前激活场景"},
            "instruction": {"type": "string", "description": "自然语言编辑指令"},
            "update": {"type": "array", "items": {"type": "object"}, "description": "[{name, pos?, size?, rgba?, label?}]"},
            "add": {"type": "array", "items": {"type": "object"}, "description": "[{name, pos?, size?, rgba?, label?}]"},
            "remove": {"type": "array", "items": {"type": "string"}, "description": "要删除的物体名列表"},
            "container_pos": {"type": "array", "items": {"type": "number"}, "description": "篮子新的 [x, y] 位置（米）"},
        },
    ),
    _fn_tool(
        "update_default_config",
        "深合并修改默认训练配置（mode/difficulty/generations/pop_size/heldout_seeds/mutation_scale/policy_params）。",
        {"patch": {"type": "object", "description": "要合并的配置字段"}},
        ["patch"],
    ),
    _fn_tool(
        "modify_policy_model",
        "修改策略模型参数或训练超参。params_patch 支持绝对键（如 {\"grasp_z\": 0.04}）与增量键（如 {\"grasp_z_delta\": -0.015} 表示降低 1.5cm）。修改后更新默认配置并返回修改前后对照表；restart_training=true 时立即按新参数启动训练。",
        {
            "target": {"type": "string", "enum": ["skill_policy", "mlp_policy", "harness"], "description": "skill_policy（默认，技能参数）/mlp_policy/harness（训练超参）"},
            "params_patch": {"type": "object", "description": "参数补丁，支持 grasp_z 等绝对键和 grasp_z_delta 等增量键"},
            "explanation": {"type": "string", "description": "修改原因"},
            "restart_training": {"type": "boolean", "description": "是否立即用新参数启动训练"},
        },
        ["params_patch"],
    ),
    _fn_tool(
        "start_evolution_training",
        "启动 MuJoCo 仿真 RSI 自进化训练任务（真实物理 rollout，精英保留 + 失败模式定向变异 + 固定 heldout 验证）。",
        {
            "task_nl": {"type": "string", "description": "任务描述，默认“把方块放进篮子”"},
            "mode": {"type": "string", "enum": ["skill_params", "mlp_es"]},
            "difficulty": {"type": "string", "enum": ["easy", "medium", "hard"]},
            "generations": {"type": "integer"},
            "pop_size": {"type": "integer"},
            "scene_id": {"type": "string"},
            "policy_params": {"type": "object", "description": "可选覆盖初始技能参数"},
            "focus_hint": {"type": "string", "description": "可选：主导失败类型（grasp_fail/miss_basket/oob/timeout），用于定向变异"},
        },
    ),
    _fn_tool(
        "get_training_status",
        "查询训练任务状态与历史（不传 job_id 则返回最新任务）。",
        {"job_id": {"type": "string"}},
    ),
    _fn_tool(
        "set_live_sim_view",
        "切换实时仿真画面：mode=best/baseline/compare，camera=persp/topcam，可指定 job_id。",
        {
            "mode": {"type": "string", "enum": ["best", "baseline", "compare"]},
            "camera": {"type": "string", "enum": ["persp", "topcam"]},
            "job_id": {"type": "string"},
        },
    ),
    _fn_tool(
        "create_deployment",
        "为最佳/指定训练任务生成真机部署包（默认 dual_piper，含 controller_runtime.py 默认 dry-run、安全壳配置、反馈采集脚本）。",
        {
            "job_id": {"type": "string", "description": "可选，默认最佳已完成任务"},
            "robot_type": {"type": "string"},
        },
    ),
    _fn_tool(
        "ingest_feedback_and_evolve",
        "录入真机反馈（结构化列表或自然语言说明，如“第2次抓取打滑失败”）并自动启动一轮反馈再优化 RSI 训练。",
        {
            "feedback": {"type": "array", "items": {"type": "object"}, "description": "[{success: bool, failure_reason?: grasp_fail|miss_basket|oob|timeout, notes?: str}]"},
            "feedback_text": {"type": "string", "description": "自然语言反馈说明"},
            "notes": {"type": "string"},
            "generations": {"type": "integer"},
            "pop_size": {"type": "integer"},
        },
    ),
]

TOOL_NAMES = [t["function"]["name"] for t in TOOLS]


def _shrink(obj: Any, depth: int = 0) -> Any:
    """Shrink tool results before feeding them back to the LLM."""
    if depth > 3:
        return "..."
    if isinstance(obj, dict):
        out = {}
        for k, v in list(obj.items())[:30]:
            if isinstance(v, list) and len(v) > 6:
                out[k] = {"_list_len": len(v), "first": _shrink(v[0], depth + 1) if v else None}
            elif isinstance(v, str) and len(v) > 400:
                out[k] = v[:400] + "…"
            else:
                out[k] = _shrink(v, depth + 1)
        return out
    if isinstance(obj, list):
        if len(obj) > 6:
            return {"_list_len": len(obj), "first": _shrink(obj[0], depth + 1) if obj else None}
        return [_shrink(x, depth + 1) for x in obj]
    if isinstance(obj, str) and len(obj) > 400:
        return obj[:400] + "…"
    return obj


def _normalize_failure_text(text: str) -> str | None:
    low = (text or "").lower()
    if any(k in low for k in ("grasp_fail", "抓空", "没抓住", "抓取失败", "打滑", "滑落", "抓偏")):
        return "grasp_fail"
    if any(k in low for k in ("miss_basket", "掉出", "没进篮", "放偏", "篮外", "掉落")):
        return "miss_basket"
    if any(k in low for k in ("oob", "越界", "撞台", "撞出")):
        return "oob"
    if any(k in low for k in ("timeout", "超时")):
        return "timeout"
    return None


class AgentService:
    def __init__(self, runtime_dir: str | Path, modeling=None, rsi=None, deploy=None):
        self.runtime_dir = Path(runtime_dir)
        self.agent_dir = self.runtime_dir / "agent"
        self.agent_dir.mkdir(parents=True, exist_ok=True)
        self.modeling = modeling
        self.rsi = rsi
        self.deploy = deploy
        self._lock = threading.RLock()
        self._profiles: dict[str, dict[str, Any]] = {}
        self._keys: dict[str, str] = {}
        self._headers: dict[str, dict[str, str]] = {}
        self._sessions: dict[str, list[dict[str, Any]]] = {}
        self._load_profiles()

    # -------------------------------------------------------------- profiles
    def _profiles_file(self) -> Path:
        return self.agent_dir / "profiles.json"

    def _load_profiles(self):
        f = self._profiles_file()
        env_local = os.environ.get("R2S2R_LOCAL_LLM_BASE_URL", "").strip()
        disk: list[dict[str, Any]] = []
        if f.exists():
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    disk = [d for d in data if isinstance(d, dict) and d.get("id")]
            except Exception:
                disk = []
        for pid, base in MEM_PROFILES.items():
            prof = copy.deepcopy(base)
            if pid == "local-openai" and env_local:
                prof["base_url"] = env_local
            self._profiles[pid] = prof
        if env_local:
            self._profiles["local-openai"]["base_url"] = env_local
        for d in disk:
            pid = str(d["id"])
            if pid in self._profiles:
                for k in ("name", "kind", "base_url", "model"):
                    if k in d and d[k] is not None:
                        self._profiles[pid][k] = d[k]
            else:
                self._profiles[pid] = {
                    "id": pid,
                    "name": d.get("name") or pid,
                    "kind": d.get("kind") or "api",
                    "base_url": d.get("base_url") or "",
                    "model": d.get("model") or "",
                    "builtin": False,
                }
        if env_local:
            self._profiles["local-openai"]["base_url"] = env_local
        self._save_profiles()

    def _save_profiles(self):
        # never persist api_key / extra_headers (memory only)
        data = []
        for p in self._profiles.values():
            data.append({
                "id": p["id"], "name": p.get("name") or p["id"], "kind": p.get("kind") or "api",
                "base_url": p.get("base_url") or "", "model": p.get("model") or "",
                "builtin": bool(p.get("builtin")),
            })
        f = self._profiles_file()
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(f)

    def _effective_key(self, pid: str) -> str | None:
        k = self._keys.get(pid)
        if k:
            return k
        if pid == "opencode-deepseek-flash":
            env_key = os.environ.get("OPENCODE_API_KEY", "").strip()
            return env_key or None
        return None

    def _public_profile(self, pid: str) -> dict[str, Any]:
        p = self._profiles[pid]
        return {
            "id": pid,
            "name": p.get("name") or pid,
            "kind": p.get("kind") or "api",
            "base_url": p.get("base_url") or "",
            "model": p.get("model") or "",
            "has_key": bool(self._effective_key(pid)),
            "has_headers": bool(self._headers.get(pid)),
            "builtin": bool(p.get("builtin")),
        }

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            order = list(MEM_PROFILES.keys()) + [k for k in self._profiles if k not in MEM_PROFILES]
            return [self._public_profile(pid) for pid in order if pid in self._profiles]

    def _apply_profile_update(self, pid: str, body: dict[str, Any]):
        p = self._profiles[pid]
        for k in ("name", "kind", "base_url", "model"):
            if k in body and body[k] is not None:
                p[k] = str(body[k])
        api_key = body.get("api_key")
        if isinstance(api_key, str) and api_key.strip():
            self._keys[pid] = api_key.strip()
        extra_headers = body.get("extra_headers")
        if isinstance(extra_headers, dict):
            cleaned = {str(k): str(v) for k, v in extra_headers.items() if str(k).strip()}
            self._headers[pid] = cleaned
        self._save_profiles()

    def create_profile(self, body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        with self._lock:
            pid = "prof_" + uuid.uuid4().hex[:8]
            self._profiles[pid] = {
                "id": pid,
                "name": str(body.get("name") or "自定义配置"),
                "kind": str(body.get("kind") or "api"),
                "base_url": str(body.get("base_url") or ""),
                "model": str(body.get("model") or ""),
                "builtin": False,
            }
            self._apply_profile_update(pid, body)
            return self._public_profile(pid)

    def update_profile(self, pid: str, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if pid not in self._profiles:
                raise KeyError(f"模型配置不存在: {pid}")
            self._apply_profile_update(pid, body or {})
            return self._public_profile(pid)

    # ------------------------------------------------------------ HTTP layer
    @staticmethod
    def _candidate_urls(base_url: str) -> list[str]:
        base = (base_url or "").strip().rstrip("/")
        if not base:
            return []
        if base.endswith("/chat/completions"):
            return [base]
        if base.endswith("/v1"):
            return [base + "/chat/completions"]
        return [base + "/chat/completions", base + "/v1/chat/completions"]

    def _post_chat(self, base_url: str, model: str, messages: list[dict[str, Any]],
                   api_key: str | None = None, extra_headers: dict[str, str] | None = None,
                   tools: list[dict[str, Any]] | None = None, temperature: float = 0.2,
                   max_tokens: int = 1200, timeout: float = 120.0) -> tuple[dict[str, Any], str, bool]:
        urls = self._candidate_urls(base_url)
        if not urls:
            raise ValueError("base_url 未配置")
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if extra_headers:
            for k, v in extra_headers.items():
                headers[str(k)] = str(v)
        if "opencode.ai" in (base_url or "") and "x-opencode-session" not in {k.lower() for k in headers}:
            import os as _os
            _sess = _os.environ.get("OPENCODE_SESSION", "").strip()
            if _sess:
                headers["x-opencode-session"] = _sess
        payload: dict[str, Any] = {
            "model": model or "m",
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        use_tools = bool(tools)
        if use_tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        last_err: Exception | None = None
        tool_retry_done = False
        for url in urls:
            for _ in range(3):
                body = dict(payload)
                if not use_tools:
                    body.pop("tools", None)
                    body.pop("tool_choice", None)
                try:
                    with httpx.Client(timeout=timeout, trust_env=False) as client:
                        resp = client.post(url, json=body, headers=headers)
                except Exception as e:
                    last_err = e
                    break
                if resp.status_code == 404:
                    last_err = RuntimeError(f"404 {url}")
                    break
                if resp.status_code in (400, 422) and use_tools and not tool_retry_done:
                    # some local endpoints reject tools: retry once without tools
                    use_tools = False
                    tool_retry_done = True
                    continue
                if resp.status_code >= 400:
                    text = ""
                    try:
                        text = resp.text or ""
                    except Exception:
                        pass
                    if not text:
                        try:
                            text = json.dumps(resp.json(), ensure_ascii=False)
                        except Exception:
                            text = ""
                    raise RuntimeError(f"LLM 返回 HTTP {resp.status_code}: {str(text)[:300]}")
                try:
                    data = resp.json()
                except Exception as e:
                    raise RuntimeError(f"LLM 响应不是合法 JSON: {str(e)[:160]}")
                return data, url, use_tools
        raise RuntimeError(f"无法连接 LLM 端点：{last_err}")

    # -------------------------------------------------------------- overview
    def _snapshot(self) -> dict[str, Any]:
        active_twin = "default_lab_twin"
        if self.modeling is not None:
            try:
                active_twin = self.modeling.active_id()
            except Exception:
                pass
        running_jobs = 0
        best_sr = None
        if self.rsi is not None:
            try:
                jobs = self.rsi.list_jobs()
                running_jobs = sum(1 for j in jobs if j.get("status") == "running")
                srs = [(j.get("best") or {}).get("heldout_sr") for j in jobs]
                srs = [s for s in srs if isinstance(s, (int, float))]
                if srs:
                    best_sr = round(max(srs), 4)
            except Exception:
                pass
        return {"active_twin": active_twin, "running_jobs": running_jobs, "best_job_sr": best_sr}

    # ---------------------------------------------------------- system prompt
    def _system_prompt(self) -> str:
        cfg = {}
        if self.rsi is not None:
            try:
                cfg = self.rsi.default_config()
            except Exception:
                cfg = {}
        params = cfg.get("policy_params") or DEFAULT_POLICY_PARAMS
        active_id = self.modeling.active_id() if self.modeling is not None else "default_lab_twin"
        try:
            active_proj = self.modeling.get_project(active_id) if self.modeling is not None else {}
        except Exception:
            active_proj = {}
        obj_names = [o.get("name") for o in (active_proj.get("objects") or [])]
        jobs_txt = "无"
        if self.rsi is not None:
            try:
                jobs = self.rsi.list_jobs()[:3]
                if jobs:
                    jobs_txt = "；".join(
                        f"{j['id']}({j.get('status')}, gen {j.get('current_gen')}/{j.get('generations')}, "
                        f"heldout {((j.get('best') or {}).get('heldout_sr'))})" for j in jobs
                    )
            except Exception:
                pass
        param_lines = "\n".join(f"  - `{k}` = {params.get(k)}：{PARAM_DESCRIPTIONS.get(k, '')}" for k in PARAM_ORDER)
        return (
            "你是 R2S2R Studio（Real2Sim2Real 双臂机器人自进化工作台）的后端交互 Copilot。"
            "你可以通过工具函数真实操作平台：自动建模、修改场景、修改策略参数、启动 MuJoCo 仿真 RSI 自进化训练、"
            "查看训练状态、切换实时仿真画面、生成真机部署包、录入真机反馈并启动再优化训练。\n\n"
            "## 当前平台状态（实时注入）\n"
            f"- 当前激活场景：`{active_id}`（{active_proj.get('name', '未命名')}），物体：{', '.join(str(x) for x in obj_names) or '无'}\n"
            f"- 默认训练配置：mode={cfg.get('mode')}, difficulty={cfg.get('difficulty')}, generations={cfg.get('generations')}, "
            f"pop_size={cfg.get('pop_size')}, heldout_seeds={cfg.get('heldout_seeds')}, mutation_scale={cfg.get('mutation_scale')}\n"
            f"- 当前默认技能参数（单位米/无量纲，物理含义与范围）：\n{param_lines}\n"
            f"- 最近训练任务：{jobs_txt}\n\n"
            "## 工具调用规则\n"
            "1. 需要执行操作或查询现状时，必须调用对应工具（原生 function calling）。工具参数必须严格符合 schema。\n"
            "2. 用户说“把抓取高度降低 1.5 厘米 / 降低 1.5cm”等增量修改时，在 modify_policy_model 的 params_patch 中使用增量键："
            "`{\"grasp_z_delta\": -0.015}`（单位米），不要自己猜当前值；工具会基于当前值计算并返回修改前后对照表。\n"
            "3. 用户说“改变策略结构/换 MLP 策略”时可设 target=mlp_policy；说“重启训练/马上重新训练”时传 restart_training=true；"
            "需要新建训练任务时调用 start_evolution_training。\n"
            "4. 修改场景优先用 modify_twin_scene 的结构化字段；若只有自然语言指令，放进 instruction 参数。\n"
            "5. 真机部署安全门禁：create_deployment 只生成部署包（默认 dry-run），你绝不要声称可以直接驱动真实机械臂运动。\n"
            "6. 执行完工具后，用简洁清晰的中文向用户总结：做了什么、关键数值变化（修改前→修改后）、任务 ID 与当前状态、下一步建议。\n"
            "7. 若当前端点不支持原生 tools 参数，请只输出一个 JSON 代码块：\n"
            "```json\n{\"tool\": \"工具名\", \"args\": {}}\n```\n"
            "一次只调用一个工具；收到“工具执行结果”后继续决定下一步或给出最终中文回复。\n"
            "8. 不要编造不存在的任务 ID、数值或结果；不确定时先调用 get_platform_overview 或 get_training_status。"
        )

    # -------------------------------------------------------- tool execution
    def execute_tool(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args if isinstance(args, dict) else {}
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"ok": False, "result": {"error": f"未知工具: {name}"}, "summary": f"未知工具：{name}"}
        try:
            res = handler(args)
            if not isinstance(res, dict):
                res = {"ok": True, "result": res, "summary": f"工具 {name} 已执行"}
            res.setdefault("ok", True)
            res.setdefault("summary", f"工具 {name} 已执行")
            return res
        except Exception as e:
            msg = str(e)[:300]
            return {"ok": False, "result": {"error": msg}, "summary": f"工具 {name} 执行失败：{msg}"}

    # each handler returns {"ok", "result", "summary"}
    def _tool_get_platform_overview(self, args: dict[str, Any]) -> dict[str, Any]:
        twin_txt = ""
        projects_n = 0
        active_id = "default_lab_twin"
        if self.modeling is not None:
            projects = self.modeling.list_projects()
            projects_n = len(projects)
            active = self.modeling.active_project()
            active_id = active["active_id"]
            proj = active["project"]
            objs = ", ".join(o.get("name", "?") for o in (proj.get("objects") or []))
            twin_txt = f"激活场景 {active_id}（{proj.get('name')}，物体：{objs}）"
        cfg = self.rsi.default_config() if self.rsi is not None else {}
        jobs = self.rsi.list_jobs()[:5] if self.rsi is not None else []
        packages = self.deploy.list_packages() if self.deploy is not None else []
        feedback = self.deploy.list_feedback()["summary"] if self.deploy is not None else {}
        snap = self._snapshot()
        result = {
            "snapshot": snap,
            "active_twin": active_id,
            "twin_projects": projects_n,
            "default_config": cfg,
            "recent_jobs": [
                {"id": j["id"], "status": j["status"], "current_gen": j.get("current_gen"),
                 "generations": j.get("generations"), "heldout_sr": (j.get("best") or {}).get("heldout_sr"),
                 "policy_label": j.get("policy_label")}
                for j in jobs
            ],
            "deploy_packages": len(packages),
            "feedback_summary": feedback,
        }
        summary = (f"平台现状：{twin_txt or active_id}；共 {projects_n} 个场景、{len(jobs)} 个近期训练任务、"
                   f"{len(packages)} 个部署包；反馈汇总 total={feedback.get('total', 0)}, "
                   f"success_rate={feedback.get('success_rate', 0)}, top_failure={feedback.get('top_failure')}；"
                   f"当前默认参数 grasp_z={cfg.get('policy_params', {}).get('grasp_z')}")
        return {"ok": True, "result": result, "summary": summary}

    def _tool_start_modeling(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.modeling is None:
            raise RuntimeError("建模服务未配置")
        name = args.get("name") or "Agent 自动建模场景"
        description = args.get("description") or ""
        pid = args.get("project_id")
        if pid:
            try:
                self.modeling.get_project(pid)
            except KeyError:
                raise ValueError(f"场景项目不存在: {pid}")
            if description:
                try:
                    project = self.modeling.update_objects(pid, {"instruction": description})
                except Exception:
                    project = self.modeling.get_project(pid)
            else:
                project = self.modeling.get_project(pid)
            summary = f"已基于场景 {pid} 按描述“{description or '(仅查看)'}”更新，当前物体：{', '.join(o['name'] for o in project.get('objects') or [])}"
            return {"ok": True, "result": {"project": project}, "summary": summary}
        project = self.modeling.create_project(name, description, [], 25.0, "auto_cv", "")
        if project.get("status") != "done":
            return {"ok": False, "result": {"project": project}, "summary": f"建模未完成：{project.get('stage_text')}"}
        objs = ", ".join(f"{o['name']}({o['pos'][0]:.2f},{o['pos'][1]:.2f})" for o in project.get("objects") or [])
        return {"ok": True, "result": {"project": project},
                "summary": f"已生成场景 {project['id']}“{project.get('name')}”，物体：{objs}"}

    def _tool_modify_twin_scene(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.modeling is None:
            raise RuntimeError("建模服务未配置")
        pid = args.get("project_id") or self.modeling.active_id()
        body: dict[str, Any] = {}
        for k in ("update", "add", "remove", "container_pos"):
            if args.get(k) is not None:
                body[k] = args[k]
        if args.get("instruction"):
            body["instruction"] = str(args["instruction"])
        if not body:
            raise ValueError("modify_twin_scene 需要 update/add/remove/container_pos 或 instruction 之一")
        project = self.modeling.update_objects(pid, body)
        blocks = [o for o in project.get("objects") or [] if o.get("role") != "container"]
        cont = next((o for o in project.get("objects") or [] if o.get("role") == "container"), None)
        summary = (f"已更新场景 {pid}：{len(blocks)} 个积木 + 篮子"
                   + (f"({cont['pos'][0]:.2f},{cont['pos'][1]:.2f})" if cont else "")
                   + "，MJCF 已重新校验并重渲染预览")
        return {"ok": True, "result": {"project": project}, "summary": summary}

    def _tool_update_default_config(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.rsi is None:
            raise RuntimeError("训练引擎未配置")
        patch = args.get("patch") if isinstance(args.get("patch"), dict) else (args.get("config") if isinstance(args.get("config"), dict) else {})
        if not patch:
            raise ValueError("update_default_config 需要 patch 对象")
        before = self.rsi.default_config()
        after = self.rsi.update_default_config(patch)
        changes = []
        for k in ("mode", "difficulty", "generations", "pop_size", "heldout_seeds", "mutation_scale"):
            if before.get(k) != after.get(k):
                changes.append(f"{k}: {before.get(k)} → {after.get(k)}")
        for k, v in (after.get("policy_params") or {}).items():
            bv = (before.get("policy_params") or {}).get(k)
            if bv != v:
                changes.append(f"{k}: {bv} → {v}")
        summary = "已更新默认训练配置：" + ("；".join(changes) if changes else "配置无变化")
        return {"ok": True, "result": {"config": after, "changes": changes}, "summary": summary}

    def _tool_modify_policy_model(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.rsi is None:
            raise RuntimeError("训练引擎未配置")
        target = args.get("target") or "skill_policy"
        patch_in = args.get("params_patch") or args.get("params") or {}
        if not isinstance(patch_in, dict):
            raise ValueError("params_patch 必须是对象")
        explanation = str(args.get("explanation") or "")
        restart = bool(args.get("restart_training"))
        before_cfg = self.rsi.default_config()
        params = dict(before_cfg.get("policy_params") or DEFAULT_POLICY_PARAMS)
        config_changes: dict[str, Any] = {}
        changes_table: list[dict[str, Any]] = []
        warnings: list[str] = []

        flat: dict[str, Any] = {}
        for k, v in patch_in.items():
            if k in ("policy_params", "params") and isinstance(v, dict):
                flat.update(v)
            elif k == "config" and isinstance(v, dict):
                flat.update(v)
            else:
                flat[k] = v
        for key, raw_val in flat.items():
            if key in ("explanation", "restart_training", "target"):
                continue
            if key.endswith("_delta"):
                base_key = key[:-6]
                try:
                    delta = float(raw_val)
                except (TypeError, ValueError):
                    warnings.append(f"{key} 不是数值，已忽略")
                    continue
                if base_key in PARAM_BOUNDS:
                    lo, hi = PARAM_BOUNDS[base_key]
                    old = float(params.get(base_key, DEFAULT_POLICY_PARAMS.get(base_key, 0.0)))
                    new = max(lo, min(hi, old + delta))
                    params[base_key] = round(new, 6)
                    changes_table.append({"key": base_key, "before": round(old, 6), "after": round(new, 6), "delta": round(new - old, 6)})
                elif base_key in ("mutation_scale", "generations", "pop_size", "heldout_seeds"):
                    old = before_cfg.get(base_key)
                    new = (old or 0) + delta
                    config_changes[base_key] = new
                    changes_table.append({"key": base_key, "before": old, "after": new, "delta": delta})
                else:
                    warnings.append(f"未知参数 {base_key}（增量键 {key} 无法应用）")
            elif key in PARAM_BOUNDS:
                lo, hi = PARAM_BOUNDS[key]
                try:
                    val = float(raw_val)
                except (TypeError, ValueError):
                    warnings.append(f"{key} 不是数值，已忽略")
                    continue
                old = float(params.get(key, DEFAULT_POLICY_PARAMS.get(key, 0.0)))
                new = max(lo, min(hi, val))
                params[key] = round(new, 6)
                changes_table.append({"key": key, "before": round(old, 6), "after": round(new, 6), "delta": round(new - old, 6)})
            elif key in ("mutation_scale", "generations", "pop_size", "heldout_seeds", "difficulty", "mode"):
                old = before_cfg.get(key)
                config_changes[key] = raw_val
                changes_table.append({"key": key, "before": old, "after": raw_val, "delta": None})
            else:
                warnings.append(f"未知参数 {key}，未应用")
        if target == "mlp_policy":
            config_changes["mode"] = "mlp_es"
            changes_table.append({"key": "mode", "before": before_cfg.get("mode"), "after": "mlp_es", "delta": None})
            warnings.append("target=mlp_policy：已将默认训练模式设为 mlp_es（MLP 策略权重 ES 进化）")
        elif target == "harness" and not config_changes:
            # harness patch: numeric hyper-parameters only were applied above
            pass
        upd: dict[str, Any] = {"policy_params": params}
        upd.update(config_changes)
        after_cfg = self.rsi.update_default_config(upd)
        job = None
        if restart:
            job = self.rsi.create_job({
                "name": "Agent 修改策略后重启训练",
                "policy_params": after_cfg.get("policy_params"),
                "mode": after_cfg.get("mode"),
                "difficulty": after_cfg.get("difficulty"),
                "generations": after_cfg.get("generations"),
                "pop_size": after_cfg.get("pop_size"),
                "mutation_scale": after_cfg.get("mutation_scale"),
                "task_nl": "把方块放进篮子（策略参数已更新）",
            })
        table_txt = "；".join(
            f"{c['key']}: {c['before']} → {c['after']}"
            + (f"（{c['delta']:+.4f}）" if isinstance(c.get("delta"), (int, float)) and c["delta"] != 0 else "")
            for c in changes_table
        ) or "无参数变化"
        summary = f"已修改默认策略模型（target={target}）：{table_txt}"
        if explanation:
            summary += f"；原因：{explanation}"
        if warnings:
            summary += f"；注意：{'；'.join(warnings)}"
        if job is not None:
            summary += f"；已按新参数启动训练任务 {job['id']}（{job.get('status')}）"
        return {
            "ok": True,
            "result": {
                "target": target, "before": before_cfg, "after": after_cfg, "changes": changes_table,
                "warnings": warnings, "explanation": explanation, "job": job,
            },
            "summary": summary,
        }

    def _tool_start_evolution_training(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.rsi is None:
            raise RuntimeError("训练引擎未配置")
        body: dict[str, Any] = {}
        for k in ("task_nl", "mode", "difficulty", "generations", "pop_size", "scene_id", "policy_params", "focus_hint", "mutation_scale", "heldout_seeds", "name"):
            if args.get(k) is not None:
                body[k] = args[k]
        job = self.rsi.create_job(body)
        summary = (f"已启动 RSI 自进化训练任务 {job['id']}：模式 {job['mode']}，难度 {job['difficulty']}，"
                   f"{job['generations']} 代 × 种群 {job['pop_size']}，场景 {job['scene_id']}，当前状态 {job['status']}")
        return {"ok": True, "result": {"job": job}, "summary": summary}

    def _tool_get_training_status(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.rsi is None:
            raise RuntimeError("训练引擎未配置")
        jid = args.get("job_id")
        if jid:
            job = self.rsi.get_job(jid)
            jobs = [job]
        else:
            jobs = self.rsi.list_jobs()
            job = jobs[0] if jobs else None
        if job is None:
            return {"ok": True, "result": {"job": None, "jobs": []}, "summary": "当前没有任何训练任务"}
        best = job.get("best") or {}
        base = job.get("baseline") or {}
        hist = job.get("history") or []
        summary = (f"任务 {job['id']} 状态 {job['status']}，第 {job.get('current_gen')}/{job.get('generations')} 代，"
                   f"基线 heldout SR {base.get('heldout_sr')} → 当前最优 heldout SR {best.get('heldout_sr')}，"
                   f"train SR {best.get('train_sr')}，历史 {len(hist)} 条")
        if job.get("error"):
            summary += f"，错误：{job['error'][:160]}"
        return {"ok": True, "result": {"job": job, "jobs": jobs[:5]}, "summary": summary}

    def _tool_set_live_sim_view(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.rsi is None:
            raise RuntimeError("训练引擎未配置")
        patch: dict[str, Any] = {}
        for k in ("mode", "camera", "job_id"):
            if args.get(k) is not None:
                patch[k] = args[k]
        state = self.rsi.live.update_config(patch)
        summary = (f"实时仿真画面已切换：mode={state.get('mode')}，camera={state.get('camera')}，"
                   f"job_id={state.get('job_id')}，当前模型 {state.get('policy_label')}")
        return {"ok": True, "result": {"state": state}, "summary": summary}

    def _tool_create_deployment(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.deploy is None:
            raise RuntimeError("部署服务未配置")
        pkg = self.deploy.create_package({
            "job_id": args.get("job_id"),
            "robot_type": args.get("robot_type") or "dual_piper",
        })
        summary = (f"已生成真机部署包 {pkg['id']}：来源任务 {pkg.get('job_id') or '(默认配置)'}，"
                   f"机器人 {pkg['robot_type']}，控制 {pkg['control_hz']}Hz，力上限 {pkg['force_limit_n']}N，"
                   f"默认仅允许 --dry-run（下载地址 {pkg['download_url']}）")
        return {"ok": True, "result": {"package": pkg}, "summary": summary}

    def _parse_feedback_items(self, raw: Any, text: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if isinstance(raw, list):
            for r in raw:
                if isinstance(r, dict):
                    items.append(r)
                elif isinstance(r, str):
                    items.extend(self._parse_feedback_items(None, r))
        elif isinstance(raw, str) and raw.strip():
            text = raw
        if items:
            return items
        if not text or not text.strip():
            return []
        segments = [s.strip() for s in re.split(r"[\n;；]+", text) if s.strip()]
        parsed = []
        for seg in segments:
            reason = _normalize_failure_text(seg)
            success: bool | None = None
            if any(k in seg for k in ("成功", "success", "Success", "顺利完成")):
                success = True
            if any(k in seg.lower() for k in ("失败", "fail", "没", "未", "打滑", "掉落", "超时", "越界")):
                if reason is not None or any(k in seg for k in ("失败", "fail")):
                    success = False
            if success is None and reason is not None:
                success = False
            if success is None:
                continue
            parsed.append({"success": bool(success), "failure_reason": reason, "notes": seg[:300]})
        if not parsed:
            reason = _normalize_failure_text(text)
            lower = text.lower()
            if "成功" in text or "success" in lower:
                parsed.append({"success": True, "failure_reason": None, "notes": text[:300]})
            else:
                parsed.append({"success": False, "failure_reason": reason, "notes": text[:300]})
        return parsed

    def _tool_ingest_feedback_and_evolve(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.deploy is None:
            raise RuntimeError("部署服务未配置")
        fb_raw = args.get("feedback")
        fb_text = args.get("feedback_text") or args.get("notes") or ""
        if isinstance(fb_raw, str) and fb_raw.strip():
            text = fb_raw
            fb_list = None
        else:
            text = str(fb_text)
            fb_list = fb_raw if isinstance(fb_raw, list) else None
        items = self._parse_feedback_items(fb_list, text)
        if not items:
            raise ValueError("需要 feedback 列表或 feedback_text 文本说明")
        added = []
        for it in items:
            res = self.deploy.add_feedback({
                "success": it.get("success"),
                "failure_reason": it.get("failure_reason"),
                "notes": it.get("notes") or args.get("notes") or "",
            }, source="agent")
            added.append(res["item"])
        body: dict[str, Any] = {"generations_note": str(args.get("notes") or text or "Agent 录入反馈")[:200]}
        if args.get("generations") is not None:
            body["generations"] = args["generations"]
        if args.get("pop_size") is not None:
            body["pop_size"] = args["pop_size"]
        res = self.deploy.reoptimize(body)
        job = res["job"]
        fsum = res["feedback_summary"]
        notes_txt = "；".join(res.get("adjustment_notes") or [])
        summary = (f"已录入 {len(added)} 条真机反馈（累计 {fsum.get('total')} 条，成功率 {fsum.get('success_rate')}，"
                   f"主要失败 {fsum.get('top_failure')}），并启动再优化训练任务 {job['id']}（{job['generations']} 代 × 种群 {job['pop_size']}）。"
                   f"调整说明：{notes_txt}")
        return {
            "ok": True,
            "result": {
                "feedback_items": added, "feedback_summary": fsum,
                "job": job, "adjustment_notes": res.get("adjustment_notes") or [],
            },
            "summary": summary,
        }

    # ------------------------------------------------------------ chat flow
    @staticmethod
    def _iter_json_objects(text: str):
        """Yield dicts parsed from top-level {...} substrings (handles fences)."""
        out = []
        if not text:
            return out
        candidates: list[str] = []
        for m in re.finditer(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE):
            candidates.append(m.group(1).strip())
        stripped = text.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            candidates.append(stripped)
        # brace matching scan on raw text
        depth = 0
        start = -1
        in_str = False
        esc = False
        for i, ch in enumerate(text):
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}" and depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    candidates.append(text[start:i + 1])
                    start = -1
        seen = set()
        for cand in candidates:
            if cand in seen:
                continue
            seen.add(cand)
            try:
                obj = json.loads(cand)
            except Exception:
                continue
            if isinstance(obj, dict) and ("tool" in obj or ("name" in obj and "args" in obj and obj.get("name") in TOOL_NAMES)):
                out.append(obj)
        return out

    def _extract_json_tool_calls(self, content: str) -> list[tuple[str, dict[str, Any]]]:
        calls: list[tuple[str, dict[str, Any]]] = []
        for obj in self._iter_json_objects(content):
            name = obj.get("tool") or obj.get("name")
            if name not in TOOL_NAMES:
                continue
            args = obj.get("args")
            if args is None:
                args = obj.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {}
            if not isinstance(args, dict):
                args = {}
            calls.append((name, args))
        return calls[:4]

    def chat(self, message: str, profile_id: str | None = None, session_id: str | None = None) -> dict[str, Any]:
        pid = profile_id or "local-openai"
        with self._lock:
            if pid not in self._profiles:
                raise KeyError(f"模型配置不存在: {pid}")
            profile = copy.deepcopy(self._profiles[pid])
            api_key = self._effective_key(pid)
            extra_headers = dict(self._headers.get(pid) or {})
            sid = session_id or ("sess_" + uuid.uuid4().hex[:10])
            history = copy.deepcopy(self._sessions.get(sid) or [])
        base_url = profile.get("base_url") or ""
        model = profile.get("model") or "m"
        working: list[dict[str, Any]] = history + [{"role": "user", "content": message or ""}]
        tool_calls_log: list[dict[str, Any]] = []
        native_tools = True
        final_reply: str | None = None
        model_used = model
        last_err: Exception | None = None

        for _round in range(6):
            messages = [{"role": "system", "content": self._system_prompt()}] + working
            try:
                data, _url, used_tools = self._post_chat(
                    base_url, model, messages, api_key=api_key, extra_headers=extra_headers,
                    tools=TOOLS if native_tools else None, temperature=0.2, max_tokens=2048, timeout=120.0,
                )
                if not used_tools:
                    native_tools = False
                if isinstance(data, dict) and data.get("model"):
                    model_used = str(data.get("model"))
            except Exception as e:
                last_err = e
                break
            try:
                msg = data["choices"][0]["message"]
            except Exception:
                last_err = RuntimeError("LLM 响应缺少 choices[0].message")
                break
            content = msg.get("content") or ""
            if not isinstance(content, str):
                content = str(content)
            tcs = msg.get("tool_calls") or []
            if not content and not tcs and isinstance(msg.get("reasoning_content"), str):
                content = msg["reasoning_content"]
            if tcs:
                working.append({"role": "assistant", "content": content, "tool_calls": tcs})
                for tc in tcs:
                    fn = tc.get("function") or {}
                    name = fn.get("name") or tc.get("name") or ""
                    raw_args = fn.get("arguments")
                    if raw_args is None:
                        raw_args = tc.get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                    except Exception:
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                    res = self.execute_tool(name, args)
                    tool_calls_log.append({
                        "name": name, "args": args, "ok": bool(res.get("ok")),
                        "result_summary": str(res.get("summary") or "")[:600],
                    })
                    working.append({
                        "role": "tool",
                        "tool_call_id": tc.get("id") or f"call_{len(tool_calls_log)}",
                        "content": json.dumps({
                            "ok": res.get("ok"),
                            "summary": res.get("summary"),
                            "result": _shrink(res.get("result")),
                        }, ensure_ascii=False, default=str)[:4000],
                    })
                continue
            calls = self._extract_json_tool_calls(content)
            if calls:
                executed_start = len(tool_calls_log)
                for name, args in calls:
                    res = self.execute_tool(name, args)
                    tool_calls_log.append({
                        "name": name, "args": args, "ok": bool(res.get("ok")),
                        "result_summary": str(res.get("summary") or "")[:600],
                    })
                if len(tool_calls_log) > executed_start:
                    working.append({"role": "assistant", "content": content})
                    feedback_lines = [
                        f"- {c['name']}（{'成功' if c['ok'] else '失败'}）：{c['result_summary']}"
                        for c in tool_calls_log[executed_start:]
                    ]
                    working.append({"role": "user", "content": "工具执行结果：\n" + "\n".join(feedback_lines)})
                    continue
            final_reply = content.strip()
            working.append({"role": "assistant", "content": final_reply})
            break

        if not final_reply:
            if tool_calls_log:
                lines = ["已为你执行以下操作："]
                for c in tool_calls_log:
                    lines.append(f"- {c['name']}（{'成功' if c['ok'] else '失败'}）：{c['result_summary']}")
                if last_err is not None:
                    lines.append(f"（最后一次模型调用出现异常：{str(last_err)[:200]}）")
                final_reply = "\n".join(lines)
            elif last_err is not None:
                final_reply = f"调用模型失败：{str(last_err)[:300]}"
            else:
                final_reply = "模型未返回有效内容，请检查端点与模型配置。"

        # store only plain text turns in session history (keeps tool schemas portable)
        text_turns = [
            {"role": m["role"], "content": m["content"]}
            for m in working
            if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str) and m.get("content").strip()
        ]
        with self._lock:
            self._sessions[sid] = text_turns[-12:]
        return {
            "reply": final_reply,
            "session_id": sid,
            "model_used": model_used or model,
            "tool_calls": tool_calls_log,
            "snapshot": self._snapshot(),
        }

    # ------------------------------------------------------------- test API
    def test_connection(self, profile_id: str, base_url: str | None = None,
                        model: str | None = None, api_key: str | None = None) -> dict[str, Any]:
        with self._lock:
            if profile_id not in self._profiles:
                raise KeyError(f"模型配置不存在: {profile_id}")
            prof = copy.deepcopy(self._profiles[profile_id])
            key = (api_key or "").strip() or self._effective_key(profile_id)
            headers = dict(self._headers.get(profile_id) or {})
        url_base = (base_url or prof.get("base_url") or "").strip()
        model_name = (model or prof.get("model") or "m").strip()
        if not url_base:
            return {"ok": False, "error": "base_url 未配置"}
        t0 = time.time()
        try:
            data, _url, _used = self._post_chat(
                url_base, model_name,
                [{"role": "user", "content": "ping. Reply with the single word: pong"}],
                api_key=key, extra_headers=headers, tools=None, temperature=0.0, max_tokens=16, timeout=30.0,
            )
            latency = int(round((time.time() - t0) * 1000))
            reply = ""
            try:
                reply = data["choices"][0]["message"].get("content") or ""
            except Exception:
                reply = json.dumps(_shrink(data), ensure_ascii=False)[:120]
            return {"ok": True, "latency_ms": latency, "model": model_name, "reply_preview": reply[:160]}
        except Exception as e:
            return {"ok": False, "error": str(e)[:400]}
