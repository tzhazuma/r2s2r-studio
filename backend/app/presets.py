from __future__ import annotations
import re

import json
from typing import Any


def _clean_libdir(v: Any) -> str:
    s = _clean_str(v, "lib_dir", 600, required=True)
    if not re.fullmatch(r"[A-Za-z0-9_./:-]+", s):
        raise ValueError("lib_dir 只允许路径与冒号分隔符")
    return s


def _clean_str(v: Any, name: str, max_len: int = 300, required: bool = False) -> str:
    s = str(v or "").strip()
    if required and not s:
        raise ValueError(f"参数 {name} 不能为空")
    if len(s) > max_len or "\n" in s or "\r" in s or "\x00" in s:
        raise ValueError(f"参数 {name} 含非法字符或超长")
    return s


def _int(v: Any, name: str, lo: int, hi: int, default: int) -> int:
    if v is None or v == "":
        return default
    iv = int(v)
    if iv < lo or iv > hi:
        raise ValueError(f"参数 {name} 超出范围 [{lo},{hi}]")
    return iv


def _float(v: Any, name: str, lo: float, hi: float, default: float) -> float:
    if v is None or v == "":
        return default
    fv = float(v)
    if fv < lo or fv > hi:
        raise ValueError(f"参数 {name} 超出范围 [{lo},{hi}]")
    return fv


def _gpus(v: Any) -> list[int]:
    if v is None or v == "":
        return [0]
    if isinstance(v, str):
        parts = [p for p in v.replace(" ", "").split(",") if p != ""]
        out = [int(p) for p in parts]
    else:
        out = [int(x) for x in v]
    if not out or len(out) > 8 or any(x < 0 or x > 31 for x in out) or len(set(out)) != len(out):
        raise ValueError("gpus 必须是 1–8 个不重复的 GPU 编号（0–31）")
    return out


def _extra_flags(v: Any) -> list[str]:
    if not v:
        return []
    if isinstance(v, str):
        items = [x for x in v.split() if x]
    else:
        items = [str(x) for x in v]
    clean = []
    for s in items:
        s = s.strip()
        if not s or len(s) > 80 or any(c in s for c in (";", "|", "&", "`", "$", "(", ")", "\n", "\r", "\x00", "'", '"')):
            raise ValueError(f"extra_flags 含不安全 token: {s}")
        clean.append(s)
    if len(clean) > 30:
        raise ValueError("extra_flags 最多 30 项")
    return clean


