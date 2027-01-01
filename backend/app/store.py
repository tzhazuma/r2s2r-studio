from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init()

    def _init(self):
        with self._lock, self._conn:
            self._conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, preset TEXT, host_id TEXT, used_host_id TEXT, fallback_used INTEGER,
                status TEXT, params_json TEXT, created_at REAL, started_at REAL, ended_at REAL,
                exit_code INTEGER, result_json TEXT
            )""")
            self._conn.execute("""CREATE TABLE IF NOT EXISTS benchmarks (
                id INTEGER PRIMARY KEY AUTOINCREMENT, engine TEXT, model TEXT, host_label TEXT,
                config_label TEXT, params_json TEXT, decode_tok_s REAL, prefill_tok_s REAL,
                ttft_s REAL, vram_gb REAL, repair_sem_acc REAL, source TEXT, created_at REAL
            )""")
            self._conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")

    def kv_get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            r = self._conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
            return json.loads(r["v"]) if r else default

    def kv_set(self, key: str, value: Any):
        with self._lock, self._conn:
            self._conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)", (key, json.dumps(value, ensure_ascii=False)))

    def save_job(self, j: dict[str, Any]):
        with self._lock, self._conn:
            self._conn.execute("""INSERT OR REPLACE INTO jobs
                (id, preset, host_id, used_host_id, fallback_used, status, params_json, created_at, started_at, ended_at, exit_code, result_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (j["id"], j["preset"], j["host_id"], j.get("used_host_id"), int(j.get("fallback_used", False)),
                 j["status"], json.dumps(j.get("params", {}), ensure_ascii=False), j.get("created_at"),
                 j.get("started_at"), j.get("ended_at"), j.get("exit_code"),
                 json.dumps(j.get("result"), ensure_ascii=False) if j.get("result") is not None else None))

    def list_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["params"] = json.loads(d.pop("params_json") or "{}")
                d["result"] = json.loads(d["result_json"]) if d.get("result_json") else None
                d.pop("result_json", None)
                d["fallback_used"] = bool(d.get("fallback_used"))
                out.append(d)
            return out

    def add_benchmarks(self, records: list[dict[str, Any]], source: str = "manual") -> int:
        n = 0
        with self._lock, self._conn:
            for r in records:
                self._conn.execute("""INSERT INTO benchmarks
                    (engine, model, host_label, config_label, params_json, decode_tok_s, prefill_tok_s, ttft_s, vram_gb, repair_sem_acc, source, created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (r.get("engine", "unknown"), r.get("model", ""), r.get("host_label", ""),
                     r.get("config_label", ""), json.dumps(r.get("params", {}), ensure_ascii=False),
                     _f(r.get("decode_tok_s")), _f(r.get("prefill_tok_s")), _f(r.get("ttft_s")),
                     _f(r.get("vram_gb")), _f(r.get("repair_sem_acc")), r.get("source", source), time.time()))
                n += 1
        return n

    def list_benchmarks(self, limit: int = 300) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM benchmarks ORDER BY id ASC LIMIT ?", (limit,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["params"] = json.loads(d.pop("params_json") or "{}")
                out.append(d)
            return out

    def clear_benchmarks(self, source: str | None = None):
        with self._lock, self._conn:
            if source:
                self._conn.execute("DELETE FROM benchmarks WHERE source=?", (source,))
            else:
                self._conn.execute("DELETE FROM benchmarks")


def _f(v):
    try:
        return float(v) if v is not None else None
    except Exception:
        return None
