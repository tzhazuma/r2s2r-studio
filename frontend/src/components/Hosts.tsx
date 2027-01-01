import React, { useEffect, useState } from 'react';
import { apiDel, apiGet, apiPost, apiPut } from '../api';
import type { HostItem, ProbeResult } from '../types';

interface FormState {
  name: string; host: string; port: number; username: string;
  auth_type: 'agent' | 'key' | 'password'; key_path: string; fallback_ids: string[]; note: string;
  connect_timeout_s: number; password: string;
}

const emptyForm = (firstHost: string): FormState => ({
  name: '', host: '', port: 22, username: '', auth_type: 'key', key_path: '~/.ssh/id_ed25519',
  fallback_ids: firstHost ? [firstHost] : [], note: '', connect_timeout_s: 8, password: '',
});

export default function Hosts() {
  const [hosts, setHosts] = useState<HostItem[]>([]);
  const [probes, setProbes] = useState<Record<string, ProbeResult>>({});
  const [modalOpen, setModalOpen] = useState(false);
  const [editId, setEditId] = useState<string | null>(null);
  const [form, setForm] = useState<FormState>(emptyForm('srv148'));
  const [showPw, setShowPw] = useState(false);
  const [msg, setMsg] = useState('');
  const [busyTest, setBusyTest] = useState<string | null>(null);

  const load = () => apiGet<HostItem[]>('/api/hosts').then(setHosts).catch((e) => setMsg(e.message));
  useEffect(() => { load(); }, []);

  const openNew = () => {
    const fb = hosts.find((h) => h.id === 'srv148')?.id || hosts[0]?.id || '';
    setForm({ ...emptyForm(fb), fallback_ids: fb ? [fb] : [] });
    setEditId(null); setModalOpen(true);
  };
  const openEdit = (h: HostItem) => {
    setForm({ name: h.name, host: h.host, port: h.port, username: h.username, auth_type: h.auth_type, key_path: h.key_path,
              fallback_ids: h.fallback_ids, note: h.note, connect_timeout_s: h.connect_timeout_s, password: '' });
    setEditId(h.id); setModalOpen(true);
  };

  const save = async () => {
    try {
      const payload: any = { ...form };
      if (!payload.password) delete payload.password;
      if (editId) await apiPut(`/api/hosts/${editId}`, payload);
      else await apiPost('/api/hosts', payload);
      setModalOpen(false); setMsg('已保存主机配置（密码仅保存在服务端内存中，不会写入磁盘）'); load();
    } catch (e: any) { setMsg('保存失败：' + e.message); }
  };

  const testOne = async (id: string) => {
    setBusyTest(id);
    try {
      const p = await apiPost<ProbeResult>(`/api/hosts/${id}/test`, {});
      setProbes((prev) => ({ ...prev, [id]: p }));
    } catch (e: any) {
      setProbes((prev) => ({ ...prev, [id]: { ok: false, host_id: id, error: e.message } }));
    } finally { setBusyTest(null); }
  };

  const remove = async (h: HostItem) => {
    await apiDel(`/api/hosts/${h.id}`);
    load();
  };

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">SSH 主机与故障回退管理</h2>
          <p className="page-desc">配置远程主机连接参数、会话密码（不落盘）与备用节点。当主目标（如 149）SSH 握手或连接超时时，下发任务可自动回退到备用节点（如 148）。</p>
        </div>
        <div className="row">
          <button className="btn" onClick={() => { hosts.forEach((h) => testOne(h.id)); }}>测试全部连接</button>
          <button className="btn btn-primary" onClick={openNew}>+ 新增 SSH 主机</button>
        </div>
      </div>

      {msg && <div className="notice">{msg} <button className="btn btn-ghost btn-sm" onClick={() => setMsg('')}>×</button></div>}

      <div className="notice">
        <b>安全说明：</b>密码输入框留空表示不修改原会话密码；密码只保存在后端进程内存中，<b>绝不写入</b>配置文件或日志。非敏感配置（地址、端口、用户名、密钥路径、回退列表）保存在运行时数据目录。
      </div>

      <div className="grid-2">
        {hosts.map((h) => {
          const p = probes[h.id];
          return (
            <div className="card" key={h.id}>
              <div className="card-title">
                <span>{h.name}</span>
                <div className="row">
                  {h.has_session_password && <span className="badge badge-info">会话密码已加载</span>}
                  {h.fallback_ids.length > 0 && <span className="badge badge-warn">回退 → {h.fallback_ids.join(', ')}</span>}
                </div>
              </div>
              <div className="pre-code mb-12">{h.username}@{h.host}:{h.port} · 认证方式 {h.auth_type}{h.key_path ? ` · 密钥 ${h.key_path}` : ''}</div>
              {h.note && <div className="small muted mb-12">{h.note}</div>}
              {p && (
                <div className={`notice ${p.ok ? '' : 'notice-err'}`}>
                  {p.ok ? (
                    <>
                      连接成功（{p.latency_ms} ms）· 主机名 {p.hostname || '—'}<br />
                      GPU：{(p.gpus || []).map((g) => `GPU${g.index} 余${(g.free_mib/1024).toFixed(1)}GB`).join(' · ') || '无 NVIDIA GPU'}<br />
                      内存可用 {((p.mem_avail_mb || 0) / 1024).toFixed(1)} GB · 工作盘剩余 {((p.disk_free_mb || 0) / 1024).toFixed(1)} GB
                    </>
                  ) : `连接失败：${p.error}`}
                </div>
              )}
              <div className="row">
                <button className="btn btn-sm btn-primary" onClick={() => testOne(h.id)} disabled={busyTest === h.id}>{busyTest === h.id ? '连接中...' : '测试连接'}</button>
                <button className="btn btn-sm" onClick={() => openEdit(h)}>编辑 / 填密码</button>
                {h.has_session_password && <button className="btn btn-sm btn-ghost" onClick={() => apiPost(`/api/hosts/${h.id}/clear-password`, {}).then(load)}>清除内存密码</button>}
                <button className="btn btn-sm btn-danger" onClick={() => remove(h)}>删除</button>
              </div>
            </div>
          );
        })}
      </div>

      {modalOpen && (
        <div className="modal-backdrop" onClick={() => setModalOpen(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <h3 className="card-title">{editId ? '编辑主机配置' : '新增 SSH 主机'}</h3>
            <div className="form-grid">
              <label className="field"><span className="field-label">显示名称</span>
                <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="例如 5090-148" /></label>
              <label className="field"><span className="field-label">主机地址 / IP / 域名</span>
                <input value={form.host} onChange={(e) => setForm({ ...form, host: e.target.value })} placeholder="10.19.138.148" /></label>
              <label className="field"><span className="field-label">SSH 端口</span>
                <input type="number" value={form.port} onChange={(e) => setForm({ ...form, port: Number(e.target.value) })} /></label>
              <label className="field"><span className="field-label">用户名</span>
                <input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} /></label>
              <label className="field"><span className="field-label">认证方式</span>
                <select value={form.auth_type} onChange={(e) => setForm({ ...form, auth_type: e.target.value as any })}>
                  <option value="key">私钥文件</option>
                  <option value="password">密码（仅会话内存）</option>
                  <option value="agent">SSH Agent / 本机默认密钥</option>
                </select></label>
              <label className="field"><span className="field-label">连接超时（秒）</span>
                <input type="number" value={form.connect_timeout_s} onChange={(e) => setForm({ ...form, connect_timeout_s: Number(e.target.value) })} /></label>
            </div>
            {form.auth_type === 'key' && (
              <label className="field"><span className="field-label">私钥路径（相对于运行 App 后端的机器）</span>
                <input value={form.key_path} onChange={(e) => setForm({ ...form, key_path: e.target.value })} /></label>
            )}
            <label className="field">
              <span className="field-label">{form.auth_type === 'key' ? '私钥口令 passphrase（可选，仅内存）' : '登录密码（仅内存保存，留空不修改）'}</span>
              <div className="row" style={{ flexWrap: 'nowrap' }}>
                <input type={showPw ? 'text' : 'password'} value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} placeholder="••••••••" />
                <button className="btn btn-sm" type="button" onClick={() => setShowPw(!showPw)}>{showPw ? '隐藏' : '显示'}</button>
              </div>
            </label>
            <div className="field-label mb-12">备用回退节点（按顺序尝试，可多选）</div>
            <div className="row mb-12">
              {hosts.filter((h) => h.id !== editId).map((h) => (
                <label className="check-row" style={{ margin: 0 }} key={h.id}>
                  <input type="checkbox" checked={form.fallback_ids.includes(h.id)}
                    onChange={(e) => setForm({ ...form, fallback_ids: e.target.checked ? [...form.fallback_ids, h.id] : form.fallback_ids.filter((x) => x !== h.id) })} />
                  {h.name}
                </label>
              ))}
            </div>
            <label className="field"><span className="field-label">备注</span>
              <input value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></label>
            <div className="row space-between mt-16">
              <span className="small muted">ID: {editId || '自动生成'}</span>
              <div className="row">
                <button className="btn" onClick={() => setModalOpen(false)}>取消</button>
                <button className="btn btn-primary" onClick={save} disabled={!form.name || !form.host || !form.username}>保存配置</button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