RUNNER_SRC = r'''import os, sys, json, time, subprocess, urllib.request, signal, re, shutil, concurrent.futures

CFG = json.loads(r"""__CFG_JSON__""")
ENGINE = CFG["engine"]
PORT = CFG["port"]

def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)

def normalize_dsl_text(cd):
    s = (cd or "").strip()
    s = re.sub(r"[\s;；]+(?=(?:PICK|PLACE_IN|PLACE_AT|HANDOFF_TO_R|HANDOFF_TO_L)\s*\()", "\n", s)
    s = re.sub(r"\s*,\s*", ", ", s)
    return "\n".join(ln.strip() for ln in s.splitlines() if ln.strip())

def _parse_simple(dsl):
    out = []
    cur = None
    for raw in (dsl or "").replace(";", "\n").splitlines():
        ln = raw.strip()
        if not ln:
            continue
        m = re.match(r"^PICK\(([LR]),\s*([A-Za-z0-9_]+),\s*(\d+)\)$", ln)
        if m:
            cur = dict(pick=m.group(1), obj=m.group(2), g=int(m.group(3)), ho=None, place=None)
            out.append(cur); continue
        if cur is None:
            return None
        if ln.startswith("HANDOFF_TO_R"):
            cur["ho"] = "R"
        elif ln.startswith("HANDOFF_TO_L"):
            cur["ho"] = "L"
        else:
            pm = re.match(r"^PLACE_(IN|AT)\(([LR]),\s*([A-Za-z0-9_]+)(?:,\s*(.*))?\)$", ln)
            if not pm:
                return None
            nums = tuple(float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", pm.group(4) or "")) if pm.group(2) == "PLACE_AT" or pm.group(1) == "AT" else ()
            nums = tuple(float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", ln.split(",", 2)[2] if len(ln.split(",", 2)) > 2 else ""))
            ref_m = re.search(r"OFFSET_FROM\(\s*([A-Za-z0-9_]+)", ln)
            cur["place"] = (pm.group(1), pm.group(2), ref_m.group(1) if ref_m else None, nums)
    return out if out else None

def sem_match(pred, gt, tol=0.5):
    a, b = _parse_simple(pred), _parse_simple(gt)
    if a is None or b is None or len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x["pick"] != y["pick"] or x["obj"] != y["obj"] or x["g"] != y["g"] or x["ho"] != y["ho"] or x["place"] is None or y["place"] is None:
            return False
        pa, pb = x["place"], y["place"]
        if pa[0] != pb[0] or pa[1] != pb[1] or pa[2] != pb[2] or len(pa[3]) != len(pb[3]):
            return False
        if any(abs(u - v) > tol for u, v in zip(pa[3], pb[3])):
            return False
    return True

CASES = CFG.get("cases") or []
EVAL_DSL = CFG.get("eval_dsl", True)

def http_json(method, url, payload=None, timeout=240):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

def stream_chat(body, timeout=240):
    body = dict(body)
    body["stream"] = True
    body["stream_options"] = {"include_usage": True}
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions",
                                 data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
    t0 = time.time()
    ttft = None; t_first_abs = None; t_last = None; n_tok_chunks = 0; text_parts = []; usage = {}
    with urllib.request.urlopen(req, timeout=timeout) as r:
        buf = b""
        while True:
            chunk = r.read1(65536) if hasattr(r, "read1") else r.read(4096)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                ds = line[5:].strip()
                if ds == "[DONE]":
                    break
                try:
                    obj = json.loads(ds)
                except Exception:
                    continue
                if obj.get("usage"):
                    usage = obj["usage"]
                ch = (obj.get("choices") or [{}])[0]
                delta = ch.get("delta") or {}
                txt = delta.get("content") or ""
                rt = delta.get("reasoning_content") or ""
                if txt or rt:
                    now = time.time()
                    if ttft is None:
                        ttft = now - t0; t_first_abs = now
                    t_last = now
                    n_tok_chunks += 1
                    if txt:
                        text_parts.append(txt)
    t_end = time.time()
    comp_toks = int(usage.get("completion_tokens") or n_tok_chunks)
    dec_dur = max(1e-3, (t_last - t_first_abs)) if (t_last and t_first_abs and t_last > t_first_abs) else (t_end - t0)
    return dict(text="".join(text_parts), ttft_s=round(ttft or 0.0, 4), wall_s=round(t_end - t0, 3),
                comp_tokens=comp_toks, prompt_tokens=int(usage.get("prompt_tokens") or 0),
                decode_tok_s=round(max(0, comp_toks - 1) / dec_dur, 2) if comp_toks > 1 else 0.0)

def eval_repair():
    if not EVAL_DSL or not CASES:
        return dict(skipped=True)
    sys_msg = (
        "你是机器人分层规划器的故障归因与纠错专家。输入给出桌面物体坐标、用户指令、以及规划器生成的错误DSL计划。"
        "DSL格式：PICK(臂,物体,g) 后跟可选 HANDOFF_TO_R(L,R) 或 HANDOFF_TO_L(R,L)，再跟 PLACE_IN(臂,容器) 或 PLACE_AT(臂,物体,ABS(x,y)/OFFSET_FROM(ref,dx,dy))。"
        "规则：x<0默认左臂L、x>=0默认右臂R（除非明确交接）；交接后由接手方放置。"
        '直接只输出一个JSON对象：{"error_type": "arm_choice", "corrected_dsl": "修正后的完整DSL字符串"}'
    )
    n_json = n_fix = 0
    walls = []
    t_rep0 = time.time()
    done_n = 0
    for i, c in enumerate(CASES):
        if time.time() - t_rep0 > CFG.get("repair_budget_s", 240) and done_n >= 1:
            log(f"repair time budget reached after {done_n} cases")
            break
        done_n += 1
        usr = f"{c['user']}\n\n错误规划DSL：\n{c['pred']}"
        body = dict(model="m", messages=[{"role": "system", "content": sys_msg}, {"role": "user", "content": usr}],
                    max_tokens=CFG.get("max_tokens", 360), temperature=0.0)
        if CFG.get("no_think", True):
            body["chat_template_kwargs"] = {"enable_thinking": False}
        t0 = time.time()
        try:
            resp = http_json("POST", f"http://127.0.0.1:{PORT}/v1/chat/completions", body, timeout=240)
            msg = resp["choices"][0]["message"]
            content = (msg.get("content") or "").strip()
        except Exception:
            content = ""
        walls.append(round(time.time() - t0, 2))
        j_ok = False; s_ok = False
        try:
            m_j = re.search(r"\{.*\}", content, re.S)
            if m_j:
                obj = json.loads(m_j.group(0)); j_ok = True
                cd = obj.get("corrected_dsl")
                if isinstance(cd, str) and cd.strip():
                    norm = normalize_dsl_text(cd)
                    s_ok = sem_match(norm, c["gt"], tol=0.5)
        except Exception:
            pass
        n_json += int(j_ok); n_fix += int(s_ok)
        log(f"repair {i}: json={j_ok} exact_norm={s_ok} t={walls[-1]}s")
    n = max(1, done_n)
    return dict(n=done_n, planned_n=len(CASES), json_valid_rate=round(n_json/n, 4), norm_sem_rate=round(n_fix/n, 4), norm_exact_rate=round(n_fix/n, 4), mean_case_wall_s=round(sum(walls)/n, 2))

def gpu_used_map():
    ids = CFG.get("gpus", [0])
    try:
        out = subprocess.check_output(["nvidia-smi", "--query-gpu=index,memory.used,memory.free", "--format=csv,noheader,nounits"]).decode()
        m = {}
        for ln in out.strip().splitlines():
            i, u, f = [x.strip() for x in ln.split(",")]
            if int(i) in ids:
                m[int(i)] = dict(used_mib=int(u), free_mib=int(f))
        return m
    except Exception:
        return {}

env = dict(os.environ, CUDA_VISIBLE_DEVICES=",".join(str(g) for g in CFG.get("gpus", [0])))
logp = f"/tmp/r2s2r_srv_{ENGINE}_{PORT}.log"
gpu_before = gpu_used_map()
cmd = CFG["cmd"]
log("CMD:", " ".join(cmd))
with open(logp, "w") as lf:
    t0 = time.time()
    proc = subprocess.Popen(cmd, env=env, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        ready = False
        while time.time() - t0 < CFG.get("startup_timeout_s", 600):
            if proc.poll() is not None:
                break
            try:
                r = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=3)
                if r.status == 200:
                    if ENGINE == "basalt":
                        try:
                            hb = json.loads(r.read().decode() or "{}")
                            if hb.get("loaded", True) is False:
                                time.sleep(2); continue
                        except Exception:
                            pass
                    ready = True; break
            except Exception:
                pass
            time.sleep(2)
        result = dict(engine=ENGINE, model=CFG.get("model_label", CFG.get("model", "")), flags=cmd[1:], config=CFG.get("label", ""),
                      startup_s=round(time.time() - t0, 1), ready=ready, port=PORT)
        if ready:
            time.sleep(4)
            result["gpu_after"] = gpu_used_map()
            result["vram_delta_gb"] = round(sum(v["used_mib"] for v in result["gpu_after"].values()) - sum(v["used_mib"] for v in gpu_before.values()), 1) / 1024 if result["gpu_after"] else None
            if result["vram_delta_gb"] is not None:
                result["vram_delta_gb"] = round(result["vram_delta_gb"], 2)
            result["server_rss_gb"] = (lambda: next((round(int(l.split()[1])/1048576, 2) for l in open(f"/proc/{proc.pid}/status") if l.startswith("VmRSS:")), None))()
            s1 = stream_chat(dict(model="m", messages=[{"role": "user", "content": "桌面场景：黄色方块在(-19.2, 3.1)，橙色方块在(12.4, -2.0)，白色篮子在(7.1, 1.0)。请给出放置顺序建议并简述理由。"}], max_tokens=128, temperature=0.0, chat_template_kwargs=({"reasoning_effort": CFG["reasoning_effort"]} if CFG.get("reasoning_effort") else {"enable_thinking": False})))
            result["single"] = s1
            nc = CFG.get("concurrency", 4)
            tc0 = time.time()
            with concurrent.futures.ThreadPoolExecutor(max_workers=nc) as ex:
                outs = list(ex.map(lambda i: stream_chat(dict(model="m", messages=[{"role": "user", "content": f"任务{i+1}：给出双臂协作抓取放置的安全检查清单。"}], max_tokens=96, temperature=0.0, chat_template_kwargs=({"reasoning_effort": CFG["reasoning_effort"]} if CFG.get("reasoning_effort") else {"enable_thinking": False}))), range(nc)))
            wall_c = time.time() - tc0
            tot_tok = sum(o["comp_tokens"] for o in outs)
            result["concurrency"] = dict(n=nc, wall_s=round(wall_c, 2), total_tokens=tot_tok, agg_tok_s=round(tot_tok / max(0.01, wall_c), 2))
            result["repair"] = eval_repair()
        else:
            tail = ""
            try:
                tail = open(logp, errors="ignore").read()[-2500:]
            except Exception:
                pass
            result["log_tail"] = tail
        print("__R2S2R_JSON_BEGIN__")
        print(json.dumps(result, ensure_ascii=False))
        print("__R2S2R_JSON_END__", flush=True)
    finally:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            pass
        time.sleep(5)
        try:
            if proc.poll() is None:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass
'''


