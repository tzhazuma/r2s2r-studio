import React from 'react';

export const PALETTE = ['#38bdf8', '#6366f1', '#10b981', '#f59e0b', '#ef4444', '#a855f7'];

export function BarCompare({
  groups,
  series,
  unit = '%',
  maxVal,
  colors = PALETTE,
}: {
  groups: { label: string; values: number[] }[];
  series: string[];
  unit?: string;
  maxVal?: number;
  colors?: string[];
}) {
  const m = maxVal ?? Math.max(1, ...groups.flatMap((g) => g.values.map((v) => v || 0))) * 1.12;
  return (
    <div className="bar-compare">
      <div className="legend-row">
        {series.map((s, i) => (
          <span className="legend-item" key={s}>
            <i style={{ background: colors[i % colors.length] }} /> {s}
          </span>
        ))}
      </div>
      {groups.map((g) => (
        <div className="bar-group" key={g.label}>
          <div className="bar-group-title">{g.label}</div>
          {g.values.map((v, i) => (
            <div className="bar-line" key={i}>
              <span className="bar-name">{series[i] || ''}</span>
              <div className="bar-track">
                <div
                  className="bar-fill"
                  style={{ width: `${Math.min(100, Math.max(0, ((v || 0) / m) * 100))}%`, background: colors[i % colors.length] }}
                />
              </div>
              <span className="bar-val">{v === undefined || v === null ? '—' : `${Number(v.toFixed(2))}${unit}`}</span>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

export function LineChart({
  xs,
  series,
  yLabel,
}: {
  xs: number[];
  series: { name: string; values: number[]; color: string }[];
  yLabel?: string;
}) {
  const w = 640, h = 240, pl = 46, pr = 16, pt = 20, pb = 38;
  const xMin = Math.min(...xs, 0), xMax = Math.max(...xs, 1);
  const yMax = 1;
  const sx = (x: number) => pl + ((x - xMin) / Math.max(1e-6, xMax - xMin)) * (w - pl - pr);
  const sy = (y: number) => pt + (1 - y / yMax) * (h - pt - pb);
  return (
    <div>
      <div className="legend-row">
        {series.map((s) => (
          <span className="legend-item" key={s.name}>
            <i style={{ background: s.color }} /> {s.name}
          </span>
        ))}
      </div>
      <svg viewBox={`0 0 ${w} ${h}`} className="line-chart-svg" role="img" aria-label={yLabel || '曲线图'}>
        {[0, 0.25, 0.5, 0.75, 1].map((t) => (
          <g key={t}>
            <line x1={pl} y1={sy(t)} x2={w - pr} y2={sy(t)} stroke="var(--border)" strokeDasharray="3 4" />
            <text x={pl - 8} y={sy(t) + 4} textAnchor="end" fontSize="11" fill="var(--muted)">
              {Math.round(t * 100)}%
            </text>
          </g>
        ))}
        {xs.map((x) => (
          <text key={x} x={sx(x)} y={h - 12} textAnchor="middle" fontSize="11" fill="var(--muted)">
            {x}s
          </text>
        ))}
        {series.map((s) => {
          const pts = xs.map((x, i) => `${sx(x)},${sy(s.values[i] ?? 0)}`).join(' ');
          return (
            <g key={s.name}>
              <polyline points={pts} fill="none" stroke={s.color} strokeWidth="2.8" strokeLinejoin="round" />
              {xs.map((x, i) => (
                <circle key={x} cx={sx(x)} cy={sy(s.values[i] ?? 0)} r="3.5" fill={s.color}>
                  <title>{`${s.name} @ ${x}s: ${((s.values[i] ?? 0) * 100).toFixed(1)}%`}</title>
                </circle>
              ))}
            </g>
          );
        })}
      </svg>
    </div>
  );
}
