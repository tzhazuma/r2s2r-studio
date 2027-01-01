from __future__ import annotations

from contextlib import asynccontextmanager

import asyncio
import csv
import io
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from .job_manager import JobManager
from .models import BenchmarkImport, HostUpsert, JobCreate, LatencyRequest, PlanRequest
from .planner import SCENARIOS, apply_rule_contract, parse_dsl, semantic_match_tol, normalize_dsl_text
from .ssh_manager import SSHManager
from .store import Store

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
ROOT_DIR = BASE_DIR.parent.parent
RUNTIME_DIR = Path(os.environ.get("R2S2R_RUNTIME_DIR", str(BASE_DIR / "runtime")))

@asynccontextmanager
async def lifespan(_app: FastAPI):
    job_mgr.bind_loop(asyncio.get_event_loop())
    seeds = load_json("seed_benchmarks.json", [])
    if seeds:
        store.clear_benchmarks(source="preset")
        store.add_benchmarks(seeds, source="preset")
    yield


app = FastAPI(title="R2S2R Studio API", version="1.0.0", description="Real2Sim2Real 多引擎推理与自进化实验远程工作台", lifespan=lifespan)
_cors_origins_env = os.environ.get("R2S2R_CORS_ORIGINS", "*").strip()
CORS_ORIGINS = ["*"] if _cors_origins_env in ("", "*") else [o.strip() for o in _cors_origins_env.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def load_json(name: str, default=None):
    p = DATA_DIR / name
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


ssh_mgr = SSHManager(config_dir=RUNTIME_DIR)
store = Store(RUNTIME_DIR / "studio.db")
repair_cases = load_json("repair_cases.json", [])
job_mgr = JobManager(ssh_mgr, store, repair_cases)


@app.get("/api/health")
def health():
    return {"ok": True, "service": "r2s2r-studio", "version": "1.0.0", "time": time.time()}


@app.get("/api/hosts", response_model=list[dict[str, Any]])
def list_hosts():
    return [h.model_dump() for h in ssh_mgr.list_public()]


@app.post("/api/hosts")
def create_host(body: HostUpsert):
    h = ssh_mgr.upsert(None, body)
    return h.model_dump()


@app.put("/api/hosts/{host_id}")
def update_host(host_id: str, body: HostUpsert):
    try:
        ssh_mgr.get(host_id)
    except KeyError:
        raise HTTPException(404, "主机不存在")
    h = ssh_mgr.upsert(host_id, body)
    return h.model_dump()


@app.delete("/api/hosts/{host_id}")
def delete_host(host_id: str):
    ssh_mgr.delete(host_id)
    return {"ok": True}


@app.post("/api/hosts/{host_id}/test")
def test_host(host_id: str):
    try:
        ssh_mgr.get(host_id)
    except KeyError:
        raise HTTPException(404, "主机不存在")
    return ssh_mgr.test_connection(host_id)


@app.post("/api/hosts/{host_id}/clear-password")
def clear_host_password(host_id: str):
    ssh_mgr.clear_password(host_id)
    return {"ok": True}


@app.post("/api/hosts/test-all")
def test_all_hosts():
    import concurrent.futures
    hosts = ssh_mgr.list_public()
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(hosts) or 1)) as ex:
        results = list(ex.map(lambda h: ssh_mgr.test_connection(h.id), hosts))
    return {"results": results, "checked_at": time.time()}


@app.get("/api/settings/failover")
def get_failover():
    out = {}
    for h in ssh_mgr.list_public():
        out[h.id] = h.fallback_ids
    return out


@app.post("/api/jobs/preview")
def preview_job(body: JobCreate):
    try:
        ssh_mgr.get(body.host_id)
        from .presets import build_job_plan
        plan = build_job_plan(body.preset, body.params, repair_cases)
        return {"ok": True, "summary": plan["summary"], "preview_command": plan.get("preview_command") or plan.get("command"),
                "kind": plan["kind"], "script_preview": (plan.get("script", "")[:600] if plan["kind"] == "python_script" else None)}
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/jobs")
def create_job(body: JobCreate):
    try:
        return job_mgr.create_job(body)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/jobs")
def list_jobs(limit: int = 100):
    return {"jobs": job_mgr.list_jobs(limit)}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    j = job_mgr.get_job(job_id)
    if not j:
        raise HTTPException(404, "任务不存在")
    return j


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    j = job_mgr.cancel_job(job_id)
    if not j:
        raise HTTPException(404, "任务不存在")
    return j


