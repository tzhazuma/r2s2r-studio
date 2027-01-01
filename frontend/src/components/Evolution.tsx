import React, { useEffect, useState } from 'react';
import { apiGet, apiPost } from '../api';
import { BarCompare, LineChart, PALETTE } from './Charts';

export default function Evolution() {
  const [data, setData] = useState<any>(null);
  const [delay, setDelay] = useState(0.8);
  const [fric, setFric] = useState(1.0);
  const [foresight, setForesight] = useState(true);
  const [contract, setContract] = useState(true);
  const [lat, setLat] = useState<any>(null);

  useEffect(() => {
    apiGet('/api/evolution/summary').then(setData).catch(() => {});
  }, []);

  useEffect(() => {
    const t = setTimeout(() => {
      apiPost('/api/latency/simulate', { delay_s: delay, friction_scale: fric, use_foresight: foresight, use_contract: contract }).then(setLat).catch(() => {});
    }, 120);
    return () => clearTimeout(t);
  }, [delay, fric, foresight, contract]);

  const polNames: Record<string, string> = {
    F_freeze: '冻结等待', F_continue: '盲继续', C_stale_chunk: '旧观测动作块', C_foresight_chunk: '数字孪生前推块',
  };

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">RSI 自进化与因果机制看板</h2>
          <p className="page-desc">展示项目已验证的多基座进化、跨家族规则契约零重搜迁移与反事实因果敏感度真实结果，并提供实测数据驱动的延迟/摩擦交互预览。</p>
        </div>
      </div>

      {data?.rule_transfer && (
        <div className="grid-4 mb-16">
          <div className="card"><div className="kpi-label">非退化跨家族测试格</div><div className="kpi-value">{data.rule_transfer.n_cells}</div><div className="kpi-sub">跨 5 个模型规格（Llama/Qwen/Gemma）</div></div>
          <div className="card"><div className="kpi-label">累计净胜题数</div><div className="kpi-value text-ok">{data.rule_transfer.total_w}</div><div className="kpi-sub">规则契约后处理带来的逐题净胜</div></div>
          <div className="card"><div className="kpi-label">累计改错（净负）题数</div><div className="kpi-value text-ok">{data.rule_transfer.total_l}</div><div className="kpi-sub">下降格数 {data.rule_transfer.n_down}（零损伤护盾）</div></div>
          <div className="card"><div className="kpi-label">严格提升 / 持平格数</div><div className="kpi-value">{data.rule_transfer.n_strict_up} / {data.rule_transfer.n_tie}</div><div className="kpi-sub">判据仅由纯模型 ≥5% 预先定义</div></div>
        </div>
      )}

      <div className="grid-2 mb-16">
        <div className="card">
          <h3 className="card-title">多基座 SFT0 → CorrSFT 在 Exam A 的变化</h3>
          <BarCompare
            groups={(data?.backbones || []).map((b: any) => ({ label: b.name, values: [b.sft0[0], b.corr[0]] }))}
            series={['SFT0 基线', 'CorrSFT 纠错后']} unit="%" colors={['#94a3b8', '#ef4444']} maxVal={110}
          />
        </div>
        <div className="card">
          <h3 className="card-title">多基座新技能习得 Exam C（SFT0 全为 0%）</h3>
          <BarCompare
            groups={(data?.backbones || []).map((b: any) => ({ label: b.name, values: [b.corr[2], b.dpo_nll[2]] }))}
            series={['CorrSFT C', 'DPO+NLL C']} unit="%" colors={['#38bdf8', '#f59e0b']} maxVal={90}
          />
        </div>
      </div>

      <div className="card mb-16">
        <h3 className="card-title">反事实最小对因果敏感度：语言方向通路 vs 场景位置通路</h3>
        <BarCompare
          groups={(data?.counterfactual || []).map((c: any) => ({ label: c.name, values: [c.dir_sens, c.pos_sens] }))}
          series={['方向词翻转敏感度', '位置→取臂翻转敏感度']} unit="%" colors={['#38bdf8', '#10b981']} maxVal={112}
        />
      </div>

      <div className="card">
        <h3 className="card-title">抗延迟与摩擦失配交互预览（基于真实 128 种子曲线插值）</h3>
        <div className="form-grid">
          <label className="field"><span className="field-label">端到端推理延迟 delay = {delay.toFixed(2)} s</span>
            <input type="range" min={0} max={1.2} step={0.04} value={delay} onChange={(e) => setDelay(Number(e.target.value))} /></label>
          <label className="field"><span className="field-label">环境摩擦缩放系数 friction = {fric.toFixed(2)}×（1.0=标定匹配）</span>
            <input type="range" min={0.4} max={1.2} step={0.05} value={fric} onChange={(e) => setFric(Number(e.target.value))} /></label>
        </div>
        <label className="check-row"><input type="checkbox" checked={foresight} onChange={(e) => setForesight(e.target.checked)} /> 启用数字孪生观测前推动作块</label>
        <label className="check-row"><input type="checkbox" checked={contract} onChange={(e) => setContract(e.target.checked)} /> 启用力安全壳与契约保护</label>
        {lat && (
          <div className="grid-2 mt-12">
            <div>
              <div className="small muted mb-12">所选延迟 {delay.toFixed(2)}s 下四种策略成功率预览：</div>
              <BarCompare
                groups={Object.entries(lat.selected || {}).map(([k, v]: [string, any]) => ({ label: polNames[k] || k, values: [v.sr * 100] }))}
                series={['任务成功率 SR']} unit="%" colors={['#38bdf8']} maxVal={105}
              />
            </div>
            <div>
              <LineChart
                xs={lat.delays || []}
                series={Object.keys(polNames).map((k, i) => ({
                  name: polNames[k], color: PALETTE[i], values: (lat.curves?.[k] || []).map((x: any) => x.sr || 0),
                }))}
              />
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
