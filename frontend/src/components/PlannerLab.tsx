import React, { useEffect, useState } from 'react';
import { apiGet, apiPost } from '../api';
import type { PlanResponse, Scenario } from '../types';

export default function PlannerLab() {
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [sid, setSid] = useState('');
  const [instruction, setInstruction] = useState('');
  const [user, setUser] = useState('');
  const [candidate, setCandidate] = useState('');
  const [gt, setGt] = useState('');
  const [showGt, setShowGt] = useState(false);
  const [useContract, setUseContract] = useState(true);
  const [genRemote, setGenRemote] = useState(false);
  const [baseUrl, setBaseUrl] = useState('http://127.0.0.1:18090/v1');
  const [modelName, setModelName] = useState('m');
  const [apiKey, setApiKey] = useState('');
  const [res, setRes] = useState<PlanResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  const applyScenario = (s: Scenario) => {
    setSid(s.id); setInstruction(s.instruction); setUser(s.user);
    setCandidate(s.candidate_dsl); setGt(s.gt);
  };

  useEffect(() => {
    apiGet<{ scenarios: Scenario[] }>('/api/planner/scenarios').then((r) => {
      setScenarios(r.scenarios);
      if (r.scenarios[0]) applyScenario(r.scenarios[0]);
    }).catch((e) => setErr(e.message));
  }, []);

  const run = async () => {
    setBusy(true); setErr('');
    try {
      const body: any = { scenario_id: sid, instruction, user, candidate_dsl: candidate, gt, use_contract: useContract, generate_via_endpoint: genRemote };
      if (genRemote) body.endpoint = { base_url: baseUrl, model: modelName, api_key: apiKey, timeout_s: 120 };
      const r = await apiPost<PlanResponse>('/api/planner/run', body);
      setRes(r);
      if (genRemote && r.generation) setCandidate(r.final_dsl);
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">原子 DSL 规划与物理规则契约工作台</h2>
          <p className="page-desc">测试模型生成的原子规划在执行物理规则契约（非交接按物体 x 正负取臂、交接后持物手一致性、坐标包络截断）前后的差异，支持直接连接远程 Basalt / vLLM / llama.cpp OpenAI 端点。</p>
        </div>
      </div>

      {err && <div className="notice notice-err">{err}</div>}

      <div className="card mb-16">
        <div className="card-title">选择内置测试场景</div>
        <div className="row">
          {scenarios.map((s) => (
            <button key={s.id} className={`btn btn-sm ${sid === s.id ? 'btn-primary' : ''}`} onClick={() => applyScenario(s)}>{s.title}</button>
          ))}
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-title">输入场景与指令</div>
          <label className="field"><span className="field-label">完整场景上下文（含物体坐标行，供契约解析 x 正负）</span>
            <textarea value={user} onChange={(e) => setUser(e.target.value)} rows={6} className="mono" /></label>
          <label className="field"><span className="field-label">用户指令（单独说明）</span>
            <input value={instruction} onChange={(e) => setInstruction(e.target.value)} /></label>
          <label className="check-row"><input type="checkbox" checked={genRemote} onChange={(e) => setGenRemote(e.target.checked)} /> 调用远程 OpenAI 兼容端点自动生成规划（不勾选则使用下方候选计划）</label>
          {genRemote && (
            <div className="notice">
              <div className="form-grid">
                <label className="field"><span className="field-label">端点 Base URL（如 http://IP:端口/v1）</span><input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} /></label>
                <label className="field"><span className="field-label">模型名</span><input value={modelName} onChange={(e) => setModelName(e.target.value)} /></label>
              </div>
              <label className="field"><span className="field-label">API Key（可选，仅本次请求使用）</span><input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} /></label>
              <div className="small muted">提示：App 后端会在后端机器上访问该 URL。若模型服务在远程服务器本地监听 127.0.0.1，请通过端口转发或局域网 IP 访问。</div>
            </div>
          )}
          {!genRemote && (
            <label className="field"><span className="field-label">候选规划 DSL（模型原始输出）</span>
              <textarea value={candidate} onChange={(e) => setCandidate(e.target.value)} className="mono" rows={5} /></label>
          )}
          <label className="check-row"><input type="checkbox" checked={useContract} onChange={(e) => setUseContract(e.target.checked)} /> 启用物理规则契约后处理</label>
          <label className="check-row"><input type="checkbox" checked={showGt} onChange={(e) => setShowGt(e.target.checked)} /> 显示仿真标准答案 GT 对照（仅本地自检，不用于契约修复）</label>
          {showGt && <label className="field"><span className="field-label">GT DSL</span><textarea value={gt} onChange={(e) => setGt(e.target.value)} className="mono" rows={3} /></label>}
          <button className="btn btn-primary" onClick={run} disabled={busy}>{busy ? '执行中...' : (genRemote ? '调用端点生成并检查契约' : '执行契约检查与对比')}</button>
        </div>

        <div className="card">
          <div className="card-title">契约执行结果</div>
          {!res && <p className="muted">点击“执行契约检查与对比”查看结果。</p>}
          {res && (
            <>
              <div className="row mb-12">
                <span className={`badge ${res.before_parse.syntax_ok ? 'badge-ok' : 'badge-err'}`}>修复前语法 {res.before_parse.syntax_ok ? '合法' : '非法'}</span>
                <span className={`badge ${res.after_parse.invariants.holder_chain_ok ? 'badge-ok' : 'badge-err'}`}>持物手一致性 {res.after_parse.invariants.holder_chain_ok ? '通过' : '违反'}</span>
                <span className={`badge ${res.after_parse.invariants.envelope_ok ? 'badge-ok' : 'badge-warn'}`}>坐标包络 {res.after_parse.invariants.envelope_ok ? '通过' : '超界'}</span>
                {res.diff_changed ? <span className="badge badge-warn">契约改写了输出</span> : <span className="badge badge-ok">输出未变（零损伤/恒等）</span>}
              </div>
              <div className="small muted mb-12">模型原始输出（规范化后）：</div>
              <div className="pre-code mb-12">{res.model_only || '(空)'}</div>
              <div className="small muted mb-12">契约处理后最终可执行 DSL：</div>
              <pre className={`pre-code ${res.diff_changed ? 'diff-changed' : ''}`}>{res.final_dsl || '(空)'}</pre>
              {res.with_rule_eval && (
                <div className={`notice mt-12 ${res.with_rule_eval.semantic_ok ? '' : 'notice-err'}`}>
                  契约后语义对照 GT：<b className={res.with_rule_eval.semantic_ok ? 'text-ok' : 'text-err'}>{res.with_rule_eval.semantic_ok ? '通过（完全语义一致）' : '未通过'}</b> — {res.with_rule_eval.reason}
                  {res.model_only_eval && <span className="small muted">（契约前为：{res.model_only_eval.semantic_ok ? '通过' : '未通过'}）</span>}
                </div>
              )}
              {res.before_parse.errors.length > 0 && <div className="text-err small mt-12">原始输出（契约修复前）的语法错误：{res.before_parse.errors.join('；')}</div>}
              {(res.before_parse.chain_errors || []).length > 0 && <div className="text-warn small mt-12">原始输出（契约修复前）的物理不变量问题（已由契约修正）：{(res.before_parse.chain_errors || []).join('；')}</div>}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
