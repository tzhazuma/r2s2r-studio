import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  chatAgent, createAgentProfile, discoverModelEndpoints, getModelConfig, listAgentProfiles,
  testAgent, updateAgentProfile, updateModelConfig,
} from '../platformApi';
import type {
  AgentChatRequest, AgentProfile, AgentProfileInput, AgentToolCall, DiscoveredEndpoint, ModelConfigData,
} from '../platformApi';

export const MODEL_CFG_EVENT = 'r2s2r-model-config-changed';

export function notifyModelConfigChanged() {
  try {
    window.dispatchEvent(new CustomEvent(MODEL_CFG_EVENT));
  } catch {
    /* ignore */
  }
}

export function llmOptionLabel(p: AgentProfile): string {
  const tags: string[] = [];
  if (p.transport === 'ssh') tags.push('SSH隧道');
  else if (p.id === 'opencode-deepseek-flash') tags.push('云端API');
  if (p.vision_capable) tags.push('多模态');
  return `${p.name}${tags.length ? `（${tags.join('·')}）` : ''}`;
}

export function LLMSelect({ label, value, profiles, onChange, hint, disabled }: {
  label?: string;
  value: string;
  profiles: AgentProfile[];
  onChange: (pid: string) => void;
  hint?: string;
  disabled?: boolean;
}) {
  const cur = profiles.find((p) => p.id === value);
  return (
    <label className="field" style={{ marginBottom: 8 }}>
      {label && <span className="field-label">{label}</span>}
      <select value={value || ''} onChange={(e) => onChange(e.target.value)} disabled={disabled}>
        {value && !cur && <option value={value}>{value}（未找到配置）</option>}
        {profiles.map((p) => <option key={p.id} value={p.id}>{llmOptionLabel(p)}</option>)}
      </select>
      {(hint || cur?.note || cur?.model) && (
        <span className="small muted" style={{ lineHeight: 1.45 }}>
          {hint || cur?.note || `model=${cur?.model} · ${cur?.base_url}`}
        </span>
      )}
    </label>
  );
}

/* ========================== LLM 高级管理弹窗 ========================== */

