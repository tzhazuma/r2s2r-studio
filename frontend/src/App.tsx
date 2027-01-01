import React, { useEffect, useState } from 'react';
import { apiGet } from './api';
import Overview from './components/Overview';
import Hosts from './components/Hosts';
import Bench from './components/Bench';
import PlannerLab from './components/PlannerLab';
import Evolution from './components/Evolution';
import Jobs from './components/Jobs';
import TwinStudio from './components/TwinStudio';
import EvolveStudio from './components/EvolveStudio';
import Copilot from './components/Copilot';
import DeployCenter from './components/DeployCenter';

const NAV = [
  { id: 'overview', label: '总览看板', short: '总览', icon: '◈' },
  { id: 'twin', label: '建模工坊', short: '建模', icon: '⬡' },
  { id: 'evolve-studio', label: '自进化仿真', short: '仿真', icon: '◎' },
  { id: 'copilot', label: 'Agent 助手', short: '助手', icon: '✦' },
  { id: 'deploy', label: '真机部署', short: '部署', icon: '⇄' },
  { id: 'hosts', label: 'SSH 主机与回退', short: '主机', icon: '▣' },
  { id: 'bench', label: '推理基准优化', short: '基准', icon: '⚡' },
  { id: 'planner', label: '规则契约工作台', short: '规划', icon: '✦' },
  { id: 'evolution', label: 'RSI 自进化看板', short: '进化', icon: '◎' },
  { id: 'jobs', label: '任务中心', short: '任务', icon: '≡' },
];

export default function App() {
  const [tab, setTab] = useState(() => {
    const h = window.location.hash.replace('#', '');
    return NAV.some((n) => n.id === h) ? h : 'overview';
  });
  const [theme, setTheme] = useState(() => localStorage.getItem('r2s2r-theme') || 'dark');
  const [online, setOnline] = useState<boolean | null>(null);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('r2s2r-theme', theme);
  }, [theme]);

  useEffect(() => {
    const onHash = () => {
      const h = window.location.hash.replace('#', '');
      if (NAV.some((n) => n.id === h)) setTab(h);
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  useEffect(() => {
    const check = () => apiGet('/api/health').then(() => setOnline(true)).catch(() => setOnline(false));
    check();
    const t = setInterval(check, 12000);
    return () => clearInterval(t);
  }, []);

  const go = (id: string) => {
    setTab(id);
    window.location.hash = id;
  };

  const curNav = NAV.find((n) => n.id === tab) || NAV[0];

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <img className="brand-logo" src="/icon.svg" alt="R2S2R" />
          <div>
            <div className="brand-title">R2S2R Studio</div>
            <div className="brand-sub">Real2Sim2Real 实验工作台</div>
          </div>
        </div>
        <nav className="nav-list">
          {NAV.map((n) => (
            <button key={n.id} className={`nav-item ${tab === n.id ? 'active' : ''}`} onClick={() => go(n.id)} title={n.label}>
              <span className="nav-icon">{n.icon}</span><span className="nav-label">{n.label}</span>
            </button>
          ))}
        </nav>
        <div className="sidebar-foot">
          多平台 Web / PWA<br />支持 Windows · macOS · Linux · Android · iOS<br />v1.0.0
        </div>
      </aside>

      <div className="main">
        <div className="mobile-topbar">
          <div className="row" style={{ gap: 8, flexWrap: 'nowrap' }}>
            <img src="/icon.svg" width="26" height="26" alt="" />
            <b>R2S2R Studio</b>
          </div>
          <button className="btn btn-sm" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? '浅色' : '深色'}</button>
        </div>

        <header className="topbar">
          <div className="topbar-title">{curNav.label}</div>
          <div className="topbar-right">
            <span className={`badge ${online ? 'badge-ok' : 'badge-err'}`}>{online === null ? '检测后端...' : online ? '后端 API 在线' : '后端 API 离线'}</span>
            <button className="btn btn-sm" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? '☀ 浅色模式' : '☾ 深色模式'}</button>
          </div>
        </header>

        <main className="content">
          {tab === 'overview' && <Overview onNavigate={go} />}
          {tab === 'twin' && <TwinStudio onNavigate={go} />}
          {tab === 'evolve-studio' && <EvolveStudio onNavigate={go} />}
          {tab === 'copilot' && <Copilot />}
          {tab === 'deploy' && <DeployCenter onNavigate={go} />}
          {tab === 'hosts' && <Hosts />}
          {tab === 'bench' && <Bench />}
          {tab === 'planner' && <PlannerLab />}
          {tab === 'evolution' && <Evolution />}
          {tab === 'jobs' && <Jobs />}
        </main>
      </div>

      <nav className="bottom-tabs">
        {NAV.map((n) => (
          <button key={n.id} className={`btab ${tab === n.id ? 'active' : ''}`} onClick={() => go(n.id)}>
            <span className="btab-ico">{n.icon}</span>{n.short}
          </button>
        ))}
      </nav>
    </div>
  );
}
