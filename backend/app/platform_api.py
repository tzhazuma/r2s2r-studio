# -*- coding: utf-8 -*-
"""Platform API wiring for R2S2R Studio (Real2Sim modeling, RSI evolution,
live simulation, Copilot agent, real-robot deployment).

Main entry point::

    from app.platform_api import register_platform
    register_platform(app, ssh_mgr, runtime_dir)

``register_platform`` is idempotent per app and creates/reuses service
singletons keyed by the resolved runtime directory.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from .agent_copilot import AgentService
from .deployment_manager import DeploymentService
from .modeling_pipeline import TwinModelingService
from .rsi_sim_engine import EvolveService

_SERVICES: dict[str, "PlatformServices"] = {}


class PlatformServices:
    def __init__(self, runtime_dir: Path, ssh_mgr: Any = None):
        self.runtime_dir = Path(runtime_dir)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.ssh_mgr = ssh_mgr
        self.modeling = TwinModelingService(self.runtime_dir)
        self.rsi = EvolveService(self.runtime_dir, modeling=self.modeling)
        self.deploy = DeploymentService(self.runtime_dir, modeling=self.modeling, rsi=self.rsi, ssh_mgr=ssh_mgr)
        self.agent = AgentService(self.runtime_dir, modeling=self.modeling, rsi=self.rsi, deploy=self.deploy)


def _raise_http(e: Exception):
    if isinstance(e, HTTPException):
        raise e
    if isinstance(e, PermissionError):
        raise HTTPException(400, str(e))
    if isinstance(e, KeyError):
        raise HTTPException(404, str(e).strip("'\""))
    if isinstance(e, ValueError):
        raise HTTPException(400, str(e))
    raise HTTPException(500, str(e))


async def _json_body(request: Request, default: Any = None) -> Any:
    try:
        return await request.json()
    except Exception:
        return {} if default is None else default


def _build_router(svc: PlatformServices) -> APIRouter:
    router = APIRouter()

    # ================================================================ Twin
    @router.get("/api/twin/projects")
    def twin_list_projects():
        try:
            return {"items": svc.modeling.list_projects()}
        except Exception as e:
            _raise_http(e)

    @router.post("/api/twin/projects")
    async def twin_create_project(request: Request):
        ctype = (request.headers.get("content-type") or "").lower()
        name = "未命名场景"
        description = ""
        square_mm = 25.0
        mode = "auto_cv"
        objects_json = ""
        file_list: list[tuple[str, bytes]] = []
        if "multipart/form-data" in ctype or "application/x-www-form-urlencoded" in ctype:
            try:
                form = await request.form()
            except Exception as e:
                raise HTTPException(400, f"无法解析表单：{str(e)[:200]}")
            name = str(form.get("name") or name)
            description = str(form.get("description") or "")
            objects_json = str(form.get("objects_json") or "")
            raw_sq = form.get("square_mm")
            try:
                square_mm = float(raw_sq) if raw_sq not in (None, "") else 25.0
            except (TypeError, ValueError):
                square_mm = 25.0
            mode = str(form.get("mode") or mode)
            uploads = []
            for key in ("files", "file", "files[]"):
                try:
                    uploads.extend(form.getlist(key))
                except Exception:
                    pass
            for f in uploads:
                if hasattr(f, "read"):
                    try:
                        data = await f.read()
                    except Exception:
                        data = b""
                    fname = getattr(f, "filename", None) or "upload.bin"
                    if data:
                        file_list.append((fname, data))
        else:
            body = await _json_body(request, {})
            if isinstance(body, dict):
                name = str(body.get("name") or name)
                description = str(body.get("description") or "")
                mode = str(body.get("mode") or mode)
                try:
                    square_mm = float(body.get("square_mm") or 25.0)
                except (TypeError, ValueError):
                    square_mm = 25.0
                if isinstance(body.get("objects"), list):
                    objects_json = json.dumps(body["objects"], ensure_ascii=False)
                elif isinstance(body.get("objects_json"), str):
                    objects_json = body["objects_json"]
        try:
            project = await run_in_threadpool(
                svc.modeling.create_project, name, description, file_list, square_mm, mode, objects_json
            )
            return {"project": project}
        except Exception as e:
            _raise_http(e)

    @router.get("/api/twin/active")
    def twin_active():
        try:
            return svc.modeling.active_project()
        except Exception as e:
            _raise_http(e)

    @router.get("/api/twin/{pid}")
    def twin_get(pid: str):
        try:
            return {"project": svc.modeling.get_project(pid)}
        except Exception as e:
            _raise_http(e)

    @router.post("/api/twin/{pid}/objects")
    async def twin_update_objects(pid: str, request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        try:
            project = await run_in_threadpool(svc.modeling.update_objects, pid, body)
            return {"project": project}
        except Exception as e:
            _raise_http(e)

    @router.post("/api/twin/{pid}/select")
    def twin_select(pid: str):
        try:
            active_id = svc.modeling.set_active(pid)
            return {"ok": True, "active_id": active_id}
        except Exception as e:
            _raise_http(e)

    @router.get("/api/twin/{pid}/file/{kind}")
    def twin_file(pid: str, kind: str):
        try:
            path, media, fname = svc.modeling.get_file(pid, kind)
        except Exception as e:
            _raise_http(e)
        if not Path(path).exists():
            raise HTTPException(404, f"文件尚未生成: {kind}")
        if kind in ("xml", "usd", "usda", "json"):
            return FileResponse(str(path), media_type=media, filename=fname)
        return FileResponse(str(path), media_type=media, headers={"Cache-Control": "no-store"})

    @router.get("/api/twin/{pid}/download")
    def twin_download(pid: str):
        try:
            data = svc.modeling.export_zip_bytes(pid)
        except Exception as e:
            _raise_http(e)
        return Response(
            content=data, media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{pid}.zip"'},
        )

    # ============================================================== Evolve
    @router.get("/api/evolve/default-config")
    def evolve_default_config():
        try:
            return {"config": svc.rsi.default_config()}
        except Exception as e:
            _raise_http(e)

    @router.put("/api/evolve/default-config")
    async def evolve_update_default_config(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        try:
            cfg = svc.rsi.update_default_config(body)
            return {"config": cfg}
        except Exception as e:
            _raise_http(e)

    @router.get("/api/evolve/jobs")
    def evolve_list_jobs():
        try:
            return {"items": svc.rsi.list_jobs()}
        except Exception as e:
            _raise_http(e)

    @router.post("/api/evolve/jobs")
    async def evolve_create_job(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        try:
            job = await run_in_threadpool(svc.rsi.create_job, body)
            return {"job": job}
        except Exception as e:
            _raise_http(e)

    @router.get("/api/evolve/jobs/{jid}")
    def evolve_get_job(jid: str):
        try:
            return {"job": svc.rsi.get_job(jid)}
        except Exception as e:
            _raise_http(e)

    @router.post("/api/evolve/jobs/{jid}/stop")
    def evolve_stop_job(jid: str):
        try:
            return {"job": svc.rsi.stop_job(jid)}
        except Exception as e:
            _raise_http(e)

    @router.get("/api/evolve/jobs/{jid}/export")
    def evolve_export_job(jid: str):
        try:
            data = svc.rsi.export_zip(jid)
        except Exception as e:
            _raise_http(e)
        return Response(
            content=data, media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{jid}_model.zip"'},
        )

    # ================================================================= Sim
    @router.get("/api/sim/live.mjpeg")
    def sim_live_mjpeg():
        try:
            svc.rsi.live.ensure_started()
        except Exception as e:
            _raise_http(e)
        return StreamingResponse(
            svc.rsi.live.mjpeg_generator(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/api/sim/frame.jpg")
    def sim_frame_jpg():
        try:
            frame = svc.rsi.live.get_frame(10.0)
        except Exception as e:
            _raise_http(e)
        if frame is None:
            raise HTTPException(503, "实时仿真画面尚未就绪")
        return Response(content=frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @router.get("/api/sim/live/state")
    def sim_live_state():
        try:
            svc.rsi.live.ensure_started()
            return svc.rsi.live.get_state()
        except Exception as e:
            _raise_http(e)

    @router.post("/api/sim/live/config")
    async def sim_live_config(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        try:
            return svc.rsi.live.update_config(body)
        except Exception as e:
            _raise_http(e)

    # =============================================================== Agent
    @router.get("/api/agent/profiles")
    def agent_list_profiles():
        try:
            return {"items": svc.agent.list_profiles()}
        except Exception as e:
            _raise_http(e)

    @router.post("/api/agent/profiles")
    async def agent_create_profile(request: Request):
        body = await _json_body(request, {})
        try:
            return {"profile": svc.agent.create_profile(body if isinstance(body, dict) else {})}
        except Exception as e:
            _raise_http(e)

    @router.put("/api/agent/profiles/{pid}")
    async def agent_update_profile(pid: str, request: Request):
        body = await _json_body(request, {})
        try:
            return {"profile": svc.agent.update_profile(pid, body if isinstance(body, dict) else {})}
        except Exception as e:
            _raise_http(e)

    @router.post("/api/agent/test")
    async def agent_test(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        profile_id = body.get("profile_id") or "local-openai"
        try:
            return await run_in_threadpool(
                svc.agent.test_connection, profile_id, body.get("base_url"), body.get("model"), body.get("api_key")
            )
        except Exception as e:
            _raise_http(e)

    @router.post("/api/agent/chat")
    async def agent_chat(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            raise HTTPException(400, "message 不能为空")
        try:
            return await run_in_threadpool(
                svc.agent.chat, message, body.get("profile_id"), body.get("session_id")
            )
        except Exception as e:
            _raise_http(e)

    # ============================================================== Deploy
    @router.get("/api/deploy/packages")
    def deploy_list_packages():
        try:
            return {"items": svc.deploy.list_packages()}
        except Exception as e:
            _raise_http(e)

    @router.post("/api/deploy/packages")
    async def deploy_create_package(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        try:
            pkg = await run_in_threadpool(svc.deploy.create_package, body)
            return {"package": pkg}
        except Exception as e:
            _raise_http(e)

    @router.get("/api/deploy/packages/{pid}/download")
    def deploy_download_package(pid: str):
        try:
            data = svc.deploy.package_zip_bytes(pid)
        except Exception as e:
            _raise_http(e)
        return Response(
            content=data, media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{pid}.zip"'},
        )

    @router.post("/api/deploy/preflight")
    async def deploy_preflight(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        package_id = str(body.get("package_id") or "")
        host_id = str(body.get("host_id") or "")
        if not package_id or not host_id:
            raise HTTPException(400, "需要 package_id 与 host_id")
        try:
            return await run_in_threadpool(svc.deploy.preflight, package_id, host_id)
        except Exception as e:
            _raise_http(e)

    @router.post("/api/deploy/dispatch")
    async def deploy_dispatch(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        package_id = str(body.get("package_id") or "")
        host_id = str(body.get("host_id") or "")
        if not package_id or not host_id:
            raise HTTPException(400, "需要 package_id 与 host_id")
        try:
            return await run_in_threadpool(
                svc.deploy.dispatch, package_id, host_id,
                body.get("confirm"), str(body.get("mode") or "dry_run"),
            )
        except Exception as e:
            _raise_http(e)

    @router.post("/api/deploy/stop")
    async def deploy_stop(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        host_id = str(body.get("host_id") or "")
        if not host_id:
            raise HTTPException(400, "需要 host_id")
        try:
            return await run_in_threadpool(svc.deploy.stop_remote, host_id)
        except Exception as e:
            _raise_http(e)

    @router.get("/api/deploy/feedback")
    def deploy_get_feedback():
        try:
            return svc.deploy.list_feedback()
        except Exception as e:
            _raise_http(e)

    @router.post("/api/deploy/feedback")
    async def deploy_post_feedback(request: Request):
        ctype = (request.headers.get("content-type") or "").lower()
        try:
            if "multipart/form-data" in ctype or "application/x-www-form-urlencoded" in ctype:
                form = await request.form()
                notes = str(form.get("notes") or "")
                upload = None
                for key in ("file", "files", "feedback_file", "files[]"):
                    try:
                        items = form.getlist(key)
                    except Exception:
                        items = []
                    for it in items:
                        if hasattr(it, "read"):
                            upload = it
                            break
                    if upload is not None:
                        break
                if upload is not None:
                    data = await upload.read()
                    fname = getattr(upload, "filename", None) or "feedback.json"
                    res = await run_in_threadpool(svc.deploy.add_feedback_file, fname, data, notes)
                    return res
                payload: dict[str, Any] = {"notes": notes}
                if form.get("success") not in (None, ""):
                    payload["success"] = str(form.get("success")).lower() in ("true", "1", "yes", "成功")
                if form.get("failure_reason") not in (None, ""):
                    payload["failure_reason"] = form.get("failure_reason")
                return svc.deploy.add_feedback(payload, source="form")
            body = await _json_body(request, {})
            if not isinstance(body, dict):
                raise HTTPException(400, "请求体必须是 JSON 对象")
            return svc.deploy.add_feedback(body, source="api")
        except HTTPException:
            raise
        except Exception as e:
            _raise_http(e)

    @router.post("/api/deploy/reoptimize")
    async def deploy_reoptimize(request: Request):
        body = await _json_body(request, {})
        if not isinstance(body, dict):
            raise HTTPException(400, "请求体必须是 JSON 对象")
        try:
            return await run_in_threadpool(svc.deploy.reoptimize, body)
        except Exception as e:
            _raise_http(e)

    return router


def register_platform(app: FastAPI, ssh_mgr: Any = None, runtime_dir: str | Path = None) -> None:
    """Register all platform routes on ``app`` (idempotent)."""
    if getattr(app.state, "_r2s2r_platform_registered", False):
        return
    if runtime_dir is None:
        runtime_dir = Path(__file__).resolve().parent / "runtime"
    rd = Path(runtime_dir).expanduser()
    try:
        rd = rd.resolve()
    except Exception:
        pass
    rd.mkdir(parents=True, exist_ok=True)
    key = str(rd)
    svc = _SERVICES.get(key)
    if svc is None:
        svc = PlatformServices(rd, ssh_mgr=ssh_mgr)
        _SERVICES[key] = svc
    elif svc.ssh_mgr is None and ssh_mgr is not None:
        svc.ssh_mgr = ssh_mgr
        svc.deploy.ssh_mgr = ssh_mgr
    app.state._r2s2r_platform_registered = True
    app.state.platform_services = svc
    app.include_router(_build_router(svc))
    return None


def get_platform_services(runtime_dir: str | Path) -> PlatformServices | None:
    try:
        key = str(Path(runtime_dir).expanduser().resolve())
    except Exception:
        key = str(runtime_dir)
    return _SERVICES.get(key)