export function LLMManagerModal({ open, onClose, profiles, onProfilesChanged }: {
  open: boolean;
  onClose: () => void;
  profiles: AgentProfile[];
  onProfilesChanged?: (items: AgentProfile[]) => void;
}) {
  const [selId, setSelId] = useState('new');
  const [name, setName] = useState('');
  const [transport, setTransport] = useState('http');
  const [sshHost, setSshHost] = useState('srv148');
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [vision, setVision] = useState(false);
  const [ctxTokens, setCtxTokens] = useState('32768');
  const [reasonEffort, setReasonEffort] = useState('');
  const [extraBody, setExtraBody] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');
  const [testOut, setTestOut] = useState('');
  const [discovering, setDiscovering] = useState(false);
  const [discovered, setDiscovered] = useState<DiscoveredEndpoint[]>([]);

  const fillForm = useCallback((p?: AgentProfile | null) => {
    if (!p) {
      setSelId('new'); setName(''); setTransport('http'); setSshHost('srv148');
      setBaseUrl(''); setModel(''); setVision(false); setCtxTokens('32768');
      setReasonEffort(''); setExtraBody(''); setApiKey(''); setNote('');
    } else {
      setSelId(p.id); setName(p.name || ''); setTransport(p.transport || 'http');
      setSshHost(p.ssh_host_id || 'srv148'); setBaseUrl(p.base_url || '');
      setModel(p.model || ''); setVision(Boolean(p.vision_capable));
      setCtxTokens(String(p.context_tokens || 32768)); setReasonEffort(p.reasoning_effort || '');
      setExtraBody(p.extra_body ? JSON.stringify(p.extra_body, null, 2) : '');
      setApiKey(''); setNote(p.note || '');
    }
  }, []);

  useEffect(() => {
    if (open) {
      const first = profiles[0];
      if (selId !== 'new' && profiles.some((p) => p.id === selId)) {
        fillForm(profiles.find((p) => p.id === selId));
      } else if (selId !== 'new' || !baseUrl) {
        if (first) fillForm(first);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  if (!open) return null;

  const refresh = async (pickId?: string) => {
    const r = await listAgentProfiles();
    const items = r.items || [];
    onProfilesChanged?.(items);
    if (pickId) fillForm(items.find((p) => p.id === pickId));
    return items;
  };

  const save = async (andTest = false) => {
    setErr(''); setMsg(''); setTestOut('');
    if (!name.trim() || !baseUrl.trim()) { setErr('请填写配置名称和 base_url'); return; }
    if (transport !== 'ssh' && !model.trim()) { setErr('请填写模型名 model（SSH llama-server 可填 m）'); return; }
    const payload: AgentProfileInput = {
      name: name.trim(), transport, ssh_host_id: transport === 'ssh' ? sshHost : '',
      base_url: baseUrl.trim(), model: model.trim() || 'm', vision_capable: vision,
      context_tokens: Number(ctxTokens) || 32768, note: note.trim(), kind: transport === 'ssh' ? 'local' : 'api',
    };
    if (apiKey.trim()) payload.api_key = apiKey.trim();
    if (reasonEffort.trim()) payload.reasoning_effort = reasonEffort.trim();
    if (extraBody.trim()) payload.extra_body = extraBody.trim();
    setBusy(true);
    try {
      const r = selId === 'new' ? await createAgentProfile(payload) : await updateAgentProfile(selId, payload);
      const saved = r.profile;
      await refresh(saved.id);
      setMsg(`已保存 LLM 配置：${saved.name}（${saved.id}），API Key 只保存在后端进程内存`);
      if (andTest) {
        setTestOut('正在测试连接…');
        const t = await testAgent(saved.id);
        setTestOut(t.ok
          ? `连接成功 · 延迟 ${t.latency_ms}ms · 模型返回：${t.reply_preview}`
          : `连接失败：${t.error}`);
      }
    } catch (e: any) {
      setErr('保存失败：' + (e?.message || String(e)));
    } finally {
      setBusy(false);
    }
  };

  const runDiscover = async () => {
    setDiscovering(true); setErr('');
    try {
      const r = await discoverModelEndpoints();
      setDiscovered(r.endpoints || []);
    } catch (e: any) {
      setErr('端点探测失败：' + (e?.message || String(e)));
    } finally {
      setDiscovering(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ maxWidth: 820 }}>
        <div className="card-title">
          <span>LLM 交互与辅助模型管理（支持本地 / SSH 隧道 / 云端 API）</span>
          <button type="button" className="btn btn-sm btn-ghost" onClick={onClose}>✕ 关闭</button>
        </div>
        {err && <div className="notice notice-err">{err}</div>}
        {msg && <div className="notice">{msg}</div>}

        <div className="row mb-12" style={{ gap: 8 }}>
          <label className="field" style={{ flex: 1, marginBottom: 0 }}>
            <span className="field-label">选择已有 LLM 配置进行编辑</span>
            <select
              value={selId}
              onChange={(e) => {
                const v = e.target.value;
                if (v === '__new__') fillForm(null);
                else fillForm(profiles.find((p) => p.id === v));
              }}
            >
              {selId === 'new' && <option value="new">＋ 新建 LLM 配置</option>}
              {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}（{p.id}）</option>)}
              <option value="__new__">＋ 新建 LLM 配置…</option>
            </select>
          </label>
          <button type="button" className="btn btn-sm" style={{ marginTop: 20 }} onClick={() => fillForm(null)}>新建空白</button>
        </div>

        <div className="form-grid">
          <label className="field">
            <span className="field-label">显示名称</span>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：Qwen3.5-4B（148 服务器）" />
          </label>
          <label className="field">
            <span className="field-label">接入通道 transport</span>
            <select value={transport} onChange={(e) => setTransport(e.target.value)}>
              <option value="http">http · 直连 OpenAI 兼容接口（本机/公网 API）</option>
              <option value="ssh">ssh · 经 SSH 隧道在远端调用 curl（穿透防火墙/127.0.0.1 端口）</option>
            </select>
          </label>
          {transport === 'ssh' && (
            <label className="field">
              <span className="field-label">SSH 目标主机</span>
              <select value={sshHost} onChange={(e) => setSshHost(e.target.value)}>
                <option value="srv148">srv148 · 10.19.138.148（4×5090 服务器）</option>
                <option value="srv149">srv149 · 10.19.138.149（4×5090 服务器）</option>
                <option value="desk5090">desk5090 · 10.19.127.168（5090 桌面工作站）</option>
              </select>
            </label>
          )}
          <label className="field">
            <span className="field-label">base_url（{transport === 'ssh' ? '远端机器视角地址，如 http://127.0.0.1:端口/v1' : '接口根地址'}）</span>
            <input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="http://127.0.0.1:18010/v1" />
          </label>
          <label className="field">
            <span className="field-label">模型名 model</span>
            <input value={model} onChange={(e) => setModel(e.target.value)} placeholder="模型 ID，本地单模型 llama-server 可填 m" />
          </label>
          <label className="field">
            <span className="field-label">上下文窗口 tokens（小窗口自动启用紧凑工具模式）</span>
            <input type="number" value={ctxTokens} onChange={(e) => setCtxTokens(e.target.value)} />
          </label>
        </div>

        <div className="row mb-12" style={{ gap: 16 }}>
          <label className="row" style={{ gap: 6, cursor: 'pointer' }}>
            <input type="checkbox" checked={vision} onChange={(e) => setVision(e.target.checked)} />
            <span className="small">支持图像输入（多模态 VLM，建模 VLM 模式会发送关键帧）</span>
          </label>
        </div>

        <div className="form-grid">
          <label className="field">
            <span className="field-label">API Key（留空保持不变；只存后端内存，绝不写盘）</span>
            <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="sk-...（本地端点可留空）" />
          </label>
          <label className="field">
            <span className="field-label">reasoning_effort（可选：low / medium / high）</span>
            <input value={reasonEffort} onChange={(e) => setReasonEffort(e.target.value)} placeholder="留空则不传" />
          </label>
        </div>
        <label className="field">
          <span className="field-label">extra_body（可选 JSON，合并进请求体，如关闭思考 chat_template_kwargs）</span>
          <textarea value={extraBody} onChange={(e) => setExtraBody(e.target.value)} rows={2} placeholder='{"chat_template_kwargs": {"enable_thinking": false}}' />
        </label>
        <label className="field">
          <span className="field-label">备注说明</span>
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="显示在下拉框下方的提示文字" />
        </label>

        <div className="row" style={{ gap: 8 }}>
          <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={() => save(false)}>保存配置</button>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => save(true)}>保存并测试连接</button>
          <button type="button" className="btn btn-sm" disabled={discovering} onClick={runDiscover}>
            {discovering ? '正在探测…' : '探测各端点在线模型列表'}
          </button>
        </div>
        {testOut && <div className="notice mt-12 small">{testOut}</div>}

        {discovered.length > 0 && (
          <div className="mt-12" style={{ borderTop: '1px solid var(--border)', paddingTop: 10 }}>
            <div className="small" style={{ fontWeight: 700, marginBottom: 6 }}>端点实时探测结果（点击模型名填入上方表单）：</div>
            {discovered.map((ep) => (
              <div key={ep.profile_id} className="small mb-12" style={{ marginBottom: 6 }}>
                <span className={`badge ${ep.online ? 'badge-ok' : 'badge-warn'}`}>{ep.online ? '在线' : '未响应'}</span>{' '}
                <b>{ep.name}</b>
                <div className="row mt-8" style={{ gap: 6, marginTop: 4 }}>
                  {ep.models.map((m) => (
                    <button
                      key={m}
                      type="button"
                      className="btn btn-sm btn-ghost mono"
                      style={{ border: '1px solid var(--border)' }}
                      onClick={() => {
                        const src = profiles.find((p) => p.id === ep.profile_id);
                        if (src) {
                          fillForm({ ...src, model: m });
                        }
                      }}
                    >{m}</button>
                  ))}
                  {ep.online && ep.models.length === 0 && <span className="muted">无聊天模型列表</span>}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

/* ========================== 作用域内嵌 Copilot 卡片 ========================== */

interface LocalMsg {
  id: number;
  role: 'user' | 'assistant';
  text: string;
  tools?: AgentToolCall[];
  model?: string;
  profileName?: string;
  err?: boolean;
}

const SCOPE_HINT: Record<string, { label: string; welcome: string; quick: string[]; placeholder: string }> = {
  modeling: {
    label: '建模作用域',
    welcome: '这里是建模专用交互助手。可以直接用自然语言切换建模模型/算法、标定方式、几何先验或建模使用的 LLM，也可以描述要生成的场景。上方下拉框随时更换本环节使用的 LLM。',
    quick: [
      '把建模模型切换成 LLM 语义增强建模',
      '把建模模型换成运动前景融合',
      '把建模几何先验改成圆柱体',
      '把建模用的 LLM 换成 Qwen3.5-4B',
      '恢复默认建模配置（经典视觉 + ArUco）',
    ],
    placeholder: '例如：把建模模型改成 LLM 语义增强，或者把建模 LLM 换成 Muse 30B…',
  },
  training: {
    label: '自适应训练作用域',
    welcome: '这里是自适应训练专用交互助手。可以直接用自然语言切换策略模型（技能状态机 / 16 MLP / 32 MLP）、分层结构（单层 / 两层 / 三层）、开关训练 LLM 先验辅助或更换训练 LLM。上方下拉框随时更换本环节使用的 LLM。',
    quick: [
      '把训练分层结构改成三层语言规划',
      '把策略模型换成 32 隐层 MLP',
      '把分层结构改成两层子目标分层',
      '开启训练 LLM 辅助先验',
      '把训练用的 LLM 换成 DeepSeek',
    ],
    placeholder: '例如：把训练改成三层结构并开启训练 LLM 辅助…',
  },
  copilot: {
    label: '全局作用域',
    welcome: '全局交互助手，可跨建模、训练、实时画面与部署包操作。',
    quick: ['读取当前模型与分层配置', '恢复默认推荐配置'],
    placeholder: '输入指令…',
  },
};

export function ScopedCopilotCard({ scope }: { scope: 'modeling' | 'training' | 'copilot' }) {
  const meta = SCOPE_HINT[scope] || SCOPE_HINT.copilot;
  const [mCfg, setMCfg] = useState<ModelConfigData | null>(null);
  const [profiles, setProfiles] = useState<AgentProfile[]>([]);
  const [switchingLlm, setSwitchingLlm] = useState(false);
  const [testText, setTestText] = useState('');
  const [testing, setTesting] = useState(false);
  const [mgrOpen, setMgrOpen] = useState(false);
  const [msgs, setMsgs] = useState<LocalMsg[]>([{ id: 0, role: 'assistant', text: meta.welcome }]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [sessionId, setSessionId] = useState('');
  const idRef = useRef(1);
  const boxRef = useRef<HTMLDivElement | null>(null);

  const reloadCfg = useCallback(async () => {
    try {
      const r = await getModelConfig();
      setMCfg(r.config);
      setProfiles(r.llm_profiles || []);
    } catch {
      try {
        const r = await listAgentProfiles();
        setProfiles(r.items || []);
      } catch { /* ignore */ }
    }
  }, []);

  useEffect(() => {
    reloadCfg();
    const onEvt = () => { reloadCfg(); };
    window.addEventListener(MODEL_CFG_EVENT, onEvt);
    return () => window.removeEventListener(MODEL_CFG_EVENT, onEvt);
  }, [reloadCfg]);

  useEffect(() => {
    const el = boxRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [msgs, sending]);

  const currentPid = scope === 'modeling'
    ? (mCfg?.modeling.llm_profile_id || mCfg?.llm_scopes.modeling || '')
    : scope === 'training'
      ? (mCfg?.training.training_llm_profile_id || mCfg?.llm_scopes.training || '')
      : (mCfg?.llm_scopes.copilot || '');

  const onPickScopeLlm = async (pid: string) => {
    setSwitchingLlm(true); setTestText('');
    try {
      await updateModelConfig({ section: 'llm_scopes', patch: { [scope]: pid } });
      await reloadCfg();
      notifyModelConfigChanged();
    } catch (e: any) {
      setMsgs((prev) => [...prev, { id: idRef.current++, role: 'assistant', err: true, text: '切换 LLM 失败：' + (e?.message || String(e)) }]);
    } finally {
      setSwitchingLlm(false);
    }
  };

  const onTest = async () => {
    if (!currentPid) return;
    setTesting(true); setTestText('');
    try {
      const r = await testAgent(currentPid);
      setTestText(r.ok ? `连通正常（${r.latency_ms}ms）：${r.reply_preview || ''}` : `连接失败：${r.error}`);
    } catch (e: any) {
      setTestText('连接异常：' + (e?.message || String(e)));
    } finally {
      setTesting(false);
    }
  };

  const send = async (preset?: string) => {
    const text = (preset !== undefined ? preset : input).trim();
    if (!text || sending) return;
    if (preset === undefined) setInput('');
    setMsgs((prev) => [...prev, { id: idRef.current++, role: 'user', text }]);
    setSending(true);
    try {
      const body: AgentChatRequest = { message: text, scope };
      if (sessionId) body.session_id = sessionId;
      const r = await chatAgent(body);
      if (r.session_id) setSessionId(r.session_id);
      setMsgs((prev) => [...prev, {
        id: idRef.current++, role: 'assistant', text: r.reply || '(无文本回复)',
        tools: r.tool_calls || [], model: r.model_used, profileName: r.profile_name,
      }]);
      if ((r.tool_calls || []).length) {
        await reloadCfg();
        notifyModelConfigChanged();
      }
    } catch (e: any) {
      setMsgs((prev) => [...prev, { id: idRef.current++, role: 'assistant', err: true, text: '调用失败：' + (e?.message || String(e)) }]);
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="card mt-12" style={{ marginTop: 16 }}>
      <div className="card-title">
        <span>自然语言交互 · {meta.label}（可直接改本环节模型与分层结构）</span>
        <span className="badge badge-info">scope={scope}</span>
      </div>
      <p className="small muted" style={{ marginTop: -4, marginBottom: 10 }}>{meta.welcome}</p>

      <div className="row" style={{ gap: 12, alignItems: 'flex-end', flexWrap: 'wrap' }}>
        <div style={{ flex: '1 1 320px', minWidth: 240 }}>
          <LLMSelect
            label={`本环节（${meta.label}）使用的 LLM`}
            value={currentPid}
            profiles={profiles}
            onChange={onPickScopeLlm}
            disabled={switchingLlm}
          />
        </div>
        <div className="row mb-12" style={{ gap: 8 }}>
          <button type="button" className="btn btn-sm" disabled={!currentPid || testing} onClick={onTest}>
            {testing ? '测试中…' : '测试当前 LLM'}
          </button>
          <button type="button" className="btn btn-sm" onClick={() => setMgrOpen(true)}>管理 / 添加 LLM</button>
        </div>
      </div>
      {testText && <div className="small muted mb-12">{testText}</div>}

      <div className="row mb-12" style={{ gap: 6 }}>
        {meta.quick.map((q) => (
          <button key={q} type="button" className="btn btn-sm btn-ghost" style={{ border: '1px solid var(--border)' }} onClick={() => send(q)} disabled={sending}>
            {q}
          </button>
        ))}
      </div>

      <div ref={boxRef} style={{ maxHeight: 300, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 10 }}>
        {msgs.map((m) => (
          <div
            key={m.id}
            style={{
              alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start',
              maxWidth: '88%', padding: '8px 12px', borderRadius: 10, fontSize: 13, lineHeight: 1.55,
              background: m.role === 'user' ? 'rgba(56,189,248,0.14)' : m.err ? 'rgba(239,68,68,0.1)' : 'var(--bg-soft)',
              border: '1px solid var(--border)', whiteSpace: 'pre-wrap',
            }}
          >
            {m.text}
            {(m.profileName || m.model) && m.role === 'assistant' && (
              <div className="small muted" style={{ marginTop: 4, fontSize: 11 }}>
                实际调用：{m.profileName || m.model}{m.model && m.profileName ? ` · ${m.model}` : ''}
              </div>
            )}
            {m.tools && m.tools.length > 0 && (
              <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 4 }}>
                {m.tools.map((t, i) => (
                  <span key={i} className={`badge ${t.ok ? 'badge-ok' : 'badge-err'}`} style={{ fontSize: 11, whiteSpace: 'normal' }}>
                    🔧 {t.name}：{(t.result_summary || '').slice(0, 160)}
                  </span>
                ))}
              </div>
            )}
          </div>
        ))}
        {sending && <div className="small muted">正在调用本环节 LLM 并执行工具…</div>}
      </div>

      <div className="row" style={{ gap: 8, flexWrap: 'nowrap' }}>
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          rows={2}
          style={{ flex: 1 }}
          placeholder={meta.placeholder}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }}
        />
        <button type="button" className="btn btn-primary" onClick={() => send()} disabled={sending || !input.trim()}>
          {sending ? '执行中' : '发送'}
        </button>
      </div>

      <LLMManagerModal open={mgrOpen} onClose={() => setMgrOpen(false)} profiles={profiles} onProfilesChanged={(items) => setProfiles(items)} />
    </div>
  );
}
