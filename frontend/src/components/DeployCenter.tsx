import React, { useCallback, useEffect, useState } from 'react';
import { apiGet } from '../api';
import type { HostItem } from '../types';
import {
  assetUrl, createDeployPackage, dispatchDeploy, fmtDateTime, listDeployFeedback,
  listDeployPackages, listEvolveJobs, postDeployFeedback, preflightDeploy,
  reoptimizeDeploy, stopDeploy,
} from '../platformApi';
import type {
  DeployFeedbackInput, DeployPackage, DispatchResult, EvolveJob, FeedbackItem,
  FeedbackSummary, PreflightResult, ReoptimizeResult,
} from '../platformApi';

const FAIL_REASONS: Array<{ value: string; label: string }> = [
  { value: 'grasp_fail', label: '抓取失败' },
  { value: 'drop_early', label: '搬运掉落' },
  { value: 'miss_basket', label: '未入篮' },
  { value: 'oob', label: '越界或碰撞' },
  { value: 'timeout', label: '超时' },
  { value: 'other', label: '其他' },
];
const failureLabel = (v?: string | null) => {
  if (!v) return '—';
  const hit = FAIL_REASONS.find((r) => r.value === v);
  return hit ? `${hit.label}（${v}）` : v;
};
const JOB_STATUS_TEXT: Record<string, string> = { running: '训练中', done: '已完成', stopped: '已停止', failed: '失败' };
const REPORT_LABELS: Record<string, string> = {
  hostname: '主机名',
  uname: '系统信息',
  os: '操作系统',
  user: '登录用户',
  python: 'Python 版本',
  python3: 'Python3 版本',
  pythons: 'Python 版本',
  serial_ports: '机械臂串口设备',
  ports: '机械臂串口设备',
  serial: '机械臂串口设备',
  disk_free: '磁盘剩余',
  disk: '磁盘剩余',
  disk_free_mb: '磁盘剩余（MB）',
  ok: '预检结果',
};
const num = (s: string, fb: number) => {
  const v = Number(s);
  return Number.isFinite(v) ? v : fb;
};
const pct = (v: any): string => {
  if (v === null || v === undefined || v === '') return '—';
  const n = Number(v);
  return Number.isFinite(n) ? `${(n * 100).toFixed(1)}%` : '—';
};
const fmtReportVal = (v: any): string => {
  if (v === null || v === undefined || v === '') return '—';
  if (typeof v === 'boolean') return v ? '是' : '否';
  if (typeof v === 'object') {
    try { return JSON.stringify(v); } catch { return String(v); }
  }
  return String(v);
};
const fmtTs = (v: any): string => {
  if (v === null || v === undefined || v === '') return '—';
  if (typeof v === 'number') return v > 1e12 ? new Date(v).toLocaleString('zh-CN', { hour12: false }) : fmtDateTime(v);
  return String(v);
};

