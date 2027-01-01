import React, { useCallback, useEffect, useRef, useState } from 'react';
import { chatAgent, createAgentProfile, listAgentProfiles, testAgent, updateAgentProfile } from '../platformApi';
import type {
  AgentChatRequest, AgentChatSnapshot, AgentProfile, AgentProfileInput, AgentTestResult, AgentToolCall, ModelConfigData,
} from '../platformApi';
import { getModelConfig, updateModelConfig } from '../platformApi';
import { LLMManagerModal, MODEL_CFG_EVENT, notifyModelConfigChanged } from './ModelConfigShared';

const QUICK_COMMANDS: string[] = [
  '把建模模型切换成 LLM 语义增强建模',
  '把训练分层结构改成三层语言规划并开启训练 LLM 辅助',
  '把建模用的 LLM 换成 Qwen3.5-4B，训练用的 LLM 换成 DeepSeek',
  '恢复默认推荐配置（两层分层 + 经典视觉建模）',
  '读取当前默认模型配置并告诉我平衡方案',
  '把抓取高度降低 1cm，其他不变，改好默认配置',
  '开始一轮 8 代的仿真自进化训练，练中等难度',
  '切到分屏对比模式，让我看看进化前后效果',
  '在场景左边再加一个蓝色方块并重画场景',
  '用刚才训练最好的模型生成一个真机部署包',
];

const TOOL_LABELS: Record<string, string> = {
  start_modeling: '自动建模（Real2Sim 建模）',
  modify_twin_scene: '修改场景物体布局',
  update_default_config: '更新默认训练配置',
  modify_policy_model: '修改策略模型参数',
  start_evolution_training: '启动 RSI 自进化训练',
  get_training_status: '查询训练状态',
  set_live_sim_view: '切换实时仿真视角',
  create_deployment: '生成真机部署包',
  ingest_feedback_and_evolve: '录入真机反馈并触发再进化',
  get_platform_overview: '查询平台总体状态',
  get_model_options: '查询可选模型与分层结构',
  update_model_config: '修改建模/训练/LLM 配置',
  set_scope_llm: '切换作用域 LLM',
};

interface ChatMsg {
  id: number;
  role: 'user' | 'assistant';
  text: string;
  tools?: AgentToolCall[];
  model?: string;
  error?: boolean;
  time: number;
}

function summarizeArgs(args: any): string {
  let s: string;
  try {
    s = typeof args === 'string' ? args : JSON.stringify(args);
  } catch {
    s = String(args);
  }
  if (!s) return '{}';
  return s.length > 160 ? s.slice(0, 160) + '…' : s;
}

function pct(v: any): string {
  if (v === null || v === undefined || v === '') return '—';
  const n = Number(v);
  return Number.isFinite(n) ? `${(n * 100).toFixed(1)}%` : '—';
}

