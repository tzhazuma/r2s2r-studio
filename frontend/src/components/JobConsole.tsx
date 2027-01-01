import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost, fmtTime, statusLabel, wsUrl } from '../api';
import type { JobItem } from '../types';

export function StatusBadge({ status }: { status: string }) {
  const cls = status === 'success' ? 'badge-ok' : status === 'failed' || status === 'timeout' ? 'badge-err'
    : status === 'running' ? 'badge-run' : status === 'cancelled' ? 'badge-warn' : '';
  return <span className={`badge ${cls}`}>{statusLabel(status)}</span>;
}

export default function JobConsole({ jobId, onClose }: { jobId: string; onClose?: () => void }) {
  const [job, setJob] = useState<JobItem | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [autoScroll, setAutoScroll] = useState(true);
  const [wsState, setWsState] = useState('连接中');
  const logRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let closed = false;
    let ws: WebSocket | null = null;
    let pollTimer: any = null;

    apiGet<JobItem>(`/api/jobs/${jobId}`).then((j) => {
      if (closed) return;
      setJob(j);
      setLogs(j.logs || []);
    }).catch(() => {});

    const startPoll = () => {
      if (pollTimer) return;
      pollTimer = setInterval(async () => {
        try {
          const j = await apiGet<JobItem>(`/api/jobs/${jobId}`);
          setJob(j);
          setLogs(j.logs || []);
          if (['success', 'failed', 'cancelled', 'timeout'].includes(j.status)) clearInterval(pollTimer);
        } catch {}
      }, 2000);
    };

    try {
      ws = new WebSocket(wsUrl(`/api/jobs/${jobId}/ws`));
      ws.onopen = () => setWsState('WebSocket 实时流');
      ws.onmessage = (ev) => {
        try {
          const m = JSON.parse(ev.data);
          if (m.type === 'snapshot') {
            setJob(m.job); setLogs(m.logs || []);
          } else if (m.type === 'log') {
            setLogs((prev) => [...prev.slice(-3500), m.line]);
          } else if (m.type === 'status') {
            setJob(m.job);
          }
        } catch {}
      };
      ws.onerror = () => { setWsState('轮询模式'); };
      ws.onclose = () => {
        setWsState((prev) => (prev === '已断开' ? prev : '轮询模式'));
        if (!closed) startPoll();
      };
    } catch {
      setWsState('轮询模式');
      startPoll();
    }

    const t = setTimeout(() => {
      if (!closed) apiGet<JobItem>(`/api/jobs/${jobId}`).then((j) => {
        if (['success', 'failed', 'cancelled', 'timeout'].includes(j.status) && !job) setJob(j);
      }).catch(() => {});
    }, 1500);

    return () => {
      closed = true;
      clearTimeout(t);
      if (pollTimer) clearInterval(pollTimer);
      if (ws) ws.close();
    };
  }, [jobId]);

  useEffect(() => {
    if (autoScroll && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [logs, autoScroll]);

  const cancel = async () => {
    const j = await apiPost<JobItem>(`/api/jobs/${jobId}/cancel`, {});
    setJob(j);
  };

  const r = job?.result as Record<string, any> | null | undefined;
  return (
    <div className="card mt-16">
      <div className="card-title">
        <span>实时任务控制台 · <span className="mono">{jobId}</span></span>
        <div className="row">
          {job && <StatusBadge status={job.status} />}
          <span className="badge badge-info">{wsState}</span>
          {job?.fallback_used && <span className="badge badge-warn">已自动回退到 {job.used_host_id}</span>}
        </div>
      </div>
      {job && (
        <div className="small muted mb-12">
          预设 <b>{job.preset}</b> · 目标主机 <b>{job.host_id}</b> · 实际执行 <b>{job.used_host_id || '调度中'}</b> · 创建 {fmtTime(job.created_at)}
          {job.error && <div className="text-err mt-12">错误：{job.error}</div>}
        </div>
      )}
      <div ref={logRef} className="log-console">{logs.length ? logs.join('\n') : '等待日志输出...'}</div>
      {r && (
        <details className="mt-12">
          <summary className="muted small">结构化返回结果（JSON）</summary>
          <pre className="pre-code mt-12">{JSON.stringify(r, null, 2)}</pre>
        </details>
      )}
      <div className="row mt-12 space-between">
        <label className="check-row" style={{ margin: 0 }}>
          <input type="checkbox" checked={autoScroll} onChange={(e) => setAutoScroll(e.target.checked)} /> 自动滚动到底部
        </label>
        <div className="row">
          {job && ['running', 'queued'].includes(job.status) && (
            <button className="btn btn-danger btn-sm" onClick={cancel}>取消任务</button>
          )}
          <a className="btn btn-sm" href={`/api/jobs/${jobId}/logs.txt`} download>下载日志</a>
          {onClose && <button className="btn btn-ghost btn-sm" onClick={onClose}>收起</button>}
        </div>
      </div>
    </div>
  );
}