def build_job_plan(preset: str, params: dict[str, Any], default_cases: list[dict]) -> dict[str, Any]:
    """Returns dict with kind ('command' | 'python_script'), command or script, python_bin, summary."""
    if preset == "gpu_survey":
        cmd = (
            "hostname; nvidia-smi --query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu "
            "--format=csv,noheader 2>/dev/null || echo NO_GPU; free -m | head -2; uptime"
        )
        return dict(kind="command", command=cmd, summary="远程 GPU / 内存 / 负载巡检")

    if preset == "remote_command":
        if not params.get("confirm"):
            raise ValueError("执行自定义远程命令需要勾选确认（confirm=true）")
        raw_cmd = _clean_str(params.get("command"), "command", max_len=2000, required=True)
        timeout_s = _int(params.get("timeout_s"), "timeout_s", 3, 3600, 120)
        return dict(kind="command", command=raw_cmd, timeout_s=timeout_s, summary=f"自定义命令（超时 {timeout_s}s）")

    if preset == "remote_script":
        code = str(params.get("script") or "")
        if not code.strip():
            raise ValueError("远程 Python 脚本不能为空")
        if len(code) > 60000 or "\x00" in code:
            raise ValueError("脚本过大或含 NUL 字符")
        py_bin = _clean_str(params.get("python_bin") or "python3", "python_bin", 200)
        timeout_s = _int(params.get("timeout_s"), "timeout_s", 5, 7200, 600)
        return dict(kind="python_script", script=code, python_bin=py_bin, timeout_s=timeout_s, summary="上传并运行远程 Python 脚本")

    model = _clean_str(params.get("model"), "model", 500, required=True)
    gpus = _gpus(params.get("gpus"))
    port = _int(params.get("port"), "port", 1024, 65535, 18420)
    conc = _int(params.get("concurrency"), "concurrency", 1, 16, 4)
    n_cases = _int(params.get("n_cases"), "n_cases", 0, len(default_cases) if default_cases else 12, 12)
    cases = default_cases[:n_cases] if n_cases > 0 else []
    label = _clean_str(params.get("label") or "", "label", 120)
    re_eff = _clean_str(params.get("reasoning_effort") or "", "reasoning_effort", 20)
    if re_eff and re_eff not in ("none", "low", "medium", "high", "xhigh"):
        raise ValueError("reasoning_effort 只允许 none/low/medium/high/xhigh")

    if preset == "llamacpp_bench":
        ll_bin = _clean_str(params.get("llama_bin") or "llama-server", "llama_bin", 300, required=True)
        ctx = _int(params.get("ctx"), "ctx", 1024, 131072, 16384)
        par = _int(params.get("parallel"), "parallel", 1, 16, 4)
        cmd = [ll_bin, "-m", model, "--host", "127.0.0.1", "--port", str(port), "-c", str(ctx), "-np", str(par), "--jinja"]
        if params.get("kv_quant", True):
            cmd += ["-ctk", "q8_0", "-ctv", "q8_0"]
        cmd += ["-ngl", str(_int(params.get("ngl"), "ngl", 0, 200, 99))]
        if params.get("cmoe"):
            cmd.append("-cmoe")
        elif params.get("ncmoe") is not None and params.get("ncmoe") != "":
            cmd += ["-ncmoe", str(_int(params.get("ncmoe"), "ncmoe", 0, 200, 36))]
        if params.get("nkvo"):
            cmd.append("-nkvo")
        if params.get("split_mode"):
            sm = _clean_str(params.get("split_mode"), "split_mode", 20)
            if sm not in ("none", "layer", "row"):
                raise ValueError("split_mode 只允许 none/layer/row")
            cmd += ["--split-mode", sm]
        if params.get("tensor_split"):
            ts = _clean_str(params.get("tensor_split"), "tensor_split", 80)
            if not all(ch in "0123456789.," for ch in ts):
                raise ValueError("tensor_split 格式非法")
            cmd += ["--tensor-split", ts]
        cmd += _extra_flags(params.get("extra_flags"))
        engine = "llama.cpp"
        py_bin_runner = _clean_str(params.get("runner_python") or "python3", "runner_python", 200)
        extra_env = {}
        if params.get("lib_dir"):
            extra_env["LD_LIBRARY_PATH"] = _clean_libdir(params.get("lib_dir"))

    elif preset == "vllm_bench":
        py_bin = _clean_str(params.get("python_bin") or "python", "python_bin", 300, required=True)
        tp = _int(params.get("tp"), "tp", 1, 8, min(2, len(gpus)) if len(gpus) > 1 else 1)
        gmu = _float(params.get("gpu_mem_util"), "gpu_mem_util", 0.05, 0.98, 0.30)
        coff = _float(params.get("cpu_offload_gb"), "cpu_offload_gb", 0.0, 256.0, 10.0)
        kv = _clean_str(params.get("kv_cache_dtype") or "fp8", "kv_cache_dtype", 30)
        if kv not in ("auto", "bfloat16", "float16", "fp8", "fp8_e4m3", "fp8_e5m2", "int8_per_token_head"):
            raise ValueError("kv_cache_dtype 不受支持")
        maxlen = _int(params.get("max_model_len"), "max_model_len", 512, 262144, 4096)
        mns = _int(params.get("max_num_seqs"), "max_num_seqs", 1, 128, 4)
        cmd = [py_bin, "-m", "vllm.entrypoints.openai.api_server", "--model", model, "--served-model-name", "m",
               "--host", "127.0.0.1", "--port", str(port), "--tensor-parallel-size", str(tp),
               "--gpu-memory-utilization", str(gmu), "--cpu-offload-gb", str(coff),
               "--kv-cache-dtype", kv, "--max-model-len", str(maxlen), "--max-num-seqs", str(mns)]
        if params.get("enforce_eager", True):
            cmd.append("--enforce-eager")
        if params.get("trust_remote_code", False):
            cmd.append("--trust-remote-code")
        cmd += _extra_flags(params.get("extra_flags"))
        engine = "vLLM"
        py_bin_runner = py_bin
        extra_env = {}

    elif preset == "basalt_bench":
        basalt_bin = _clean_str(params.get("basalt_bin") or "basalt", "basalt_bin", 300, required=True)
        kv = _clean_str(params.get("kv") or "int8", "kv", 20)
        if kv not in ("fp16", "int8", "nvfp4"):
            raise ValueError("kv 格式不受支持")
        mctx = _int(params.get("max_context"), "max_context", 2048, 1048576, 8192)
        ple = _clean_str(params.get("ple_io") or "direct", "ple_io", 20)
        if ple not in ("direct", "ram"):
            raise ValueError("ple_io 只允许 direct/ram")
        cmd = [basalt_bin, "serve", model, "--host", "127.0.0.1", "--port", str(port), "--max-running", "4",
               "--max-context", str(mctx), "--kv", kv, "--ple-io", ple]
        if gpus != [0] or len(gpus) > 1:
            cmd += ["--gpu", ",".join(str(g) for g in gpus)]
        if len(gpus) > 1 and params.get("gpu_mode"):
            gm = _clean_str(params.get("gpu_mode"), "gpu_mode", 20)
            if gm not in ("peer", "split", "tensor", "pool"):
                raise ValueError("gpu_mode 只允许 peer/split/tensor/pool")
            cmd += ["--gpu-mode", gm]
        if re_eff:
            cmd += ["--reasoning-effort", re_eff]
        if params.get("drafter") and params.get("drafter") != "default":
            cmd += ["--drafter", _clean_str(params.get("drafter"), "drafter", 20)]
        cmd += _extra_flags(params.get("extra_flags"))
        engine = "basalt"
        py_bin_runner = _clean_str(params.get("runner_python") or "python3", "runner_python", 200)
        extra_env = {}
        if params.get("lib_dir"):
            extra_env["LD_LIBRARY_PATH"] = _clean_libdir(params.get("lib_dir"))
    else:
        raise ValueError(f"不支持的 preset: {preset}")

    cfg = dict(engine=engine, model=model, model_label=params.get("model_label") or model, port=port, gpus=gpus,
               cmd=cmd, cases=cases, concurrency=conc, eval_dsl=(n_cases > 0), no_think=params.get("no_think", True),
               label=label, reasoning_effort=re_eff, startup_timeout_s=_int(params.get("startup_timeout_s"), "startup_timeout_s", 60, 1800, 600),
               max_tokens=_int(params.get("max_tokens"), "max_tokens", 64, 1024, 360))
    script = RUNNER_SRC.replace("__CFG_JSON__", json.dumps(cfg, ensure_ascii=False))
    if extra_env.get("LD_LIBRARY_PATH"):
        script = "import os\nos.environ['LD_LIBRARY_PATH'] = " + json.dumps(extra_env["LD_LIBRARY_PATH"]) + " + ':' + os.environ.get('LD_LIBRARY_PATH', '')\n" + script
    preview_cmd = " ".join(cmd)
    return dict(kind="python_script", script=script, python_bin=py_bin_runner, timeout_s=_int(params.get("timeout_s"), "timeout_s", 60, 7200, 1800),
                summary=f"{engine} 基准测试", preview_command=preview_cmd)
