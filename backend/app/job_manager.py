from __future__ import annotations

import asyncio
import collections
import json
import os
import re
import shlex
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .models import JobCreate
from .presets import build_job_plan
from .ssh_manager import SSHManager
from .store import Store


class JobManager:
    def __init__(self, ssh: SSHManager, store: Store, default_cases: list[dict]):
        self.ssh = ssh
        self.store = store
        self.default_cases = default_cases
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def list_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            mem = sorted(self._jobs.values(), key=lambda j: j["created_at"], reverse=True)[:limit]
            seen = {j["id"] for j in mem}
            out = [self._public(j) for j in mem]
            for j in self.store.list_jobs(limit):
                if j["id"] not in seen:
                    out.append(j)
            return out[:limit]

    def get_job(self, job_id: str, with_logs: bool = True) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            if j is not None:
                d = self._public(j)
                if with_logs:
                    d["logs"] = list(j["logs"])
                return d
        for j in self.store.list_jobs(300):
            if j["id"] == job_id:
                if with_logs:
                    j["logs"] = []
                return j
        return None

    def get_logs(self, job_id: str) -> list[str]:
        with self._lock:
            j = self._jobs.get(job_id)
            return list(j["logs"]) if j else []

    def _public(self, j: dict[str, Any]) -> dict[str, Any]:
        return {k: j.get(k) for k in ("id", "preset", "summary", "host_id", "used_host_id", "fallback_used",
                                      "status", "params", "created_at", "started_at", "ended_at",
                                      "exit_code", "result", "error")}

    def _emit(self, j: dict[str, Any], line: str | None = None):
        if line is not None:
            j["logs"].append(line)
            payload = {"type": "log", "line": line}
        else:
            payload = {"type": "status", "job": self._public(j)}
        with self._lock:
            subs = list(j.get("subs", []))
        if self._loop and self._loop.is_running():
            for q in subs:
                try:
                    self._loop.call_soon_threadsafe(q.put_nowait, payload)
                except Exception:
                    pass

    def create_job(self, body: JobCreate) -> dict[str, Any]:
        self.ssh.get(body.host_id)
        plan = build_job_plan(body.preset, body.params, self.default_cases)
        jid = uuid.uuid4().hex[:12]
        params_clean = {k: v for k, v in body.params.items() if "password" not in k.lower() and "token" not in k.lower() and "key" not in k.lower()}
        j = dict(
            id=jid, preset=body.preset, summary=plan["summary"], host_id=body.host_id,
            allow_failover=body.allow_failover, used_host_id=None, fallback_used=False,
            status="queued", params=params_clean, created_at=time.time(), started_at=None, ended_at=None,
            exit_code=None, result=None, error=None, logs=collections.deque(maxlen=4000),
            subs=set(), cancel_requested=False, cli=None, remote_pid=None, plan=plan,
        )
        with self._lock:
            self._jobs[jid] = j
        self.store.save_job(self._public(j))
        self._pool.submit(self._run_safe, jid)
        return self.get_job(jid)

    def subscribe(self, job_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        with self._lock:
            j = self._jobs.get(job_id)
            if j is not None:
                j["subs"].add(q)
        return q

    def unsubscribe(self, job_id: str, q: asyncio.Queue):
        with self._lock:
            j = self._jobs.get(job_id)
            if j is not None:
                j["subs"].discard(q)

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return self.get_job(job_id) or {}
            j["cancel_requested"] = True
            cli = j.get("cli")
            rpid = j.get("remote_pid")
        if j["status"] == "queued":
            j["status"] = "cancelled"; j["ended_at"] = time.time()
            self.store.save_job(self._public(j))
        self._emit(j)
        if cli is not None:
            try:
                cli.close()
            except Exception:
                pass
        if rpid:
            try:
                c2 = self.ssh.connect(j["used_host_id"] or j["host_id"], timeout_s=8)
                _, so, _ = c2.exec_command(f"pkill -TERM -P {int(rpid)} 2>/dev/null; kill -TERM {int(rpid)} 2>/dev/null; true", timeout=10)
                so.read()
                c2.close()
            except Exception:
                pass
        return self.get_job(job_id)

    def _run_safe(self, jid: str):
        try:
            self._run(jid)
        except Exception as e:
            with self._lock:
                j = self._jobs.get(jid)
            if j:
                j["status"] = "cancelled" if j["cancel_requested"] else "failed"
                j["error"] = str(e)[:800]
                j["ended_at"] = time.time()
                self.store.save_job(self._public(j))
                self._emit(j, f"[系统] 任务异常结束: {e}")
                self._emit(j)

    def _run(self, jid: str):
        with self._lock:
            j = self._jobs[jid]
        if j["cancel_requested"]:
            j["status"] = "cancelled"; j["ended_at"] = time.time(); self.store.save_job(self._public(j)); self._emit(j)
            return
        j["status"] = "running"; j["started_at"] = time.time()
        self.store.save_job(self._public(j)); self._emit(j)
        cli = None
        try:
            eff_host, fb, tried = self.ssh.resolve_target(j["host_id"], j["allow_failover"], lambda m: self._emit(j, f"[调度] {m}"))
            j["used_host_id"] = eff_host; j["fallback_used"] = fb
            self.store.save_job(self._public(j)); self._emit(j)
            cli = self.ssh.connect(eff_host)
            j["cli"] = cli

            plan = j["plan"]
            if plan["kind"] == "python_script":
                remote_path = f"/tmp/r2s2r_job_{jid}.py"
                self._emit(j, f"[SFTP] 上传任务脚本到 {eff_host}:{remote_path} ({len(plan['script'])} 字节)")
                self.ssh.run_remote_sftp_put(cli, plan["script"], remote_path)
                cmd_str = f"{shlex.quote(plan['python_bin'])} -u {shlex.quote(remote_path)}"
                timeout_s = plan.get("timeout_s", 1800)
            else:
                cmd_str = plan["command"]
                timeout_s = plan.get("timeout_s", 120)

            wrapped = f"echo __R2S2R_PID__$BASHPID; {{ {cmd_str}; }}"
            full_sh = "bash -lc " + shlex.quote(wrapped)
            chan = cli.get_transport().open_session()
            chan.exec_command(full_sh)

            stdout_tail = []
            out_bytes = 0
            t0 = time.time()
            buf_out = b""; buf_err = b""
            exit_code = None

            def handle_lines(raw_buf: bytes, is_err: bool) -> tuple[bytes, bool]:
                nonlocal out_bytes
                while b"\n" in raw_buf:
                    ln, raw_buf = raw_buf.split(b"\n", 1)
                    text = ln.decode("utf-8", "ignore").rstrip("\r")
                    if text.startswith("__R2S2R_PID__"):
                        try:
                            j["remote_pid"] = int(text.split("__R2S2R_PID__")[1].strip())
                            self._emit(j, f"[远程] 任务 PID={j['remote_pid']} 已在主机启动")
                        except Exception:
                            pass
                        continue
                    if not is_err:
                        out_bytes += len(text.encode("utf-8")) + 1
                        if out_bytes < 4 * 1024 * 1024:
                            stdout_tail.append(text)
                    self._emit(j, text)
                return raw_buf, False

            while True:
                if j["cancel_requested"]:
                    raise InterruptedError("任务被用户取消")
                if time.time() - t0 > timeout_s:
                    raise TimeoutError(f"超过任务超时上限 {timeout_s}s")
                got = False
                while chan.recv_ready():
                    buf_out += chan.recv(65536)
                    buf_out, _ = handle_lines(buf_out, False)
                    got = True
                while chan.recv_stderr_ready():
                    buf_err += chan.recv_stderr(65536)
                    buf_err, _ = handle_lines(buf_err, True)
                    got = True
                if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                    if buf_out:
                        tail_txt = buf_out.decode("utf-8", "ignore")
                        stdout_tail.append(tail_txt)
                        self._emit(j, tail_txt); buf_out = b""
                    if buf_err:
                        self._emit(j, buf_err.decode("utf-8", "ignore")); buf_err = b""
                    exit_code = chan.recv_exit_status()
                    break
                if not got:
                    time.sleep(0.05)
            chan.close()
            j["exit_code"] = exit_code

            full_out = "\n".join(stdout_tail)
            m = re.search(r"__R2S2R_JSON_BEGIN__\s*(\{.*?\})\s*__R2S2R_JSON_END__", full_out, re.S)
            if m:
                try:
                    j["result"] = json.loads(m.group(1))
                except Exception as e:
                    j["error"] = f"JSON 结果解析失败: {e}"
            elif plan["kind"] == "python_script":
                j["result"] = {"raw_stdout_tail": full_out[-4000:]}
            else:
                j["result"] = {"stdout_tail": full_out[-8000:]}

            j["status"] = "success" if exit_code == 0 else ("failed" if exit_code is not None else "cancelled")
            if j["cancel_requested"]:
                j["status"] = "cancelled"
            if j["result"] and isinstance(j["result"], dict) and j["result"].get("ready") and j["result"].get("single"):
                self._auto_record_benchmark(j)
        except InterruptedError as e:
            j["status"] = "cancelled"; j["error"] = str(e)
        except TimeoutError as e:
            j["status"] = "timeout"; j["error"] = str(e)
        except Exception as e:
            j["status"] = "cancelled" if j["cancel_requested"] else "failed"
            j["error"] = str(e)[:600]
        finally:
            j["ended_at"] = time.time()
            self.store.save_job(self._public(j))
            self._emit(j, f"[完成] 状态 = {j['status']}，exit_code = {j['exit_code']}，耗时 {j['ended_at'] - (j['started_at'] or j['ended_at']):.1f}s")
            self._emit(j)
            if cli is not None:
                try:
                    cli.close()
                except Exception:
                    pass

    def _auto_record_benchmark(self, j: dict[str, Any]):
        r = j["result"]
        conc = r.get("concurrency", {})
        s1 = r.get("single", {})
        rep = r.get("repair", {})
        rec = dict(
            engine=r.get("engine"), model=r.get("model"), host_label=j.get("used_host_id") or j["host_id"],
            config_label=j["params"].get("label") or ", ".join(r.get("flags", [])[:8])[:80],
            decode_tok_s=s1.get("decode_tok_s"), ttft_s=s1.get("ttft_s"),
            vram_gb=r.get("vram_delta_gb"),
            repair_sem_acc=rep.get("norm_sem_rate", rep.get("norm_exact_rate")) if not rep.get("skipped") else None,
            params=dict(conc_agg_tok_s=conc.get("agg_tok_s"), startup_s=r.get("startup_s"), flags=r.get("flags"), json_rate=rep.get("json_valid_rate")),
            source=f"job:{j['id']}",
        )
        self.store.add_benchmarks([rec], source=rec["source"])
        self._emit(j, f"[入库] 基准结果已自动写入对比表：解码 {rec['decode_tok_s']} tok/s，TTFT {rec['ttft_s']}s")