@app.get("/api/jobs/{job_id}/logs.txt")
def download_job_logs(job_id: str):
    j = job_mgr.get_job(job_id, with_logs=False)
    if not j:
        raise HTTPException(404, "任务不存在")
    text = "\n".join(job_mgr.get_logs(job_id))
    return PlainTextResponse(text, headers={"Content-Disposition": f"attachment; filename=r2s2r_{job_id}.log"})


@app.websocket("/api/jobs/{job_id}/ws")
async def job_ws(ws: WebSocket, job_id: str):
    await ws.accept()
    j = job_mgr.get_job(job_id)
    if not j:
        await ws.send_json({"type": "error", "message": "job not found"})
        await ws.close()
        return
    await ws.send_json({"type": "snapshot", "job": j, "logs": job_mgr.get_logs(job_id)})
    q = job_mgr.subscribe(job_id)
    try:
        while True:
            try:
                msg = await asyncio.wait_for(q.get(), timeout=20.0)
                await ws.send_json(msg)
            except asyncio.TimeoutError:
                await ws.send_json({"type": "ping", "ts": time.time()})
                cur = job_mgr.get_job(job_id, with_logs=False)
                if cur and cur.get("status") in ("success", "failed", "cancelled", "timeout"):
                    await asyncio.sleep(0.2)
                    break
    except WebSocketDisconnect:
        pass
    finally:
        job_mgr.unsubscribe(job_id, q)
        try:
            await ws.close()
        except Exception:
            pass


@app.get("/api/benchmarks")
def list_benchmarks():
    return {"records": store.list_benchmarks()}


@app.post("/api/benchmarks/import")
def import_benchmarks(body: BenchmarkImport):
    n = store.add_benchmarks(body.records, body.source)
    return {"ok": True, "added": n}


@app.delete("/api/benchmarks/preset")
def clear_preset_benchmarks():
    store.clear_benchmarks(source="preset")
    return {"ok": True}


@app.get("/api/benchmarks/export.csv")
def export_benchmarks_csv():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["engine", "model", "host_label", "config_label", "decode_tok_s", "ttft_s", "vram_gb", "repair_sem_acc", "source", "created_at"])
    for r in store.list_benchmarks(2000):
        writer.writerow([r.get(k) for k in ("engine", "model", "host_label", "config_label", "decode_tok_s", "ttft_s", "vram_gb", "repair_sem_acc", "source", "created_at")])
    return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=r2s2r_benchmarks.csv"})


@app.get("/api/planner/scenarios")
def planner_scenarios():
    return {"scenarios": SCENARIOS}


