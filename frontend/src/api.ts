export async function api<T = any>(path: string, opts: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...(opts.headers as Record<string, string> || {}) };
  if (opts.body && typeof opts.body === 'string' && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  const r = await fetch(path, { ...opts, headers });
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try {
      const j = await r.json();
      msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail || j);
    } catch {
      msg += ': ' + (await r.text().catch(() => '')).slice(0, 200);
    }
    throw new Error(msg);
  }
  return r.json();
}

export const apiGet = <T = any>(p: string) => api<T>(p);
export const apiPost = <T = any>(p: string, body: unknown) => api<T>(p, { method: 'POST', body: JSON.stringify(body) });
export const apiPut = <T = any>(p: string, body: unknown) => api<T>(p, { method: 'PUT', body: JSON.stringify(body) });
export const apiDel = <T = any>(p: string) => api<T>(p, { method: 'DELETE' });

export function wsUrl(path: string): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}${path}`;
}

export function fmtTime(t?: number | null): string {
  if (!t) return '—';
  return new Date(t * 1000).toLocaleTimeString('zh-CN', { hour12: false });
}

export function statusLabel(s: string): string {
  return ({ queued: '排队中', running: '运行中', success: '成功', failed: '失败', cancelled: '已取消', timeout: '超时' } as Record<string, string>)[s] || s;
}
