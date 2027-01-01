from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

import paramiko

from .models import HostConfig, HostPublic, HostUpsert

DEFAULT_HOSTS = [
    dict(id="srv148", name="5090-148（四卡 5090 主计算节点）", host="10.19.138.148", port=22, username="tangzh",
         auth_type="key", key_path="~/.ssh/id_ed25519", fallback_ids=[], note="149 不可达时的大模型/训练替代节点"),
    dict(id="srv149", name="5090-149（四卡 5090 备用节点）", host="10.19.138.149", port=22, username="tangzh",
         auth_type="key", key_path="~/.ssh/id_ed25519", fallback_ids=["srv148"], note="sshd 若不可达自动回退到 148"),
    dict(id="desk5090", name="5090desktop（32GB 桌面工作站）", host="10.19.127.168", port=22, username="fourdvlab",
         auth_type="key", key_path="~/.ssh/id_ed25519", fallback_ids=[], note="单卡 32GB 本地节点，适合 Basalt 卸载推理"),
]


class SSHManager:
    def __init__(self, config_dir: Path, hosts_file: Path | None = None):
        self.config_dir = config_dir
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.hosts_file = hosts_file or (self.config_dir / "hosts.json")
        self._lock = threading.RLock()
        self._passwords: dict[str, str] = {}
        self._hosts: dict[str, HostConfig] = {}
        self._load()

    def _load(self):
        if self.hosts_file.exists():
            data = []
            import json
            data = json.loads(self.hosts_file.read_text(encoding="utf-8"))
            for d in data:
                h = HostConfig.model_validate(d)
                self._hosts[h.id] = h
        else:
            for d in DEFAULT_HOSTS:
                h = HostConfig.model_validate(d)
                self._hosts[h.id] = h
            self._save()

    def _save(self):
        import json
        items = [h.model_dump() for h in self._hosts.values()]
        tmp = self.hosts_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.hosts_file)

    def list_public(self) -> list[HostPublic]:
        with self._lock:
            return [self._to_public(h) for h in self._hosts.values()]

    def get(self, host_id: str) -> HostConfig:
        with self._lock:
            if host_id not in self._hosts:
                raise KeyError(f"主机不存在: {host_id}")
            return self._hosts[host_id]

    def _to_public(self, h: HostConfig) -> HostPublic:
        return HostPublic(**h.model_dump(), has_session_password=(h.id in self._passwords))

    def upsert(self, host_id: str | None, body: HostUpsert) -> HostPublic:
        import re
        if host_id is None:
            base = re.sub(r"[^a-zA-Z0-9_-]", "_", body.name)[:30] or "host"
            import uuid
            host_id = f"{base}_{uuid.uuid4().hex[:5]}"
        with self._lock:
            h = HostConfig(id=host_id, name=body.name, host=body.host, port=body.port, username=body.username,
                           auth_type=body.auth_type, key_path=body.key_path, fallback_ids=body.fallback_ids,
                           note=body.note, connect_timeout_s=body.connect_timeout_s)
            self._hosts[host_id] = h
            if body.password:
                self._passwords[host_id] = body.password
            elif body.auth_type != "password":
                self._passwords.pop(host_id, None)
            self._save()
            return self._to_public(h)

    def delete(self, host_id: str):
        with self._lock:
            self._hosts.pop(host_id, None)
            self._passwords.pop(host_id, None)
            self._save()

    def clear_password(self, host_id: str):
        with self._lock:
            self._passwords.pop(host_id, None)

    def connect(self, host_id: str, timeout_s: int | None = None) -> paramiko.SSHClient:
        with self._lock:
            h = self.get(host_id)
            pw = self._passwords.get(host_id)
        cli = paramiko.SSHClient()
        cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kwargs: dict[str, Any] = dict(
            hostname=h.host, port=h.port, username=h.username,
            timeout=timeout_s or h.connect_timeout_s, banner_timeout=max(12, h.connect_timeout_s),
            auth_timeout=max(10, h.connect_timeout_s), look_for_keys=False, allow_agent=False,
        )
        if h.auth_type == "password" or (h.auth_type == "agent" and pw):
            if not pw:
                raise ValueError(f"主机 {h.name} 使用密码认证，但会话内未保存密码（请在主机管理中输入）")
            kwargs["password"] = pw
        elif h.auth_type == "key":
            kp = os.path.expanduser(h.key_path) if h.key_path else ""
            if not kp or not os.path.exists(kp):
                raise FileNotFoundError(f"SSH 私钥文件不存在: {kp or '(未设置)'}")
            kwargs["key_filename"] = kp
            if pw:
                kwargs["passphrase"] = pw
        else:
            kwargs["look_for_keys"] = True
            kwargs["allow_agent"] = True
        cli.connect(**kwargs)
        return cli

    def test_connection(self, host_id: str) -> dict[str, Any]:
        info = self._test_once(host_id)
        if not info["ok"] and self.get(host_id).fallback_ids is not None:
            time.sleep(0.8)
            info2 = self._test_once(host_id)
            if info2["ok"]:
                info2["retried"] = True
                return info2
        return info

    def _test_once(self, host_id: str) -> dict[str, Any]:
        t0 = time.time()
        cli = None
        try:
            cli = self.connect(host_id)
            probe = (
                "echo __HOST__$(hostname); uname -sr; "
                "nvidia-smi --query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu --format=csv,noheader,nounits 2>/dev/null || echo __NOGPU__; "
                "free -m | awk '/Mem:/{print \"__MEM__\"$2\" \"$7}'; "
                "df -Pm . 2>/dev/null | awk 'NR==2{print \"__DISK__\"$4}'"
            )
            _, so, se = cli.exec_command(probe, timeout=25)
            out = so.read().decode("utf-8", "ignore")
            err = se.read().decode("utf-8", "ignore")
            gpus = []
            hostname = huname = ""
            mem_total = mem_avail = disk_free_mb = None
            for ln in out.splitlines():
                ln = ln.strip()
                if ln.startswith("__HOST__"):
                    hostname = ln[8:]
                elif ln.startswith("__MEM__"):
                    parts = ln[7:].split()
                    mem_total, mem_avail = int(parts[0]), int(parts[1])
                elif ln.startswith("__DISK__"):
                    disk_free_mb = int(ln[8:])
                elif "," in ln and ln.split(",")[0].strip().isdigit():
                    p = [x.strip() for x in ln.split(",")]
                    gpus.append(dict(index=int(p[0]), name=p[1], total_mib=int(p[2]), used_mib=int(p[3]),
                                     free_mib=int(p[4]), util_pct=int(p[5])))
                elif ln and not ln.startswith("Linux"):
                    pass
            for ln in out.splitlines():
                if ln.startswith("Linux"):
                    huname = ln
            lat_ms = round((time.time() - t0) * 1000, 1)
            return dict(ok=True, host_id=host_id, latency_ms=lat_ms, hostname=hostname, uname=huname,
                        gpus=gpus, mem_total_mb=mem_total, mem_avail_mb=mem_avail, disk_free_mb=disk_free_mb,
                        error=None)
        except Exception as e:
            return dict(ok=False, host_id=host_id, latency_ms=round((time.time() - t0) * 1000, 1), error=str(e)[:400])
        finally:
            if cli is not None:
                try:
                    cli.close()
                except Exception:
                    pass

    def resolve_target(self, host_id: str, allow_failover: bool = True, on_event: Callable[[str], None] | None = None) -> tuple[str, bool, list[dict[str, Any]]]:
        tried = []
        h = self.get(host_id)
        candidates = [(host_id, False)] + ([(fid, True) for fid in h.fallback_ids] if allow_failover else [])
        for cid, is_fb in candidates:
            if on_event:
                on_event(f"尝试连接目标 {cid} ...")
            info = self.test_connection(cid)
            tried.append(dict(host_id=cid, ok=info["ok"], error=info.get("error"), latency_ms=info.get("latency_ms")))
            if info["ok"]:
                if on_event and is_fb:
                    on_event(f"主目标 {host_id} 不可达，已自动切换（故障回退）到 {cid}")
                return cid, is_fb, tried
            if on_event:
                on_event(f"目标 {cid} 连接失败：{info.get('error')}")
        raise ConnectionError(f"所有候选主机均连接失败: {tried}")

    def run_remote_sftp_put(self, cli: paramiko.SSHClient, content: str, remote_path: str):
        sftp = cli.open_sftp()
        try:
            with sftp.file(remote_path, "w") as f:
                f.write(content)
        finally:
            sftp.close()
