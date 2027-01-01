import React, { useEffect, useState } from 'react';
import { apiGet, apiPost } from '../api';
import type { JobItem } from '../types';
import JobConsole, { StatusBadge } from './JobConsole';

export default function Jobs() {
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [filter, setFilter] = useState('all');
  const [active, setActive] = useState<string | null>(null);
  const [customHost, setCustomHost] = useState('srv148');
  const [customCmd, setCustomCmd] = useState('nvidia-smi --query-gpu=index,memory.free,utilization.gpu --format=csv');
  const [confirmRun, setConfirmRun] = useState(false);
  const [msg, setMsg] = useState('');

  const load = () => apiGet<{ jobs: JobItem[] }>('/api/jobs?limit=100').then((r) => setJobs(r.jobs)).catch(() => {});
  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, []);

  const runCustom = async () => {
    setMsg('');
    try {
      const j = await apiPost<JobItem>('/api/jobs', {
        preset: 'remote_command', host_id: customHost, allow_failover: true,
        params: { command: customCmd, confirm: confirmRun, timeout_s: 120 },
      });
      setActive(j.id);
    } catch (e: any) { setMsg(e.message); }
  };

  const shown = filter === 'all' ? jobs : jobs.filter((j) => j.status === filter);

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">远程任务中心与自定义命令</h2>
          <p className="page-desc">查看所有远程任务的实时日志、取消运行、下载记录，或直接下发受控自定义命令。任务使用独立连接与进程管理，不干扰共享服务器其他用户进程。</p>
        </div>
      </div>

      <div className="card mb-16">
        <div className="card-title">快速下发自定义远程命令</div>
        <div className="form-grid">
          <label className="field"><span className="field-label">目标主机（失败时按备用列表自动回退）</span>
            <select value={customHost} onChange={(e) => setCustomHost(e.target.value)}>
              <option value="srv149">srv149（149，自动回退 148）</option>
              <option value="srv148">srv148（148）</option>
              <option value="desk5090">desk5090（桌面）</option>
            </select></label>
          <label className="field"><span className="field-label">远程命令</span>
            <input value={customCmd} onChange={(e) => setCustomCmd(e.target.value)} className="mono" /></label>
        </div>
        <label className="check-row"><input type="checkbox" checked={confirmRun} onChange={(e) => setConfirmRun(e.target.checked)} /> 确认在远程服务器执行该命令</label>
        <div className="row">
          <button className="btn btn-primary btn-sm" disabled={!confirmRun} onClick={runCustom}>执行远程命令</button>
          {msg && <span className="text-err small">{msg}</span>}
        </div>
      </div>

      <div className="tabs">
        {['all', 'running', 'success', 'failed', 'cancelled'].map((f) => (
          <button key={f} className={`tab ${filter === f ? 'active' : ''}`} onClick={() => setFilter(f)}>{({ all: '全部', running: '运行中', success: '成功', failed: '失败', cancelled: '已取消' } as Record<string, string>)[f]}</button>
        ))}
      </div>

      <div className="table-wrap">
        <table className="tbl">
          <thead><tr><th>ID</th><th>类型</th><th>目标 → 实际</th><th>状态</th><th>耗时</th><th>操作</th></tr></thead>
          <tbody>
            {shown.map((j) => (
              <tr key={j.id}>
                <td className="mono">{j.id}</td>
                <td>{j.preset}{j.fallback_used && <div className="badge badge-warn mt-12">已回退</div>}</td>
                <td>{j.host_id} → {j.used_host_id || '—'}</td>
                <td><StatusBadge status={j.status} /></td>
                <td>{j.started_at && j.ended_at ? `${(j.ended_at - j.started_at).toFixed(1)}s` : '—'}</td>
                <td><div className="row">
                  <button className="btn btn-sm" onClick={() => setActive(j.id)}>日志</button>
                  {['running', 'queued'].includes(j.status) && <button className="btn btn-sm btn-danger" onClick={() => apiPost(`/api/jobs/${j.id}/cancel`, {}).then(load)}>取消</button>}
                </div></td>
              </tr>
            ))}
            {shown.length === 0 && <tr><td colSpan={6} className="muted">暂无匹配任务</td></tr>}
          </tbody>
        </table>
      </div>

      {active && <JobConsole jobId={active} onClose={() => setActive(null)} />}
    </div>
  );
}