@app.post("/api/planner/run")
async def planner_run(body: PlanRequest):
    candidate = body.candidate_dsl
    gen_info = None
    if body.generate_via_endpoint:
        if not body.endpoint:
            raise HTTPException(400, "调用远端端点生成需要填写 endpoint 配置")
        ep = body.endpoint
        url = ep.base_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url = url + ("/chat/completions" if url.endswith("/v1") else "/v1/chat/completions")
        sys_prompt = (
            "你是双臂机器人原子规划器。严格按如下文法直接输出 DSL 程序（不要输出 JSON 或 markdown 代码块）：\n"
            "PICK(臂L或R, 物体英文名, 0)\n"
            "若有交接：HANDOFF_TO_R(L, R)（左交右）或 HANDOFF_TO_L(R, L)（右交左）\n"
            "放置：PLACE_IN(臂, 容器英文名) 或 PLACE_AT(臂, 物体英文名, ABS(x, y)) 或 PLACE_AT(臂, 物体英文名, OFFSET_FROM(参照物英文名, dx, dy))。"
        )
        usr = body.user or f"Instruction: {body.instruction}"
        payload = dict(model=ep.model, messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": usr}],
                       temperature=0.0, max_tokens=300)
        payload.update(ep.extra_body or {})
        headers = {"Authorization": f"Bearer {ep.api_key}"} if ep.api_key else {}
        t0 = time.time()
        try:
            async with httpx.AsyncClient(timeout=ep.timeout_s) as client:
                resp = await client.post(url, json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()
            content = data["choices"][0]["message"].get("content") or ""
            candidate = normalize_dsl_text(content)
            gen_info = dict(url=url, model=ep.model, wall_s=round(time.time() - t0, 3), raw=content[:1000])
        except Exception as e:
            raise HTTPException(502, f"远端规划端点调用失败: {str(e)[:300]}")

    checked = normalize_dsl_text(candidate)
    with_rule = apply_rule_contract(candidate, body.user) if body.use_contract else checked
    p_before = parse_dsl(checked)
    p_after = parse_dsl(with_rule)
    cmp_after = semantic_match_tol(with_rule, body.gt) if body.gt else None
    cmp_before = semantic_match_tol(checked, body.gt) if body.gt else None
    return dict(
        model_only=checked, final_dsl=with_rule, before_parse=p_before, after_parse=p_after,
        diff_changed=(checked != with_rule), model_only_eval=cmp_before, with_rule_eval=cmp_after,
        metrics=dict(char_len=len(with_rule), approx_lines=len(with_rule.splitlines()), model_tokens_est=len(checked)),
        generation=gen_info,
    )


@app.get("/api/evolution/summary")
def evolution_summary():
    return load_json("project_summary.json", {})


@app.post("/api/latency/simulate")
def latency_simulate(body: LatencyRequest):
    data = load_json("latency_curve.json", {})
    delays = data.get("delays") or []
    curves = data.get("curves") or {}
    keys = ["F_freeze", "F_continue", "C_stale_chunk", "C_foresight_chunk"]

    def interp(arr):
        if not delays or len(arr) != len(delays):
            return None
        d = body.delay_s
        if d <= delays[0]:
            return arr[0]
        if d >= delays[-1]:
            return arr[-1]
        for i in range(len(delays) - 1):
            if delays[i] <= d <= delays[i + 1]:
                t = (d - delays[i]) / max(1e-9, delays[i + 1] - delays[i])
                return arr[i] + t * (arr[i + 1] - arr[i])
        return None

    out = {}
    friction_penalty = 0.0
    if body.friction_scale < 0.9:
        friction_penalty = min(0.45, (0.9 - body.friction_scale) * 0.6)
    for k in keys:
        arr = [x["sr"] for x in curves.get(k, []) if x.get("sr") is not None]
        trg = [x.get("trigger") or 0 for x in curves.get(k, [])]
        base_sr = interp(arr)
        base_trg = interp(trg)
        if base_sr is None:
            continue
        if k == "F_freeze" and not body.use_contract:
            sr = 0.0 if body.delay_s > 0.05 else base_sr
        elif k == "C_foresight_chunk" and not body.use_foresight:
            sr = interp([x["sr"] for x in curves["C_stale_chunk"]])
            base_trg = interp([x["trigger"] for x in curves["C_stale_chunk"]])
        elif k == "C_foresight_chunk" and body.use_contract:
            sr = base_sr
        else:
            sr = base_sr
        sr_eff = max(0.0, min(1.0, sr - friction_penalty))
        out[k] = dict(sr=round(sr_eff, 4), trigger_rate=round((base_trg or 0.0) + (0.08 if body.friction_scale < 0.9 else 0.0), 4))
    return dict(delays=delays, curves=curves, selected=out, note="基于 128 种子真实 MuJoCo 实测曲线插值与 StressBench 摩擦失配趋势预览；远程精确实验可在任务中心下发 MuJoCo 脚本")


_frontend_dist_env = os.environ.get("R2S2R_FRONTEND_DIST")
DIST_DIR = Path(_frontend_dist_env).expanduser().resolve() if _frontend_dist_env else ROOT_DIR / "frontend" / "dist"


@app.get("/api/serve-info")
def serve_info():
    return {"dist_built": DIST_DIR.exists(), "version": "1.0.0"}


if DIST_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")


try:
    from .platform_api import register_platform
    register_platform(app, ssh_mgr, RUNTIME_DIR)
except Exception as _sim_import_err:
    import logging
    logging.getLogger("r2s2r").warning("仿真扩展未安装（可运行 pip install -r requirements-sim.txt 启用建模与仿真路由）：%s", _sim_import_err)


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(404, "Not found")
    if DIST_DIR.exists():
        target = DIST_DIR / full_path
        if full_path and target.exists() and target.is_file():
            return FileResponse(str(target))
        return FileResponse(str(DIST_DIR / "index.html"))
    return PlainTextResponse("R2S2R Studio backend running. Build frontend with `cd frontend && npm run build` or run `npm run dev`.")