export default function Copilot() {
  const [profiles, setProfiles] = useState<AgentProfile[]>([]);
  const [profileId, setProfileId] = useState('__scope__');
  const [scope, setScope] = useState<'copilot' | 'modeling' | 'training'>('copilot');
  const [mCfg, setMCfg] = useState<ModelConfigData | null>(null);
  const [mgrOpen, setMgrOpen] = useState(false);
  const [scopeBusy, setScopeBusy] = useState(false);
  const [profErr, setProfErr] = useState('');
  const [profNotice, setProfNotice] = useState('');

  const [editOpen, setEditOpen] = useState(false);
  const [editId, setEditId] = useState('new');
  const [fName, setFName] = useState('');
  const [fKind, setFKind] = useState('api');
  const [fBaseUrl, setFBaseUrl] = useState('');
  const [fModel, setFModel] = useState('');
  const [fApiKey, setFApiKey] = useState('');
  const [fHeaders, setFHeaders] = useState('');
  const [saving, setSaving] = useState(false);

  const [testing, setTesting] = useState(false);
  const [testRes, setTestRes] = useState<AgentTestResult | null>(null);

  const [messages, setMessages] = useState<ChatMsg[]>(() => [{
    id: 0,
    role: 'assistant',
    time: Date.now(),
    text: '你好，我是 R2S2R Studio 平台 Agent。我可以直接调用平台工具帮你：\n• 自动建模 / 修改场景物体位置（例如「在场景左边再加一个蓝色方块」）\n• 读取并修改默认训练配置与策略参数（例如「把抓取高度降低 1cm」）\n• 启动 RSI 自进化训练、查询训练状态\n• 切换实时仿真画面（包括进化前后分屏对比）\n• 用最佳模型生成真机部署包、录入真机反馈并触发再进化\n\n先在左侧确认交互大模型配置与密钥，然后直接输入需求或点击上方快捷指令。',
  }]);
  const idRef = useRef(1);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [sessionId, setSessionId] = useState('');
  const [snapshot, setSnapshot] = useState<AgentChatSnapshot | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  const loadProfiles = useCallback(async (selectId?: string) => {
    try {
      const r = await listAgentProfiles();
      const items = r.items || [];
      setProfiles(items);
      setProfileId((prev) => {
        if (selectId) return selectId;
        if (prev === '__scope__' || (prev && items.some((p) => p.id === prev))) return prev;
        return '__scope__';
      });
    } catch (e: any) {
      setProfErr('加载模型配置失败：' + (e?.message || String(e)));
    }
  }, []);

  useEffect(() => { loadProfiles(); }, [loadProfiles]);

  const reloadModelCfg = useCallback(async () => {
    try {
      const r = await getModelConfig();
      if (r && r.config) {
        setMCfg(r.config);
        if (r.llm_profiles) setProfiles(r.llm_profiles);
      }
    } catch { /* ignore */ }
  }, []);

  useEffect(() => {
    reloadModelCfg();
    const onEvt = () => { reloadModelCfg(); };
    window.addEventListener(MODEL_CFG_EVENT, onEvt);
    return () => window.removeEventListener(MODEL_CFG_EVENT, onEvt);
  }, [reloadModelCfg]);

  const scopeDefaultPid = scope === 'modeling'
    ? (mCfg?.modeling.llm_profile_id || mCfg?.llm_scopes.modeling || '')
    : scope === 'training'
      ? (mCfg?.training.training_llm_profile_id || mCfg?.llm_scopes.training || '')
      : (mCfg?.llm_scopes.copilot || '');
  const effectiveProfileId = (profileId && profileId !== '__scope__') ? profileId : scopeDefaultPid;
  const scopeDefaultProfile = profiles.find((p) => p.id === scopeDefaultPid) || null;

  const pickScopeLlm = async (sc: string, pid: string) => {
    setScopeBusy(true); setProfErr(''); setProfNotice('');
    try {
      await updateModelConfig({ section: 'llm_scopes', patch: { [sc]: pid } });
      await reloadModelCfg();
      notifyModelConfigChanged();
      setProfNotice('作用域 LLM 已更新并保存（建模/训练内部 LLM 调用同步生效）');
    } catch (e: any) {
      setProfErr('更新作用域 LLM 失败：' + (e?.message || String(e)));
    } finally {
      setScopeBusy(false);
    }
  };

  useEffect(() => {
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, sending]);

  const selectedProfile = (profileId && profileId !== '__scope__') ? (profiles.find((p) => p.id === profileId) || null) : null;

  const openEdit = (p?: AgentProfile | null) => {
    setProfErr(''); setProfNotice('');
    if (p) {
      setEditId(p.id);
      setFName(p.name || '');
      setFKind(p.kind === 'local' ? 'local' : 'api');
      setFBaseUrl(p.base_url || '');
      setFModel(p.model || '');
      setFApiKey('');
      setFHeaders('');
    } else {
      setEditId('new');
      setFName('');
      setFKind('api');
      setFBaseUrl('');
      setFModel('');
      setFApiKey('');
      setFHeaders('');
    }
    setEditOpen(true);
  };

  const saveProfile = async () => {
    setProfErr(''); setProfNotice('');
    if (!fName.trim()) { setProfErr('请填写配置名称'); return; }
    if (!fBaseUrl.trim()) { setProfErr('请填写接口地址 base_url'); return; }
    if (!fModel.trim()) { setProfErr('请填写模型名 model'); return; }
    const payload: AgentProfileInput = { name: fName.trim(), kind: fKind, base_url: fBaseUrl.trim(), model: fModel.trim() };
    if (fApiKey.trim()) payload.api_key = fApiKey.trim();
    if (fHeaders.trim()) {
      let parsed: any;
      try {
        parsed = JSON.parse(fHeaders);
      } catch {
        setProfErr('自定义请求头不是合法 JSON，例如：{"X-Org": "lab"}');
        return;
      }
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setProfErr('自定义请求头必须是 JSON 对象，例如：{"X-Org": "lab"}');
        return;
      }
      payload.extra_headers = parsed;
    }
    setSaving(true);
    try {
      const r = editId === 'new'
        ? await createAgentProfile(payload)
        : await updateAgentProfile(editId, payload);
      const saved = r && r.profile;
      if (saved) {
        setProfileId(saved.id);
        setProfNotice(`配置已保存：${saved.name}（id: ${saved.id}）${payload.api_key ? '，密钥仅保存在后端内存' : ''}`);
      }
      await loadProfiles(saved ? saved.id : undefined);
      setEditOpen(false);
      setTestRes(null);
    } catch (e: any) {
      setProfErr('保存配置失败：' + (e?.message || String(e)));
    } finally {
      setSaving(false);
    }
  };

  const runTest = async () => {
    if (!effectiveProfileId) { setProfErr('请先选择一个模型配置'); return; }
    setProfErr(''); setProfNotice(''); setTesting(true); setTestRes(null);
    try {
      const r = await testAgent(effectiveProfileId);
      setTestRes(r || { ok: false, error: '后端未返回测试结果' });
    } catch (e: any) {
      setTestRes({ ok: false, error: e?.message || String(e) });
    } finally {
      setTesting(false);
    }
  };

  const sendMessage = async (preset?: string) => {
    const text = (preset !== undefined ? preset : input).trim();
    if (!text || sending) return;
    const uid = idRef.current++;
    setMessages((m) => [...m, { id: uid, role: 'user', text, time: Date.now() }]);
    if (preset === undefined) setInput('');
    setSending(true);
    try {
      const body: AgentChatRequest = { message: text, scope };
      if (profileId && profileId !== '__scope__') body.profile_id = profileId;
      if (sessionId) body.session_id = sessionId;
      const res = await chatAgent(body);
      if (res && res.session_id) setSessionId(res.session_id);
      if (res && res.snapshot) setSnapshot(res.snapshot);
      setMessages((m) => [...m, {
        id: idRef.current++,
        role: 'assistant',
        time: Date.now(),
        text: (res && res.reply) || '(模型未返回文本内容)',
        tools: res && Array.isArray(res.tool_calls) ? res.tool_calls : [],
        model: res ? `${res.profile_name || ''}${res.model_used && res.model_used !== 'm' ? `（${res.model_used}）` : ''}${res.fallback_from ? ' · 自动回退自 ' + res.fallback_from : ''}` : '',
      }]);
    } catch (e: any) {
      const em = e?.message || String(e);
      setMessages((m) => [...m, {
        id: idRef.current++,
        role: 'assistant',
        error: true,
        time: Date.now(),
        text: `调用 Agent 失败：${em}\n请检查所选模型配置的接口地址、模型名与 API Key（可先点击「测试模型连接」排查），或检查后端 Agent 服务是否正常。`,
      }]);
    } finally {
      setSending(false);
    }
  };

  const onInputKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      sendMessage();
    }
  };

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">Agent 助手 · 自然语言改模型与控实验</h2>
          <p className="page-desc">与平台 Agent 对话，用自然语言完成建模、改场景、改训练配置、启动 RSI 训练、切换实时画面、生成部署包和反馈再进化；每次回复都会展示 Agent 实际调用的平台工具与结果。</p>
        </div>
        {snapshot && <span className="badge badge-info">会话进行中</span>}
      </div>

      <div className="agent-layout">
        {/* 左栏：交互大模型配置 */}
        <div className="card">
          <div className="card-title">
            <span>交互大模型配置</span>
            {selectedProfile ? (
              <span className={`badge ${(selectedProfile.has_key || selectedProfile.kind === 'local' || selectedProfile.transport === 'ssh') ? 'badge-ok' : 'badge-warn'}`}>
                {selectedProfile.has_key ? '密钥在内存' : (selectedProfile.kind === 'local' || selectedProfile.transport === 'ssh' ? '本地/隧道免密钥' : '未设密钥')}
              </span>
            ) : (
              <span className="badge badge-info">跟随作用域默认</span>
            )}
          </div>

          {profErr && <div className="notice notice-err">{profErr}</div>}
          {profNotice && <div className="notice">{profNotice}</div>}

          <div style={{ border: '1px solid var(--border)', borderRadius: 10, padding: 10, background: 'var(--bg-soft)', marginBottom: 12 }}>
            <label className="field">
              <span className="field-label">对话作用域（不同环节可用不同 LLM 与专属指令上下文）</span>
              <select value={scope} onChange={(e) => {
                const sc = e.target.value as 'copilot' | 'modeling' | 'training';
                setScope(sc); setSessionId(''); setTestRes(null); setProfNotice('已切换对话作用域（已开启新会话上下文）');
              }}>
                <option value="copilot">copilot · 全局交互（全能助手）</option>
                <option value="modeling">modeling · 建模助手（专用建模模型与场景上下文）</option>
                <option value="training">training · 自适应训练顾问（专用训练模型与分层上下文）</option>
              </select>
            </label>
            <label className="field">
              <span className="field-label">全局交互 LLM（copilot 作用域）</span>
              <select disabled={scopeBusy} value={mCfg?.llm_scopes.copilot || ''} onChange={(e) => pickScopeLlm('copilot', e.target.value)}>
                {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
            <label className="field">
              <span className="field-label">建模 LLM（modeling 作用域 + 建模内部语义调用）</span>
              <select disabled={scopeBusy} value={mCfg?.modeling.llm_profile_id || ''} onChange={(e) => pickScopeLlm('modeling', e.target.value)}>
                {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
            <label className="field">
              <span className="field-label">训练 LLM（training 作用域 + 训练先验辅助调用）</span>
              <select disabled={scopeBusy} value={mCfg?.training.training_llm_profile_id || ''} onChange={(e) => pickScopeLlm('training', e.target.value)}>
                {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
          </div>

          <label className="field">
            <span className="field-label">本次对话 LLM 选择（默认跟随上方作用域配置，也可临时指定）</span>
            <select
              value={profileId}
              onChange={(e) => { setProfileId(e.target.value); setTestRes(null); setProfErr(''); setProfNotice(''); }}
            >
              <option value="__scope__">跟随当前作用域默认：{scopeDefaultProfile ? scopeDefaultProfile.name : scopeDefaultPid || '加载中…'}</option>
              {profiles.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} · [{p.kind === 'local' ? '本地/local' : '外部 API'}]
                </option>
              ))}
            </select>
          </label>

          {selectedProfile && (
            <div className="prof-info mb-12">
              <div className="small muted">接口地址 base_url</div>
              <div className="mono small" style={{ wordBreak: 'break-all' }}>{selectedProfile.base_url || '—'}</div>
              <div className="row mt-8" style={{ gap: 8 }}>
                <span className="badge">kind: {selectedProfile.kind}</span>
                <span className="badge">model: {selectedProfile.model}</span>
                {selectedProfile.has_headers && <span className="badge badge-info">已设自定义请求头</span>}
                {selectedProfile.builtin && <span className="badge">内置配置</span>}
                <span className={`badge ${selectedProfile.has_key ? 'badge-ok' : 'badge-warn'}`}>
                  {selectedProfile.has_key ? '密钥已在会话内存' : '未设密钥'}
                </span>
              </div>
            </div>
          )}

          <div className="row mb-12" style={{ gap: 8 }}>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => (editOpen ? setEditOpen(false) : openEdit(selectedProfile))}
            >{editOpen ? '收起编辑表单' : '编辑/新增配置'}</button>
            <button type="button" className="btn btn-sm" onClick={() => setMgrOpen(true)}>高级 LLM 管理</button>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={runTest}
              disabled={testing || !effectiveProfileId}
            >{testing ? (<><span className="spin" /> 测试中…</>) : '测试模型连接'}</button>
          </div>

          {testRes && (testRes.ok ? (
            <div className="result-box result-ok mb-12">
              <div style={{ fontWeight: 700 }}>
                ✓ 连接成功 · 延迟 {testRes.latency_ms ?? '—'} ms{testRes.model ? ` · 模型 ${testRes.model}` : ''}
              </div>
              {testRes.reply_preview && (
                <div className="small mt-8">模型回复预览：{testRes.reply_preview}</div>
              )}
            </div>
          ) : (
            <div className="result-box result-err mb-12">
              <div style={{ fontWeight: 700 }}>✗ 连接失败</div>
              <div className="small mt-8" style={{ wordBreak: 'break-word' }}>{testRes.error || '未知错误'}</div>
            </div>
          ))}

          {editOpen && (
            <div className="sub-card">
              <div className="small" style={{ fontWeight: 700, marginBottom: 10 }}>
                {editId === 'new' ? '新增模型配置' : `编辑配置：${editId}`}
              </div>
              <label className="field">
                <span className="field-label">配置名称 name</span>
                <input value={fName} onChange={(e) => setFName(e.target.value)} placeholder="例如：实验室本地 Qwen 端点" />
              </label>
              <label className="field">
                <span className="field-label">类型 kind</span>
                <select value={fKind} onChange={(e) => setFKind(e.target.value)}>
                  <option value="api">api · 外部 API</option>
                  <option value="local">local · 本地或服务器 OpenAI 兼容端点</option>
                </select>
              </label>
              <label className="field">
                <span className="field-label">接口地址 base_url</span>
                <input
                  value={fBaseUrl}
                  onChange={(e) => setFBaseUrl(e.target.value)}
                  placeholder="https://api.example.com/v1 或 http://服务器IP:8000/v1"
                />
              </label>
              <label className="field">
                <span className="field-label">模型名 model</span>
                <input value={fModel} onChange={(e) => setFModel(e.target.value)} placeholder="例如：deepseek-v4.1-flash 或 m" />
              </label>
              <label className="field">
                <span className="field-label">API Key（仅保存在后端内存，不落盘；留空则不修改已有密钥）</span>
                <input
                  type="password"
                  autoComplete="off"
                  value={fApiKey}
                  onChange={(e) => setFApiKey(e.target.value)}
                  placeholder="仅保存在后端内存，不落盘；留空则不修改已有密钥"
                />
              </label>
              <label className="field">
                <span className="field-label">自定义请求头 extra_headers（可选，JSON 对象文本）</span>
                <textarea
                  value={fHeaders}
                  onChange={(e) => setFHeaders(e.target.value)}
                  rows={3}
                  className="mono"
                  placeholder='{"X-Org": "lab"}'
                />
              </label>
              <div className="row">
                <button type="button" className="btn btn-primary btn-sm" onClick={saveProfile} disabled={saving}>
                  {saving ? '保存中…' : '保存配置'}
                </button>
                <button type="button" className="btn btn-sm" onClick={() => setEditOpen(false)}>取消</button>
              </div>
            </div>
          )}

          <div className="small muted mt-12">
            提示：API Key 与自定义请求头只保存在后端进程内存（重启后需重新设置），不会写入磁盘。选好配置并填写密钥后，可先点击「测试模型连接」确认连通性。
          </div>
        </div>

        {/* 右栏：对话 */}
        <div className="card chat-card">
          <div className="card-title">
            <span>与 Agent 对话控制平台</span>
            <span className="badge badge-info">
              作用域：{scope === 'modeling' ? '建模' : scope === 'training' ? '训练' : '全局'} · 使用：{(selectedProfile || scopeDefaultProfile)?.name || effectiveProfileId}
            </span>
          </div>

          <div className="quick-cmds">
            {QUICK_COMMANDS.map((cmd, i) => (
              <button
                key={i}
                type="button"
                className="btn btn-sm qcmd"
                onClick={() => sendMessage(cmd)}
                disabled={sending}
                title={cmd}
              >{i + 1}. {cmd}</button>
            ))}
          </div>

          <div className="chat-scroll" ref={listRef}>
            {messages.map((m) => (
              <div key={m.id} className={`msg ${m.role === 'user' ? 'msg-user' : 'msg-assistant'}`}>
                {m.role === 'assistant' && m.tools && m.tools.length > 0 && (
                  <details className="tool-box">
                    <summary>
                      平台工具调用记录（{m.tools.length} 项
                      {m.tools.every((t) => t.ok)
                        ? ' · 全部成功'
                        : ` · ${m.tools.filter((t) => t.ok).length}/${m.tools.length} 成功`}
                      ）— 点击展开 / 收起
                    </summary>
                    {m.tools.map((tc, i) => (
                      <div className="tool-item" key={i}>
                        <div className="row space-between" style={{ gap: 8 }}>
                          <span className="tool-name">
                            {TOOL_LABELS[tc.name] || tc.name}{' '}
                            <span className="mono small muted">{tc.name}</span>
                          </span>
                          <span className={`badge ${tc.ok ? 'badge-ok' : 'badge-err'}`}>
                            {tc.ok ? '✓ 成功' : '✗ 失败'}
                          </span>
                        </div>
                        <div className="tool-args">调用参数：{summarizeArgs(tc.args)}</div>
                        {tc.result_summary && <div className="small">执行结果：{tc.result_summary}</div>}
                      </div>
                    ))}
                  </details>
                )}
                <div className={`bubble ${m.error ? 'bubble-err' : ''}`}>{m.text}</div>
                {m.role === 'assistant' && (m.model || (m.tools && m.tools.length > 0)) && (
                  <div className="msg-meta">
                    {m.model ? `由 ${m.model} 生成` : ''}
                    {m.model && m.tools && m.tools.length ? ' · ' : ''}
                    {m.tools && m.tools.length ? `调用 ${m.tools.length} 个平台工具` : ''}
                  </div>
                )}
              </div>
            ))}
            {sending && (
              <div className="msg msg-assistant">
                <div className="bubble bubble-thinking">
                  <span className="spin" /> Agent 正在思考并调用平台工具，请稍候…
                </div>
              </div>
            )}
          </div>

          <div className="chat-input-row">
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onInputKeyDown}
              placeholder="用自然语言描述你的需求，例如：把抓取高度降低 1cm，其他不变，改好默认配置（Enter 发送，Shift+Enter 换行）"
              rows={2}
              disabled={sending}
            />
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => sendMessage()}
              disabled={sending || !input.trim()}
            >{sending ? '发送中…' : '发送'}</button>
          </div>

          <div className="chat-snap">
            <span>当前激活场景：<b className="mono">{snapshot?.active_twin || '—'}</b></span>
            <span>运行中训练任务：<b>{snapshot?.running_jobs ?? '—'}</b></span>
            <span>最佳验证成功率：<b className="text-ok">{pct(snapshot?.best_job_sr)}</b></span>
            <span>会话：<b className="mono">{sessionId || '—'}</b></span>
          </div>
        </div>
      </div>
      <LLMManagerModal open={mgrOpen} onClose={() => setMgrOpen(false)} profiles={profiles} onProfilesChanged={(items) => setProfiles(items)} />
    </div>
  );
}
