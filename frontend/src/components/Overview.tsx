import React, { useEffect, useState } from 'react';
import { apiGet, apiPost } from '../api';
import type { HostItem, JobItem, ProbeResult } from '../types';
import JobConsole, { StatusBadge } from './JobConsole';

export default function Overview({ onNavigate }: { onNavigate: (tab: string) => void }) {
  const [hosts, setHosts] = useState<HostItem[]>([]);
  const [probes, setProbes] = useState<Record<string, ProbeResult>>({});
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [activeJob, setActiveJob] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');

  useEffect(() => {
    apiGet<HostItem[]>('/api/hosts').then(setHosts).catch(() => {});
    loadJobs();
  }, []);

  const loadJobs = () => apiGet<{ jobs: JobItem[] }>('/api/jobs?limit=8').then((r) => setJobs(r.jobs)).catch(() => {});

  const runSurvey = async () => {
    setBusy(true); setMsg('正在并行探测所有主机...');
    try {
      const r = await apiPost<{ results: ProbeResult[] }>('/api/hosts/test-all', {});
      const m: Record<string, ProbeResult> = {};
      r.results.forEach((p) => { m[p.host_id] = p; });
      setProbes(m);
      const okN = r.results.filter((x) => x.ok).length;
      setMsg(`巡检完成：${okN}/${r.results.length} 台主机可达`);
      loadJobs();
    } catch (e: any) {
      setMsg('巡检失败：' + e.message);
    } finally { setBusy(false); }
  };

  const launchSurveyJob = async (hostId: string) => {
    try {
      const j = await apiPost<JobItem>('/api/jobs', {
        preset: 'gpu_survey', host_id: hostId, allow_failover: true,
        params: {},
      });
      setActiveJob(j.id);
    } catch (e: any) { setMsg('启动失败：' + e.message); }
  };

  const okHosts = Object.values(probes).filter((p) => p.ok);
  const freeGpus = okHosts.reduce((a, p) => a + (p.gpus || []).filter((g) => g.free_mib >= 10000).length, 0);
  const runningJobs = jobs.filter((j) => j.status === 'running' || j.status === 'queued').length;

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">Real2Sim2Real 远程实验总览</h2>
          <p className="page-desc">统一管理多机 SSH 连接、GPU 资源巡检、149→148 自动故障回退、大模型推理加速参数下发与原子规划契约验证。</p>
        </div>
        <button className="btn btn-primary" onClick={runSurvey} disabled={busy}>{busy ? '巡检中...' : '一键巡检全部主机'}</button>
      </div>

      {msg && <div className="notice">{msg}</div>}

      <div className="grid-4 mb-16">
        <div className="card"><div className="kpi-label">配置的主机节点</div><div className="kpi-value">{hosts.length}</div><div className="kpi-sub">支持私钥 / 密码会话 / Agent</div></div>
        <div className="card"><div className="kpi-label">当前可达主机</div><div className="kpi-value text-ok">{okHosts.length}</div><div className="kpi-sub">点击巡检实时探测</div></div>
        <div className="card"><div className="kpi-label">空闲显存 ≥10GB 的 GPU</div><div className="kpi-value text-accent">{freeGpus}</div><div className="kpi-sub">仅统计已探测可达主机</div></div>
        <div className="card"><div className="kpi-label">队列中 / 运行中任务</div><div className="kpi-value">{runningJobs}</div><div className="kpi-sub"><button className="btn btn-ghost btn-sm" onClick={() => onNavigate('jobs')}>查看任务中心 →</button></div></div>
      </div>

      <div className="grid-3 mb-16">
        {hosts.map((h) => {
          const p = probes[h.id];
          return (
            <div className="card" key={h.id}>
              <div className="card-title">
                <span>{h.name}</span>
                {p ? (p.ok ? <span className="badge badge-ok">在线 {p.latency_ms}ms</span> : <span className="badge badge-err">不可达</span>) : <span className="badge">未探测</span>}
              </div>
              <div className="small muted mono mb-12">{h.username}@{h.host}:{h.port}</div>
              {h.fallback_ids.length > 0 && <div className="small mb-12"><span className="badge badge-warn">故障回退 → {h.fallback_ids.join(', ')}</span></div>}
              {p && !p.ok && <div className="text-err small mb-12">{p.error}</div>}
              {p?.ok && (
                <div>
                  {(p.gpus || []).map((g) => (
                    <div key={g.index} className="mb-12">
                      <div className="row space-between small">
                        <span>GPU{g.index} · {g.name}</span>
                        <span className="mono">余 {(g.free_mib / 1024).toFixed(1)} / {(g.total_mib / 1024).toFixed(1)} GB</span>
                      </div>
                      <div className="gpu-meter"><div style={{ width: `${(g.used_mib / Math.max(1, g.total_mib)) * 100}%` }} /></div>
                    </div>
                  ))}
                  <div className="small muted">内存可用 {((p.mem_avail_mb || 0) / 1024).toFixed(0)} GB · 工作盘剩余 {((p.disk_free_mb || 0) / 1024).toFixed(1)} GB</div>
                </div>
              )}
              <div className="row mt-12">
                <button className="btn btn-sm" onClick={() => launchSurveyJob(h.id)}>下发远程 GPU 巡检（含回退）</button>
              </div>
            </div>
          );
        })}
      </div>

      <div className="grid-3 mb-16">
        <div className="card">
          <h3 className="card-title">多引擎大模型推理优化</h3>
          <p className="muted small">对比 llama.cpp、vLLM、Basalt 在不同 GPU/CPU 权重与 KV 放置下的解码吞吐、首 token 延迟与显存增量，可视化下发到 148 / desktop 远程执行。</p>
          <button className="btn btn-sm mt-12" onClick={() => onNavigate('bench')}>进入推理基准 →</button>
        </div>
        <div className="card">
          <h3 className="card-title">原子 DSL 与物理规则契约</h3>
          <p className="muted small">内置最小对比与交接场景，一键测试规则契约修复效果；也可直接调用远程 OpenAI 兼容端点生成计划并对比契约前后差异。</p>
          <button className="btn btn-sm mt-12" onClick={() => onNavigate('planner')}>打开规划器工作台 →</button>
        </div>
        <div className="card">
          <h3 className="card-title">RSI 自进化与因果敏感度</h3>
          <p className="muted small">查看多基座 R1 对比、跨家族规则契约迁移、反事实因果敏感度分析，并基于实测曲线交互预览延迟/摩擦变化影响。</p>
          <button className="btn btn-sm mt-12" onClick={() => onNavigate('evolution')}>查看进化看板 →</button>
        </div>
      </div>

      <div className="card">
        <div className="card-title"><span>最近任务</span><button className="btn btn-sm" onClick={loadJobs}>刷新</button></div>
        <div className="table-wrap">
          <table className="tbl">
            <thead><tr><th>ID</th><th>预设</th><th>目标</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead>
            <tbody>
              {jobs.length === 0 && <tr><td colSpan={6} className="muted">暂无任务记录</td></tr>}
              {jobs.map((j) => (
                <tr key={j.id}>
                  <td className="mono">{j.id}</td>
                  <td>{j.preset}</td>
                  <td>{j.host_id} → {j.used_host_id || '—'}</td>
                  <td><StatusBadge status={j.status} /></td>
                  <td>{j.created_at ? new Date(j.created_at * 1000).toLocaleString('zh-CN', { hour12: false }) : '—'}</td>
                  <td><button className="btn btn-sm" onClick={() => setActiveJob(j.id)}>查看日志</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {activeJob && <JobConsole jobId={activeJob} onClose={() => setActiveJob(null)} />}
    </div>
  );
}
