# -*- coding: utf-8 -*-
"""Unified model / hierarchy / scoped-LLM configuration manager.

Stores non-secret defaults in ``model_config.json``. API keys, SSH passwords and
extra auth headers always stay in process memory (managed by ``AgentService``).
"""
from __future__ import annotations

import copy
import json
import os
import shlex
import threading
import time
from pathlib import Path
from typing import Any

import paramiko

MODELING_ENGINES: dict[str, dict[str, str]] = {
    "cv_color": {
        "label": "经典视觉基线（HSV 色块 + ArUco 几何）",
        "desc": "纯 OpenCV 多帧融合检测，速度快、无需 LLM，适合颜色鲜明的积木/收纳筐场景。",
    },
    "cv_motion": {
        "label": "运动前景融合（帧差/背景减除 + 色块）",
        "desc": "在视频中额外利用运动区域定位被操作物体，减少桌面杂物静态色块干扰；仅照片时自动退回色块法。",
    },
    "llm_scene": {
        "label": "LLM 语义增强建模（自然语言解析 + 视觉坐标融合）",
        "desc": "用建模 LLM 把自然语言场景描述解析为物体清单/颜色/尺寸先验，与 CV 检测坐标融合，命名与语义更准确。",
    },
    "vlm_assisted": {
        "label": "视觉/多模态大模型辅助建模（VLM 优先，自动降级）",
        "desc": "所选 profile 支持图像输入时发送关键帧让 VLM 识别物体框与语义；不支持视觉或超时则自动降级为 CV 检测 + 文本 LLM 语义校正，结果如实标注。",
    },
}

CALIBRATION_MODES: dict[str, str] = {
    "aruco": "ArUco 自动标定（检测不到时回退桌面平面近似）",
    "table_plane": "固定桌面平面近似（不启用 ArUco）",
}

PRIMITIVE_TYPES: dict[str, str] = {
    "auto": "自动形状先验（默认长方体/容器盒）",
    "box": "统一长方体包围盒",
    "cylinder": "圆柱体近似（用于瓶罐/杯子等回转体）",
}

POLICY_MODELS: dict[str, dict[str, str]] = {
    "skill_fsm": {
        "label": "可解释技能状态机策略（8 物理参数）",
        "desc": "进化悬停/抓取/抬升/释放高度与伺服增益等 8 个可解释参数，维度低、收敛稳，部署包直接可读。",
        "mode": "skill_params",
    },
    "mlp_16": {
        "label": "小型 MLP 策略（27→16→5，533 权重，ES 进化）",
        "desc": "轻量非线性策略网络，权重向量用进化策略优化，适合端到端连续控制。",
        "mode": "mlp_es",
    },
    "mlp_32": {
        "label": "中型 MLP 策略（27→32→5，1061 权重，ES 进化）",
        "desc": "更宽隐层的 MLP 策略，容量更大但搜索空间更大，需要更多代数与种群。",
        "mode": "mlp_es",
    },
}

HIERARCHIES: dict[str, dict[str, str]] = {
    "flat": {
        "label": "单层端到端结构（Flat，无中间分层）",
        "desc": "进化基因直接解码为底层物理参数或 MLP 权重，中间没有高层子目标规划层。",
    },
    "two_level": {
        "label": "两层分层 Harness（上层子目标意图 + 下层物理控制/权重解码）",
        "desc": "推荐默认。基因在底层参数/MLP 权重之外增加 6 维高层子目标调制意图（高度/抓取深度/抬升/伺服/夹爪/释放），由子目标解码器（MLP 时含超网络基底调制）映射为底层动作参数；中性初值严格等于基线。",
    },
    "three_level": {
        "label": "三层语言规划结构（L1 语言阶段 Token → L2 子目标解码 → L3 物理控制）",
        "desc": "L1 离散语言阶段 Token 序列（接近/抓取/抬升/搬运/释放等原型选择）+ L2 连续子目标参数，经阶段原型嵌入与子目标解码器映射到底层控制器；可选开启训练 LLM 规划先验。",
    },
}

DEFAULT_MODELING_CONFIG: dict[str, Any] = {
    "model_engine": "cv_color",
    "calibration_mode": "aruco",
    "primitive_type": "auto",
    "llm_profile_id": "muse-30b-desktop-ssh",
    "vlm_max_frames": 2,
}

DEFAULT_TRAINING_PATCH: dict[str, Any] = {
    "mode": "skill_params",
    "policy_model": "skill_fsm",
    "hierarchy": "two_level",
    "difficulty": "medium",
    "generations": 12,
    "pop_size": 12,
    "heldout_seeds": 16,
    "mutation_scale": 0.08,
    "training_llm_enabled": False,
    "training_llm_profile_id": "qwen35-4b-srv148-ssh",
    "subgoal_prior_scale": 0.2,
}