export default function DeployCenter({ onNavigate }: { onNavigate?: (tab: string) => void }) {
  /* ---------- 第一栏：生成部署包 ---------- */
  const [jobs, setJobs] = useState<EvolveJob[]>([]);
  const [jobId, setJobId] = useState('');
  const [robotType, setRobotType] = useState('dual_piper');
  const [controlHz, setControlHz] = useState('20');
  const [forceLimit, setForceLimit] = useState('19.0');
  const [safetyHarness, setSafetyHarness] = useState(true);
  const [pkgs, setPkgs] = useState<DeployPackage[]>([]);
  const [creating, setCreating] = useState(false);
  const [packErr, setPackErr] = useState('');
  const [packMsg, setPackMsg] = useState('');
  const [pkgId, setPkgId] = useState('');

  /* ---------- 第二栏：预检与安全下发 ---------- */
  const [hosts, setHosts] = useState<HostItem[]>([]);
  const [hostId, setHostId] = useState('');
  const [preflighting, setPreflighting] = useState(false);
  const [preflightRes, setPreflightRes] = useState<PreflightResult | null>(null);
  const [opsErr, setOpsErr] = useState('');
  const [opsMsg, setOpsMsg] = useState('');
  const [confirm, setConfirm] = useState(false);
  const [dispatching, setDispatching] = useState(false);
  const [dispatchRes, setDispatchRes] = useState<DispatchResult | null>(null);
  const [stopping, setStopping] = useState(false);

  /* ---------- 第三栏：反馈回流与再进化 ---------- */
  const [fbItems, setFbItems] = useState<FeedbackItem[]>([]);
  const [fbSummary, setFbSummary] = useState<FeedbackSummary | null>(null);
  const [fbSuccess, setFbSuccess] = useState(true);
  const [fbReason, setFbReason] = useState('grasp_fail');
  const [fbNotes, setFbNotes] = useState('');
  const [fbSubmitting, setFbSubmitting] = useState(false);
  const [fbUploading, setFbUploading] = useState(false);
  const [fbErr, setFbErr] = useState('');
  const [fbMsg, setFbMsg] = useState('');
  const [reoptGens, setReoptGens] = useState('10');
  const [reoptPop, setReoptPop] = useState('12');
  const [reopting, setReopting] = useState(false);
  const [reoptRes, setReoptRes] = useState<ReoptimizeResult | null>(null);

  const loadPkgs = useCallback(async (selectId?: string) => {
    try {
      const r = await listDeployPackages();
      const items = r.items || [];
      setPkgs(items);
      setPkgId((prev) => {
        if (selectId) return selectId;
        if (prev && items.some((p) => p.id === prev)) return prev;
        return items[0] ? items[0].id : '';
      });
      return items;
    } catch {
      return [] as DeployPackage[];
    }
  }, []);

  const loadFeedback = useCallback(async () => {
    try {
      const r = await listDeployFeedback();
      setFbItems(r.items || []);
      if (r.summary) setFbSummary(r.summary);
    } catch {
      /* 静默忽略，后续手动刷新可重试 */
    }
  }, []);

  useEffect(() => {
    listEvolveJobs().then((r) => {
      const items = r.items || [];
      const sorted = [...items.filter((j) => j.status === 'done'), ...items.filter((j) => j.status !== 'done')];
      setJobs(sorted);
      setJobId((prev) => {
        if (prev) return prev;
        const done = sorted.find((j) => j.status === 'done');
        return done ? done.id : '';
      });
    }).catch(() => {});
    apiGet<HostItem[]>('/api/hosts').then((hs) => {
      const arr = Array.isArray(hs) ? hs : [];
      setHosts(arr);
      setHostId((prev) => prev || (arr[0] ? arr[0].id : ''));
    }).catch((e: any) => setOpsErr('加载 SSH 主机失败：' + (e?.message || String(e))));
    loadPkgs();
    loadFeedback();
  }, [loadPkgs, loadFeedback]);

  const createPackage = async () => {
    setCreating(true); setPackErr(''); setPackMsg('');
    try {
      const body: any = {
        robot_type: robotType,
        control_hz: num(controlHz, 20),
        force_limit_n: num(forceLimit, 19.0),
        safety_harness: safetyHarness,
      };
      if (jobId) body.job_id = jobId;
      const r = await createDeployPackage(body);
      const pkg = r && r.package;
      if (!pkg) throw new Error('后端未返回部署包信息');
      setPackMsg(`部署包已生成：${pkg.id}（${pkg.robot_type} · ${pkg.control_hz}Hz · 力安全阈值 ${pkg.force_limit_n}N · 安全 Harness ${pkg.safety_harness ? '开启' : '关闭'}）`);
      await loadPkgs(pkg.id);
    } catch (e: any) {
      setPackErr('生成部署包失败：' + (e?.message || String(e)));
    } finally {
      setCreating(false);
    }
  };

  const runPreflight = async () => {
    if (!pkgId) { setOpsErr('请先选择部署包（可在第一栏生成）'); return; }
    if (!hostId) { setOpsErr('请先选择目标 SSH 主机'); return; }
    setPreflighting(true); setOpsErr(''); setOpsMsg(''); setPreflightRes(null);
    try {
      const r = await preflightDeploy({ package_id: pkgId, host_id: hostId });
      setPreflightRes(r || { ok: false, error: '后端未返回预检结果' });
      setOpsMsg(r && r.ok ? '只读预检完成：仅执行只读检查，未下发任何运动指令' : '只读预检返回异常，请查看下方报告与原始输出');
    } catch (e: any) {
      setOpsErr('只读预检失败：' + (e?.message || String(e)));
    } finally {
      setPreflighting(false);
    }
  };

  const doDispatch = async () => {
    if (!pkgId) { setOpsErr('请先选择部署包（可在第一栏生成）'); return; }
    if (!hostId) { setOpsErr('请先选择目标 SSH 主机'); return; }
    setDispatching(true); setOpsErr(''); setOpsMsg(''); setDispatchRes(null);
    if (!confirm) {
      setOpsErr('尚未勾选现场安全确认：本次将以 confirm=false 发送，后端安全门禁会拒绝下发（HTTP 400）。请确认现场安全并勾选后再试。');
    }
    try {
      const r = await dispatchDeploy({ package_id: pkgId, host_id: hostId, confirm, mode: 'dry_run' });
      setDispatchRes(r);
      if (confirm) {
        setOpsMsg('已下发 Dry-Run 部署检查（仅仿真模拟动作，不驱动真机运动）');
      }
    } catch (e: any) {
      setOpsErr('下发失败：' + (e?.message || String(e)));
    } finally {
      setDispatching(false);
    }
  };

  const doStop = async () => {
    if (!hostId) { setOpsErr('请先选择目标 SSH 主机'); return; }
    setStopping(true); setOpsErr(''); setOpsMsg('');
    const hostName = hosts.find((h) => h.id === hostId)?.name || hostId;
    try {
      const r = await stopDeploy(hostId);
      setOpsMsg(r && r.ok
        ? `紧急停止指令已执行：已精确终止主机 ${hostName} 上本平台的 controller_runtime.py 部署进程`
        : '紧急停止返回未确认，请立即到目标主机上手动检查进程状态');
    } catch (e: any) {
      setOpsErr('紧急停止失败：' + (e?.message || String(e)));
    } finally {
      setStopping(false);
    }
  };

  const submitFeedback = async () => {
    setFbSubmitting(true); setFbErr(''); setFbMsg('');
    try {
      const payload: DeployFeedbackInput = { success: fbSuccess, notes: fbNotes.trim() };
      if (!fbSuccess) payload.failure_reason = fbReason || 'other';
      const r = await postDeployFeedback(payload);
      if (r && r.summary) setFbSummary(r.summary);
      await loadFeedback();
      setFbMsg(`反馈已记录：本次${fbSuccess ? '成功' : `失败（${FAIL_REASONS.find((x) => x.value === fbReason)?.label || fbReason}）`}，已更新下方统计`);
      setFbNotes('');
    } catch (e: any) {
      setFbErr('提交反馈失败：' + (e?.message || String(e)));
    } finally {
      setFbSubmitting(false);
    }
  };

  const onPickFeedbackFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files && e.target.files[0];
    e.target.value = '';
    if (!f) return;
    setFbUploading(true); setFbErr(''); setFbMsg('');
    try {
      const text = await f.text();
      const items: any[] = [];
      let whole: any = null;
      try { whole = JSON.parse(text); } catch { whole = null; }
      if (whole !== null) {
        if (Array.isArray(whole)) items.push(...whole);
        else if (whole && typeof whole === 'object') items.push(whole);
      } else {
        for (const line of text.split(/\r?\n/)) {
          const s = line.trim();
          if (!s) continue;
          try {
            const obj = JSON.parse(s);
            if (obj && typeof obj === 'object') items.push(obj);
          } catch {
            /* 跳过无法解析的行 */
          }
        }
      }
      if (!items.length) {
        setFbErr('文件中没有解析到有效的 JSON / JSONL 反馈记录');
        return;
      }
      let okN = 0;
      let failN = 0;
      for (let i = 0; i < items.length; i++) {
        const raw = items[i];
        const rec: DeployFeedbackInput = { ...raw };
        if (typeof (rec as any).success === 'string') {
          rec.success = ['true', '1', 'success', 'ok'].includes(String((rec as any).success).toLowerCase());
        }
        try {
          await postDeployFeedback(rec);
          okN++;
        } catch {
          failN++;
        }
      }
      await loadFeedback();
      setFbMsg(`反馈文件「${f.name}」已上传：成功导入 ${okN} 条${failN ? `，失败 ${failN} 条` : ''}`);
    } catch (err: any) {
      setFbErr('上传反馈文件失败：' + (err?.message || String(err)));
    } finally {
      setFbUploading(false);
    }
  };

  const doReoptimize = async () => {
    setReopting(true); setFbErr(''); setFbMsg(''); setReoptRes(null);
    try {
      const r = await reoptimizeDeploy({ generations: num(reoptGens, 10), pop_size: num(reoptPop, 12) });
      setReoptRes(r);
      setFbMsg('已根据真机反馈触发新一轮仿真自进化训练');
      await loadFeedback();
    } catch (e: any) {
      setFbErr('触发再优化失败：' + (e?.message || String(e)));
    } finally {
      setReopting(false);
    }
  };

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">真机部署与反馈闭环</h2>
          <p className="page-desc">把仿真中进化出的最佳模型打包成真机部署包；经只读预检后以受保护的 Dry-Run 模式安全下发；回收真机反馈并映射成新一轮仿真自进化的调整方向，形成 Real2Sim2Real 闭环。</p>
        </div>
      </div>

      <div className="grid-2 mb-16">
        {/* 第一栏：生成真机部署包 */}
        <div className="card">
          <div className="card-title">生成真机部署包</div>
          {packErr && <div className="notice notice-err">{packErr}</div>}
          {packMsg && <div className="notice">{packMsg}</div>}
          <label className="field">
            <span className="field-label">训练任务（优先列出已完成任务）</span>
            <select value={jobId} onChange={(e) => setJobId(e.target.value)}>
              <option value="">自动（后端取最佳已完成训练任务）</option>
              {jobs.map((j) => (
                <option key={j.id} value={j.id}>
                  {j.name || j.id} · {JOB_STATUS_TEXT[j.status] || j.status} · 验证 SR {pct(j.best?.heldout_sr)}
                </option>
              ))}
            </select>
          </label>
          <div className="form-grid">
            <label className="field">
              <span className="field-label">目标机器人</span>
              <select value={robotType} onChange={(e) => setRobotType(e.target.value)}>
                <option value="dual_piper">dual_piper · 双臂 PiPER（默认）</option>
                <option value="single_piper">single_piper · 单臂 PiPER</option>
              </select>
            </label>
            <label className="field">
              <span className="field-label">控制频率 Hz</span>
              <input type="number" min={1} max={200} step={1} value={controlHz} onChange={(e) => setControlHz(e.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">力安全阈值 N</span>
              <input type="number" min={1} step={0.5} value={forceLimit} onChange={(e) => setForceLimit(e.target.value)} />
            </label>
          </div>
          <label className="check-row">
            <input type="checkbox" checked={safetyHarness} onChange={(e) => setSafetyHarness(e.target.checked)} />
            启用安全 Harness（力门控 / 越界保护 / 超时保护）
          </label>
          <button type="button" className="btn btn-primary" onClick={createPackage} disabled={creating}>
            {creating ? (<><span className="spin" /> 正在打包…</>) : '生成部署包'}
          </button>

          <div className="section-head mt-16">
            <h4 className="section-title">已生成的部署包（{pkgs.length}）</h4>
            <button type="button" className="btn btn-sm" onClick={() => loadPkgs()}>刷新</button>
          </div>
          {pkgs.length === 0 && <div className="muted small">暂无部署包，选择训练任务后点击「生成部署包」。</div>}
          {pkgs.map((p) => (
            <div className="deploy-pkg" key={p.id}>
              <div style={{ minWidth: 0 }}>
                <div className="row" style={{ gap: 8 }}>
                  <b className="mono">{p.id}</b>
                  <span className={`badge ${p.status === 'ready' ? 'badge-ok' : 'badge-info'}`}>{p.status || 'ready'}</span>
                  <span className="badge">{p.robot_type}</span>
                </div>
                <div className="small muted mt-8">
                  任务 {p.job_id || '—'} · 场景 {p.scene_id || '—'} · {p.control_hz}Hz · 力阈值 {p.force_limit_n}N · Harness {p.safety_harness ? '开' : '关'}
                </div>
                <div className="small muted mt-8">创建时间 {fmtDateTime(p.created_at)}</div>
              </div>
              <a
                className="btn btn-sm"
                href={assetUrl(p.download_url || `/api/deploy/packages/${p.id}/download`)}
                download
              >下载部署 zip</a>
            </div>
          ))}
        </div>

        {/* 第二栏：预检与安全下发 */}
        <div className="card">
          <div className="card-title">真机主机预检与安全下发（受保护）</div>
          {opsErr && <div className="notice notice-err">{opsErr}</div>}
          {opsMsg && <div className="notice">{opsMsg}</div>}

          <div className="form-grid">
            <label className="field">
              <span className="field-label">目标 SSH 主机</span>
              <select value={hostId} onChange={(e) => setHostId(e.target.value)}>
                {hosts.length === 0 && <option value="">暂无已配置主机</option>}
                {hosts.map((h) => (
                  <option key={h.id} value={h.id}>{h.name}（{h.username}@{h.host}）</option>
                ))}
              </select>
            </label>
            <label className="field">
              <span className="field-label">部署包</span>
              <select value={pkgId} onChange={(e) => setPkgId(e.target.value)}>
                {pkgs.length === 0 && <option value="">暂无部署包</option>}
                {pkgs.map((p) => (
                  <option key={p.id} value={p.id}>{p.id} · {p.robot_type} · {p.control_hz}Hz</option>
                ))}
              </select>
            </label>
          </div>

          <button type="button" className="btn btn-sm" onClick={runPreflight} disabled={preflighting || !pkgId || !hostId}>
            {preflighting ? (<><span className="spin" /> 正在只读预检…</>) : '执行只读预检'}
          </button>
          <div className="small muted mt-8">只读预检会通过 SSH 执行 uname / Python 版本 / 串口设备 / 磁盘剩余等检查，<b>绝不下发运动指令</b>。</div>

          {preflightRes && (
            <div className="mt-12">
              <div className="row mb-12" style={{ gap: 8 }}>
                <span className={`badge ${preflightRes.ok ? 'badge-ok' : 'badge-err'}`}>{preflightRes.ok ? '预检通过' : '预检异常'}</span>
                {preflightRes.error && <span className="small text-err">{preflightRes.error}</span>}
              </div>
              {preflightRes.report && Object.keys(preflightRes.report).length > 0 && (
                <div className="report-grid mb-12">
                  {Object.entries(preflightRes.report).map(([k, v]) => (
                    <div className="report-kv" key={k}>
                      <b>{REPORT_LABELS[k] || k} <span className="mono" style={{ opacity: 0.7 }}>{k}</span></b>
                      <span className="mono small">{fmtReportVal(v)}</span>
                    </div>
                  ))}
                </div>
              )}
              {preflightRes.raw_tail && (
                <>
                  <div className="small muted mb-8">原始输出（末尾）：</div>
                  <pre className="pre-code">{preflightRes.raw_tail}</pre>
                </>
              )}
            </div>
          )}

          <div className="danger-box mt-16">
            <b>⚠ 高风险安全警告：</b>真机运动属于高风险操作。本平台默认仅下发 <code>--dry-run</code> 仿真模拟动作，不会驱动真机执行；必须到现场确认急停、围栏与人员安全后再手动开启真机执行，且仍需在目标机上对 <code>controller_runtime.py</code> 显式传入 <code>--execute</code>。在未完成现场安全确认前，请勿尝试真机执行。
          </div>

          <label className="check-row">
            <input type="checkbox" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />
            我已确认现场安全，授权在目标主机运行 dry-run 部署检查
          </label>
          {!confirm && (
            <div className="small text-warn mb-12">
              未勾选确认时仍可点击下方按钮：前端将如实发送 confirm=false，后端安全门禁会以 HTTP 400 拒绝下发（前后端双重安全）。
            </div>
          )}

          <div className="row mb-12" style={{ gap: 10 }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={doDispatch}
              disabled={dispatching || !pkgId || !hostId}
            >
              {dispatching ? (<><span className="spin" /> 正在下发…</>) : (confirm ? '下发 Dry-Run 部署检查' : '下发 Dry-Run 部署检查（未确认）')}
            </button>
            <button
              type="button"
              className="btn btn-warn-solid"
              onClick={doStop}
              disabled={stopping || !hostId}
              title="立即停止目标主机上的 controller_runtime.py 部署进程"
            >
              {stopping ? (<><span className="spin" /> 正在发送…</>) : '■ 紧急停止（停止目标机上的部署进程）'}
            </button>
          </div>

          {dispatchRes && (
            <div className="mt-12">
              <div className="row mb-8" style={{ gap: 8 }}>
                <span className={`badge ${dispatchRes.ok ? 'badge-ok' : 'badge-err'}`}>{dispatchRes.ok ? '下发成功' : '下发失败'}</span>
                <span className="badge">模式：{dispatchRes.mode || 'dry_run'}</span>
              </div>
              {dispatchRes.output_tail && (
                <>
                  <div className="small muted mb-8">远端输出（末尾）：</div>
                  <pre className="pre-code">{dispatchRes.output_tail}</pre>
                </>
              )}
            </div>
          )}
        </div>
      </div>

      {/* 第三栏：反馈回流 → 再进化 */}
      <div className="card">
        <div className="card-title">
          <span>真机反馈回流 → 触发新一轮仿真自进化</span>
          {fbSummary && (
            <span className="row" style={{ gap: 8 }}>
              <span className="badge">累计反馈 {fbSummary.total ?? 0} 次</span>
              <span className={`badge ${(Number(fbSummary.success_rate) || 0) >= 0.6 ? 'badge-ok' : 'badge-warn'}`}>
                成功率 {pct(fbSummary.success_rate)}
              </span>
              {fbSummary.top_failure && <span className="badge badge-err">主要失败模式：{failureLabel(fbSummary.top_failure)}</span>}
            </span>
          )}
        </div>

        {fbErr && <div className="notice notice-err">{fbErr}</div>}
        {fbMsg && <div className="notice">{fbMsg}</div>}

        <div className="deploy-feedback-grid">
          {/* 左：提交反馈 */}
          <div>
            <div className="sub-card">
              <div className="small" style={{ fontWeight: 700, marginBottom: 10 }}>录入本次真机执行反馈</div>
              <div className="radio-row">
                <span className="field-label">本次执行是否成功：</span>
                <label><input type="radio" name="fb-success" checked={fbSuccess} onChange={() => setFbSuccess(true)} /> 是（成功）</label>
                <label><input type="radio" name="fb-success" checked={!fbSuccess} onChange={() => setFbSuccess(false)} /> 否（失败）</label>
              </div>
              <label className="field">
                <span className="field-label">失败原因（失败时填写）</span>
                <select value={fbReason} onChange={(e) => setFbReason(e.target.value)} disabled={fbSuccess}>
                  {FAIL_REASONS.map((r) => <option key={r.value} value={r.value}>{r.label}（{r.value}）</option>)}
                </select>
              </label>
              <label className="field">
                <span className="field-label">备注说明 notes</span>
                <input value={fbNotes} onChange={(e) => setFbNotes(e.target.value)} placeholder="例如：真机第 3 次尝试，方块在抓取阶段滑落" />
              </label>
              <button type="button" className="btn btn-primary btn-sm" onClick={submitFeedback} disabled={fbSubmitting}>
                {fbSubmitting ? (<><span className="spin" /> 提交中…</>) : '提交反馈'}
              </button>
            </div>

            <div className="sub-card mt-12">
              <div className="small" style={{ fontWeight: 700, marginBottom: 10 }}>或上传反馈文件（JSON / JSONL）</div>
              <div className="small muted mb-12">
                支持单个 JSON 对象、JSON 数组，或每行一个 JSON 对象的 JSONL 文件；解析后逐条提交到反馈接口。示例：{'{'}
                {'"success": false, "failure_reason": "grasp_fail", "notes": "真机第 3 次尝试...'}
                {'}'}
              </div>
              <label className="btn btn-sm" style={{ cursor: fbUploading ? 'not-allowed' : 'pointer', opacity: fbUploading ? 0.6 : 1 }}>
                {fbUploading ? (<><span className="spin" /> 正在解析并上传…</>) : '选择反馈 JSON / JSONL 文件并上传'}
                <input
                  type="file"
                  accept=".json,.jsonl,.txt,application/json"
                  style={{ display: 'none' }}
                  disabled={fbUploading}
                  onChange={onPickFeedbackFile}
                />
              </label>
            </div>
          </div>

          {/* 右：统计与历史 */}
          <div>
            <div className="row mb-12" style={{ gap: 10 }}>
              <div className="fb-kpi"><div className="kpi-label">反馈总次数</div><div className="kpi-value sm">{fbSummary?.total ?? fbItems.length}</div></div>
              <div className="fb-kpi"><div className="kpi-label">整体成功率</div><div className="kpi-value sm text-ok">{pct(fbSummary?.success_rate)}</div></div>
              <div className="fb-kpi"><div className="kpi-label">主要失败模式</div><div className="kpi-value sm" style={{ fontSize: 16 }}>{failureLabel(fbSummary?.top_failure)}</div></div>
              <button type="button" className="btn btn-sm" onClick={() => loadFeedback()}>刷新</button>
            </div>

            <div className="table-wrap fb-table mb-12">
              <table className="tbl tbl-compact">
                <thead>
                  <tr><th>时间</th><th>来源</th><th>结果</th><th>失败原因</th><th>备注</th><th>记录数</th></tr>
                </thead>
                <tbody>
                  {fbItems.length === 0 && <tr><td colSpan={6} className="muted">暂无真机反馈记录</td></tr>}
                  {fbItems.slice(0, 80).map((it, i) => (
                    <tr key={it.id || i}>
                      <td className="small">{fmtTs(it.timestamp)}</td>
                      <td className="small">{it.source || '—'}</td>
                      <td>{it.success ? <span className="badge badge-ok">成功</span> : <span className="badge badge-err">失败</span>}</td>
                      <td className="small">{it.success ? '—' : failureLabel(it.failure_reason)}</td>
                      <td className="small" style={{ maxWidth: 260, wordBreak: 'break-word' }}>{it.notes || '—'}</td>
                      <td className="mono small">{it.records_count ?? '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="reopt-box">
              <div className="row" style={{ gap: 12 }}>
                <label className="num-field">
                  <span>再优化代数 generations</span>
                  <input type="number" min={1} step={1} value={reoptGens} onChange={(e) => setReoptGens(e.target.value)} />
                </label>
                <label className="num-field">
                  <span>每代候选数 pop_size</span>
                  <input type="number" min={2} step={1} value={reoptPop} onChange={(e) => setReoptPop(e.target.value)} />
                </label>
                <button
                  type="button"
                  className="btn btn-success btn-lg"
                  onClick={doReoptimize}
                  disabled={reopting}
                >
                  {reopting ? (<><span className="spin" /> 正在汇总反馈并启动训练…</>) : '把真机反馈用于仿真再进化'}
                </button>
              </div>
              <div className="small muted mt-8">
                系统会汇总近期真机反馈中的失败模式（如 grasp_fail 多则侧重调整 grasp_z 先验并提高困难采样比重），自动启动新一轮 RSI 自进化训练。
              </div>

              {reoptRes && (
                <div className="result-box result-ok mt-12">
                  <div style={{ fontWeight: 700 }}>✓ 已根据真机反馈启动新一轮仿真自进化</div>
                  <div className="small mt-8">
                    新训练任务：<b className="mono">{reoptRes.job?.id || '—'}</b>
                    {reoptRes.job?.name ? ` · ${reoptRes.job.name}` : ''}
                    {' '}· 状态 {JOB_STATUS_TEXT[reoptRes.job?.status || ''] || reoptRes.job?.status || '—'}
                  </div>
                  {reoptRes.feedback_summary && (
                    <div className="small mt-8">
                      依据反馈：共 {reoptRes.feedback_summary.total ?? '—'} 条 · 成功率 {pct(reoptRes.feedback_summary.success_rate)} · 主要失败模式 {failureLabel(reoptRes.feedback_summary.top_failure)}
                    </div>
                  )}
                  {Array.isArray(reoptRes.adjustment_notes) && reoptRes.adjustment_notes.length > 0 && (
                    <div className="mt-8">
                      <div className="small" style={{ fontWeight: 700 }}>本次策略调整说明：</div>
                      <ul className="adj-list">
                        {reoptRes.adjustment_notes.map((n, i) => <li key={i}>{n}</li>)}
                      </ul>
                    </div>
                  )}
                  <div className="row mt-12">
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      onClick={() => onNavigate?.('evolve-studio')}
                    >去仿真工作室实时看新一轮训练 →</button>
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