DEFAULT_LLM_SCOPES: dict[str, str] = {
    "copilot": "opencode-deepseek-flash",
    "modeling": "muse-30b-desktop-ssh",
    "training": "qwen35-4b-srv148-ssh",
}

PRESET_CONFIGS: dict[str, dict[str, Any]] = {
    "balanced_default": {
        "label": "默认平衡配置（推荐）",
        "desc": "CV 几何建模 + 建模 LLM 待命；两层 Harness + 可解释技能状态机，兼顾收敛速度、可解释性与部署兼容。",
        "modeling": dict(DEFAULT_MODELING_CONFIG),
        "training": dict(DEFAULT_TRAINING_PATCH),
        "llm_scopes": dict(DEFAULT_LLM_SCOPES),
    },
    "deep_llm": {
        "label": "大模型深度参与（三层规划 + 语义建模 + 训练 LLM 辅助）",
        "desc": "建模启用 LLM 语义融合与 DeepSeek 交互；训练采用三层语言 Token 结构并开启训练 LLM 先验辅助（Qwen3.5-4B）。",
        "modeling": {
            "model_engine": "llm_scene",
            "calibration_mode": "aruco",
            "primitive_type": "auto",
            "llm_profile_id": "muse-30b-desktop-ssh",
            "vlm_max_frames": 2,
        },
        "training": {
            **DEFAULT_TRAINING_PATCH,
            "hierarchy": "three_level",
            "training_llm_enabled": True,
            "training_llm_profile_id": "qwen35-4b-srv148-ssh",
        },
        "llm_scopes": {
            "copilot": "opencode-deepseek-flash",
            "modeling": "muse-30b-desktop-ssh",
            "training": "qwen35-4b-srv148-ssh",
        },
    },
    "fast_pure": {
        "label": "极速纯算法预设（不用 LLM、低维单层快速搜索）",
        "desc": "纯 CV 建模 + 单层技能参数搜索，全程零 LLM 调用，延迟最低。",
        "modeling": {
            **DEFAULT_MODELING_CONFIG,
            "model_engine": "cv_color",
        },
        "training": {
            **DEFAULT_TRAINING_PATCH,
            "hierarchy": "flat",
            "training_llm_enabled": False,
        },
        "llm_scopes": dict(DEFAULT_LLM_SCOPES),
    },
}


def clean_modeling_cfg(raw: dict[str, Any] | None, base: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = copy.deepcopy(base or DEFAULT_MODELING_CONFIG)
    raw = raw or {}
    if "model_engine" in raw:
        v = str(raw["model_engine"])
        if v not in MODELING_ENGINES:
            raise ValueError(f"未知建模模型/引擎 model_engine={v}，可选：{list(MODELING_ENGINES)}")
        cfg["model_engine"] = v
    if "calibration_mode" in raw:
        v = str(raw["calibration_mode"])
        if v not in CALIBRATION_MODES:
            raise ValueError(f"未知标定方式 calibration_mode={v}，可选：{list(CALIBRATION_MODES)}")
        cfg["calibration_mode"] = v
    if "primitive_type" in raw:
        v = str(raw["primitive_type"])
        if v not in PRIMITIVE_TYPES:
            raise ValueError(f"未知几何先验 primitive_type={v}，可选：{list(PRIMITIVE_TYPES)}")
        cfg["primitive_type"] = v
    if "llm_profile_id" in raw and raw["llm_profile_id"]:
        cfg["llm_profile_id"] = str(raw["llm_profile_id"])
    if "vlm_max_frames" in raw:
        try:
            cfg["vlm_max_frames"] = max(1, min(4, int(raw["vlm_max_frames"])))
        except (TypeError, ValueError):
            pass
    return cfg


def clean_training_patch(raw: dict[str, Any] | None, base: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULT_TRAINING_PATCH)
    if isinstance(base, dict):
        for k in cfg:
            if k in base and base[k] is not None:
                cfg[k] = base[k]
    raw = raw or {}
    out: dict[str, Any] = {k: cfg[k] for k in DEFAULT_TRAINING_PATCH if k in cfg}
    if "policy_model" in raw:
        pm = str(raw["policy_model"])
        if pm not in POLICY_MODELS:
            raise ValueError(f"未知策略模型 policy_model={pm}，可选：{list(POLICY_MODELS)}")
        out["policy_model"] = pm
        out["mode"] = POLICY_MODELS[pm]["mode"]
    if "mode" in raw and "policy_model" not in raw:
        m = str(raw["mode"])
        if m not in ("skill_params", "mlp_es"):
            raise ValueError(f"未知训练模式 mode={m}")
        out["mode"] = m
        out["policy_model"] = "skill_fsm" if m == "skill_params" else "mlp_16"
    if "policy_model" in out:
        out["mode"] = POLICY_MODELS.get(out["policy_model"], {}).get("mode", out.get("mode", "skill_params"))
    if "hierarchy" in raw:
        h = str(raw["hierarchy"])
        if h not in HIERARCHIES:
            raise ValueError(f"未知分层结构 hierarchy={h}，可选：{list(HIERARCHIES)}")
        out["hierarchy"] = h
    for k in ("difficulty",):
        if k in raw:
            if raw[k] not in ("easy", "medium", "hard"):
                raise ValueError(f"未知难度 difficulty={raw[k]}")
            out[k] = raw[k]
    for k, lo, hi in (("generations", 1, 60), ("pop_size", 2, 32), ("heldout_seeds", 1, 64)):
        if k in raw:
            try:
                out[k] = max(lo, min(hi, int(raw[k])))
            except (TypeError, ValueError):
                raise ValueError(f"{k} 必须是整数")
    for k, lo, hi in (("mutation_scale", 0.005, 0.6), ("subgoal_prior_scale", 0.05, 0.5)):
        if k in raw:
            try:
                out[k] = max(lo, min(hi, float(raw[k])))
            except (TypeError, ValueError):
                raise ValueError(f"{k} 必须是数值")
    if "training_llm_enabled" in raw:
        v = raw["training_llm_enabled"]
        if isinstance(v, str):
            out["training_llm_enabled"] = v.strip().lower() in ("1", "true", "yes", "开启", "开", "是")
        else:
            out["training_llm_enabled"] = bool(v)
    if "training_llm_profile_id" in raw and raw["training_llm_profile_id"]:
        out["training_llm_profile_id"] = str(raw["training_llm_profile_id"])
    if "policy_params" in raw and isinstance(raw["policy_params"], dict):
        out["policy_params"] = dict(raw["policy_params"])
    return out


# ============================================================================
# SSH HTTP relay: call OpenAI-compatible endpoints that are only reachable on
# the remote host (firewall / 127.0.0.1 bind), reusing persistent SSH sessions.
# ============================================================================
class SSHLLMRelay:
    def __init__(self, ssh_mgr=None):
        self.ssh_mgr = ssh_mgr
        self._clients: dict[str, paramiko.SSHClient] = {}
        self._lock = threading.RLock()

    def _connect_direct(self, host: str, user: str, password: str | None = None,
                        key_candidates: tuple[str, ...] = (), sock=None) -> paramiko.SSHClient:
        last_err: Exception | None = None
        key_paths = [os.path.expanduser(k) for k in key_candidates if os.path.exists(os.path.expanduser(k))]
        if key_paths:
            try:
                c = paramiko.SSHClient()
                c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                c.connect(host, port=22, username=user, key_filename=key_paths, sock=sock, timeout=12,
                          banner_timeout=12, auth_timeout=12, look_for_keys=False, allow_agent=False)
                return c
            except Exception as e:
                last_err = e
                if sock is not None:
                    return self._connect_direct(host, user, password=password, key_candidates=(), sock=None)
        if password is not None:
            try:
                c = paramiko.SSHClient()
                c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                c.connect(host, port=22, username=user, password=password, sock=sock, timeout=12,
                          banner_timeout=12, auth_timeout=12, look_for_keys=False, allow_agent=False)
                return c
            except Exception as e:
                last_err = e
        raise RuntimeError(f"SSH 连接 {user}@{host} 失败：{last_err}")

    def _get_client(self, host_id: str) -> paramiko.SSHClient:
        with self._lock:
            c = self._clients.get(host_id)
            if c is not None:
                t = c.get_transport()
                if t is not None and t.is_active():
                    return c
            try:
                self._clients.pop(host_id, None)
            except Exception:
                pass
            # 1) try App SSHManager (respects session-saved credentials)
            if self.ssh_mgr is not None:
                try:
                    cli = self.ssh_mgr.connect(host_id, timeout_s=12)
                    self._clients[host_id] = cli
                    return cli
                except Exception:
                    pass
            # 2) fallback direct paramiko credentials (never written to disk)
            key_cands = ("~/.ssh/id_ed25519_kimi_5090", "~/.ssh/id_ed25519")
            if host_id == "srv148":
                cli = self._connect_direct("10.19.138.148", "tangzh", key_candidates=key_cands)
            elif host_id == "srv149":
                try:
                    cli = self._connect_direct("10.19.138.149", "tangzh", key_candidates=key_cands)
                except Exception:
                    jump = self._get_client("srv148")
                    ch = jump.get_transport().open_channel("direct-tcpip", ("10.19.138.149", 22), ("127.0.0.1", 0))
                    cli = self._connect_direct("10.19.138.149", "tangzh", key_candidates=key_cands, sock=ch)
            elif host_id == "desk5090":
                pw = os.environ.get("R2S2R_DESKTOP_SSH_PASSWORD")
                if pw is None and self.ssh_mgr is not None:
                    pw = getattr(self.ssh_mgr, "_passwords", {}).get("desk5090")
                cli = self._connect_direct("10.19.127.168", "fourdvlab", password=pw if pw is not None else " ",
                                           key_candidates=key_cands)
            else:
                raise ValueError(f"SSH 模式不支持的未知主机 ID: {host_id}（支持 srv148 / srv149 / desk5090）")
            self._clients[host_id] = cli
            return cli

    def post_chat(self, ssh_host_id: str, url: str, body: dict[str, Any],
                  headers: dict[str, str], timeout: float = 120.0) -> tuple[int, dict[str, Any], str]:
        cli = self._get_client(ssh_host_id)
        cmd = ["curl", "-sS", "-m", str(max(10, int(timeout))), "-X", "POST"]
        for k, v in headers.items():
            if k.lower() in ("content-length", "host"):
                continue
            cmd += ["-H", f"{k}: {v}"]
        cmd += ["-w", "\n__CURL_HTTP_CODE__%{http_code}", "--data-binary", "@-", url]
        remote_cmd = " ".join(shlex.quote(x) for x in cmd)
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            stdin, stdout, stderr = cli.exec_command(remote_cmd, timeout=timeout + 15)
        except Exception:
            with self._lock:
                self._clients.pop(ssh_host_id, None)
            cli = self._get_client(ssh_host_id)
            stdin, stdout, stderr = cli.exec_command(remote_cmd, timeout=timeout + 15)
        try:
            stdin.write(payload)
            stdin.flush()
            stdin.channel.shutdown_write()
        except Exception:
            pass
        raw = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        rc = stdout.channel.recv_exit_status()
        if rc != 0:
            raise RuntimeError(f"SSH 远程 curl 失败 (rc={rc}, host={ssh_host_id}): {(err or raw)[:300]}")
        code = 200
        out = raw
        marker = "\n__CURL_HTTP_CODE__"
        if marker in raw:
            head, tail = raw.rsplit(marker, 1)
            out = head
            try:
                code = int(tail.strip()[:3])
            except ValueError:
                code = 200
        try:
            data = json.loads(out) if out.strip() else {}
        except Exception as e:
            raise RuntimeError(f"SSH 远程端点返回非 JSON (HTTP {code})：{out[:260] or err[:200]}") from e
        if not isinstance(data, dict):
            data = {"raw": str(data)[:400]}
        return code, data, url


class ModelConfigManager:
    def __init__(self, runtime_dir: str | Path, ssh_mgr=None):
        self.runtime_dir = Path(runtime_dir)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.ssh_mgr = ssh_mgr
        self._lock = threading.RLock()
        self._modeling: dict[str, Any] = copy.deepcopy(DEFAULT_MODELING_CONFIG)
        self._llm_scopes: dict[str, str] = dict(DEFAULT_LLM_SCOPES)
        self.rsi = None
        self.agent = None
        self._load()

    def attach(self, rsi=None, agent=None):
        self.rsi = rsi
        self.agent = agent

    def _file(self) -> Path:
        return self.runtime_dir / "model_config.json"

    def _load(self):
        f = self._file()
        if f.exists():
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    try:
                        self._modeling = clean_modeling_cfg(data.get("modeling") or {})
                    except ValueError:
                        pass
                    scopes = data.get("llm_scopes")
                    if isinstance(scopes, dict):
                        for k in ("copilot", "modeling", "training"):
                            if scopes.get(k):
                                self._llm_scopes[k] = str(scopes[k])
            except Exception:
                pass

    def _save(self):
        payload = {"modeling": self._modeling, "llm_scopes": self._llm_scopes}
        f = self._file()
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(f)

    def _check_profile(self, pid: str, field_label: str):
        if self.agent is None:
            return
        known = {p["id"] for p in self.agent.list_profiles()}
        if pid not in known:
            raise ValueError(f"{field_label} 引用的 LLM 配置 '{pid}' 不存在，请先创建或选择现有 LLM 配置")

    def get_training(self) -> dict[str, Any]:
        base_cfg: dict[str, Any] = {}
        if self.rsi is not None:
            try:
                base_cfg = self.rsi.default_config()
            except Exception:
                base_cfg = {}
        merged = {**DEFAULT_TRAINING_PATCH, **base_cfg}
        try:
            cleaned = clean_training_patch(merged, DEFAULT_TRAINING_PATCH)
            merged.update(cleaned)
        except ValueError:
            for k, v in DEFAULT_TRAINING_PATCH.items():
                merged.setdefault(k, v)
        return {
            k: merged.get(k)
            for k in tuple(DEFAULT_TRAINING_PATCH.keys()) + ("heldout_seeds",)
        }

    def get(self) -> dict[str, Any]:
        with self._lock:
            training = self.get_training()
            return {
                "modeling": copy.deepcopy(self._modeling),
                "training": training,
                "llm_scopes": copy.deepcopy(self._llm_scopes),
                "options": {
                    "model_engines": MODELING_ENGINES,
                    "calibration_modes": CALIBRATION_MODES,
                    "primitive_types": PRIMITIVE_TYPES,
                    "policy_models": POLICY_MODELS,
                    "hierarchies": HIERARCHIES,
                    "scopes": {
                        "copilot": "全局自然语言交互 LLM（Copilot 默认）",
                        "modeling": "建模环节 LLM（语义建模/视觉辅助与建模页 Copilot）",
                        "training": "自适应训练 LLM（训练顾问/失败归因与训练页 Copilot）",
                    },
                },
                "presets": {
                    k: {"label": v["label"], "desc": v["desc"]} for k, v in PRESET_CONFIGS.items()
                },
            }

    def update(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        before = self.get()
        with self._lock:
            if "preset" in body and body["preset"]:
                key = str(body["preset"])
                if key not in PRESET_CONFIGS:
                    raise ValueError(f"未知配置预设 preset={key}，可选：{list(PRESET_CONFIGS)}")
                p = PRESET_CONFIGS[key]
                self._modeling = clean_modeling_cfg(p["modeling"], DEFAULT_MODELING_CONFIG)
                self._check_profile(self._modeling["llm_profile_id"], "建模 LLM")
                self._llm_scopes = dict(p["llm_scopes"])
                for sc, pid in self._llm_scopes.items():
                    self._check_profile(pid, f"作用域 {sc} 的 LLM")
                if self.rsi is not None:
                    self.rsi.update_default_config(clean_training_patch(p["training"]))
                self._save()
                return self.get()

            patch = body.get("patch") if isinstance(body.get("patch"), dict) else body
            section = body.get("section")
            if section == "modeling":
                new_m = clean_modeling_cfg(patch, self._modeling)
                self._check_profile(new_m["llm_profile_id"], "建模 LLM")
                self._modeling = new_m
            elif section == "training":
                tp = clean_training_patch(patch, self.get_training())
                self._check_profile(tp["training_llm_profile_id"], "训练 LLM")
                if self.rsi is not None:
                    self.rsi.update_default_config(tp)
            elif section == "llm_scopes":
                sp = patch.get("llm_scopes") if isinstance(patch.get("llm_scopes"), dict) else patch
                new_s = dict(self._llm_scopes)
                for k in ("copilot", "modeling", "training"):
                    if k in sp and sp[k]:
                        pid = str(sp[k])
                        self._check_profile(pid, f"作用域 {k} 的 LLM")
                        new_s[k] = pid
                # keep modeling.llm_profile_id and training.training_llm_profile_id synced
                self._llm_scopes = new_s
                self._modeling["llm_profile_id"] = new_s["modeling"]
                if self.rsi is not None:
                    self.rsi.update_default_config({"training_llm_profile_id": new_s["training"]})
            else:
                # support nested full patch {modeling: {...}, training: {...}, llm_scopes: {...}}
                if isinstance(patch.get("modeling"), dict):
                    new_m = clean_modeling_cfg(patch["modeling"], self._modeling)
                    self._check_profile(new_m["llm_profile_id"], "建模 LLM")
                    self._modeling = new_m
                if isinstance(patch.get("training"), dict):
                    tp = clean_training_patch(patch["training"], self.get_training())
                    self._check_profile(tp["training_llm_profile_id"], "训练 LLM")
                    if self.rsi is not None:
                        self.rsi.update_default_config(tp)
                if isinstance(patch.get("llm_scopes"), dict):
                    self.update({"section": "llm_scopes", "patch": patch["llm_scopes"]})
            self._save()
            return self.get()
