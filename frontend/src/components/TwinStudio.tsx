import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  assetUrl, createTwinProject, fmtDateTime, getTwinProject, listTwinProjects,
  selectTwinProject, updateTwinObjects,
} from '../platformApi';
import type { AgentProfile, TwinObject, TwinObjectsPatch, TwinProject } from '../platformApi';
import { getModelConfig, updateModelConfig } from '../platformApi';
import { LLMManagerModal, MODEL_CFG_EVENT, ScopedCopilotCard, notifyModelConfigChanged } from './ModelConfigShared';

const num = (s: string, fb: number) => {
  const v = Number(s);
  return Number.isFinite(v) ? v : fb;
};
const round3 = (v: number) => String(Math.round((Number(v) || 0) * 1000) / 1000);
const clampPct = (p?: number) => {
  const n = Number(p);
  return Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0;
};
const fmtSize = (b: number) => (b >= 1024 * 1024 ? `${(b / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
const statusText = (s?: string) => ({ running: '建模中', done: '已完成', failed: '失败' } as Record<string, string>)[s || ''] || s || '未知';
const statusBadge = (s?: string) => ({ running: 'badge-info', done: 'badge-ok', failed: 'badge-err' } as Record<string, string>)[s || ''] || '';
const rgbaCss = (rgba?: number[]) => {
  if (!Array.isArray(rgba) || rgba.length < 3) return '#94a3b8';
  const k = Math.max(rgba[0], rgba[1], rgba[2]) > 1.5 ? 1 : 255;
  return `rgba(${Math.round(rgba[0] * k)},${Math.round(rgba[1] * k)},${Math.round(rgba[2] * k)},${rgba.length >= 4 ? rgba[3] : 1})`;
};
const fmtSize3 = (size?: number[]) => (Array.isArray(size) && size.length >= 3
  ? `${size.slice(0, 3).map((v) => (Number(v) || 0).toFixed(2)).join(' × ')} m`
  : '—');

const ADD_COLORS: Array<{ key: string; label: string; rgba: [number, number, number, number] }> = [
  { key: 'blue', label: '蓝色', rgba: [0.15, 0.4, 0.9, 1] },
  { key: 'yellow', label: '黄色', rgba: [0.95, 0.8, 0.15, 1] },
  { key: 'red', label: '红色', rgba: [0.9, 0.22, 0.2, 1] },
  { key: 'green', label: '绿色', rgba: [0.18, 0.75, 0.35, 1] },
  { key: 'purple', label: '紫色', rgba: [0.55, 0.32, 0.85, 1] },
  { key: 'orange', label: '橙色', rgba: [0.95, 0.52, 0.15, 1] },
  { key: 'white', label: '白色', rgba: [0.92, 0.93, 0.95, 1] },
];

/* ======================= 原生 Canvas 3D 交互查看器 ======================= */

type V3 = [number, number, number];
const v3sub = (a: V3, b: V3): V3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const v3dot = (a: V3, b: V3): number => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const v3cross = (a: V3, b: V3): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const v3norm = (a: V3): V3 => {
  const l = Math.hypot(a[0], a[1], a[2]) || 1;
  return [a[0] / l, a[1] / l, a[2] / l];
};
const asV3 = (v: any, fb: V3): V3 => (Array.isArray(v) && v.length >= 3 && v.slice(0, 3).every((x: any) => typeof x === 'number' && isFinite(x))
  ? [Number(v[0]), Number(v[1]), Number(v[2])]
  : fb);

function shadeColor(rgba: number[] | undefined, shade: number): string {
  const arr = Array.isArray(rgba) && rgba.length >= 3 ? rgba : [150, 170, 200, 1];
  const k = Math.max(arr[0], arr[1], arr[2]) > 1.5 ? 1 / 255 : 1;
  const a = arr.length >= 4 && isFinite(arr[3]) ? arr[3] : 1;
  const r = Math.max(0, Math.min(255, Math.round(arr[0] * k * shade)));
  const g = Math.max(0, Math.min(255, Math.round(arr[1] * k * shade)));
  const b = Math.max(0, Math.min(255, Math.round(arr[2] * k * shade)));
  return `rgba(${r},${g},${b},${Math.max(0.3, Math.min(1, a))})`;
}

interface P2 { x: number; y: number; z: number; }
interface Cam3D { pos: V3; right: V3; up: V3; fwd: V3; focal: number; cx: number; cy: number; }
interface DrawItem {
  depth: number;
  kind: 'poly' | 'line';
  pts?: P2[];
  fill?: string;
  stroke?: string;
  a?: P2;
  b?: P2;
  color?: string;
  width?: number;
}

function projectP(p: V3, cam: Cam3D): P2 {
  const v = v3sub(p, cam.pos);
  const xc = v3dot(v, cam.right);
  const yc = v3dot(v, cam.up);
  const zc = v3dot(v, cam.fwd);
  const safe = Math.max(0.05, zc);
  return { x: cam.cx + (cam.focal * xc) / safe, y: cam.cy - (cam.focal * yc) / safe, z: zc };
}

function drawTwin3D(ctx: CanvasRenderingContext2D, W: number, H: number, project: TwinProject, yaw: number, pitch: number, dist: number) {
  ctx.clearRect(0, 0, W, H);
  const bg = ctx.createLinearGradient(0, 0, 0, H);
  bg.addColorStop(0, '#0d1830');
  bg.addColorStop(1, '#070d1a');
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);

  const target: V3 = [0, 0, 0.1];
  const camPos: V3 = [
    target[0] + dist * Math.cos(pitch) * Math.sin(yaw),
    target[1] - dist * Math.cos(pitch) * Math.cos(yaw),
    target[2] + dist * Math.sin(pitch),
  ];
  const fwd = v3norm(v3sub(target, camPos));
  const right = v3norm(v3cross(fwd, [0, 0, 1]));
  const up = v3cross(right, fwd);
  const focal = Math.min(W * 0.95, H * 1.85);
  const cam: Cam3D = { pos: camPos, right, up, fwd, focal, cx: W / 2, cy: H * 0.57 };

  const ts = Array.isArray(project.table_size) && project.table_size.length >= 2 ? project.table_size : [0.9, 0.7];
  const tw = Math.max(0.3, Number(ts[0]) || 0.9);
  const td = Math.max(0.3, Number(ts[1]) || 0.7);

  // 桌面平面
  const floorCorners: V3[] = [[-tw / 2, -td / 2, 0], [tw / 2, -td / 2, 0], [tw / 2, td / 2, 0], [-tw / 2, td / 2, 0]];
  const floorPts = floorCorners.map((p) => projectP(p, cam));
  ctx.beginPath();
  floorPts.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
  ctx.closePath();
  ctx.fillStyle = 'rgba(26, 43, 76, 0.92)';
  ctx.fill();
  ctx.strokeStyle = 'rgba(96, 145, 210, 0.65)';
  ctx.lineWidth = 1.2;
  ctx.stroke();

  // 桌面网格（每 10cm）
  ctx.strokeStyle = 'rgba(96, 145, 210, 0.26)';
  ctx.lineWidth = 1;
  const step = 0.1;
  for (let x = -Math.floor(tw / 2 / step) * step; x <= tw / 2 + 1e-6; x += step) {
    const a = projectP([x, -td / 2, 0], cam);
    const b = projectP([x, td / 2, 0], cam);
    if (a.z <= 0.06 || b.z <= 0.06) continue;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
  }
  for (let y = -Math.floor(td / 2 / step) * step; y <= td / 2 + 1e-6; y += step) {
    const a = projectP([-tw / 2, y, 0], cam);
    const b = projectP([tw / 2, y, 0], cam);
    if (a.z <= 0.06 || b.z <= 0.06) continue;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
  }
  // 坐标轴标注
  const xl = projectP([tw / 2 + 0.06, 0, 0], cam);
  const yl = projectP([0, td / 2 + 0.06, 0], cam);
  ctx.fillStyle = 'rgba(147, 180, 220, 0.85)';
  ctx.font = '11px ui-monospace, Menlo, Consolas, monospace';
  if (xl.z > 0.06) ctx.fillText('X+', xl.x, xl.y);
  if (yl.z > 0.06) ctx.fillText('Y+', yl.x, yl.y);

  const items: DrawItem[] = [];
  const pushBox = (center: V3, size: V3, rgba: number[], stroke = 'rgba(6, 12, 24, 0.7)') => {
    const [px, py, pz] = center;
    const hx = Math.max(0.002, size[0] / 2), hy = Math.max(0.002, size[1] / 2), hz = Math.max(0.002, size[2] / 2);
    const v: V3[] = [
      [px - hx, py - hy, pz - hz], [px + hx, py - hy, pz - hz], [px + hx, py + hy, pz - hz], [px - hx, py + hy, pz - hz],
      [px - hx, py - hy, pz + hz], [px + hx, py - hy, pz + hz], [px + hx, py + hy, pz + hz], [px - hx, py + hy, pz + hz],
    ];
    const faces: Array<{ idx: number[]; shade: number }> = [
      { idx: [4, 5, 6, 7], shade: 1.0 },
      { idx: [0, 1, 5, 4], shade: 0.8 },
      { idx: [1, 2, 6, 5], shade: 0.68 },
      { idx: [2, 3, 7, 6], shade: 0.8 },
      { idx: [3, 0, 4, 7], shade: 0.68 },
      { idx: [0, 3, 2, 1], shade: 0.45 },
    ];
    faces.forEach((f) => {
      const pts = f.idx.map((i) => projectP(v[i], cam));
      if (pts.some((p) => p.z <= 0.06)) return;
      const depth = (pts[0].z + pts[1].z + pts[2].z + pts[3].z) / 4;
      items.push({ kind: 'poly', depth, pts, fill: shadeColor(rgba, f.shade), stroke });
    });
  };
  const pushLine = (a: V3, b: V3, color: string, width: number) => {
    const pa = projectP(a, cam);
    const pb = projectP(b, cam);
    if (pa.z <= 0.06 || pb.z <= 0.06) return;
    const dep = (pa.z + pb.z) / 2;
    items.push({ kind: 'line', depth: dep, a: pa, b: pb, color, width: Math.max(2, Math.min(8, width * (1.5 / Math.max(0.8, dep)))) });
  };

  // 检出物体：每个长方体 6 面按深度 painter's algorithm 排序绘制
  (project.objects || []).forEach((o) => {
    const pos = asV3(o.pos, [0, 0, 0.02]);
    const size = asV3(o.size, [0.04, 0.04, 0.04]);
    pushBox(pos, size, Array.isArray(o.rgba) ? o.rgba : [200, 200, 200, 1]);
  });

  // 左右机械臂简化示意：底座柱 + 向上连杆
  const bases = project.bases || {};
  const baseColors: Record<string, number[]> = { baseL: [56, 150, 240, 1], baseR: [245, 158, 11, 1] };
  Object.keys(bases).forEach((key) => {
    const arr = (bases as any)[key];
    if (!Array.isArray(arr) || arr.length < 3) return;
    const bp = asV3(arr, [0, 0, 0]);
    const rgba = baseColors[key] || [120, 140, 180, 1];
    const inward = bp[0] < 0 ? 1 : -1;
    pushBox([bp[0], bp[1], 0.03], [0.09, 0.09, 0.06], [90, 110, 145, 1]);
    pushBox([bp[0], bp[1], 0.25], [0.06, 0.06, 0.44], rgba);
    pushLine([bp[0], bp[1], 0.47], [bp[0] + inward * 0.16, bp[1], 0.6], shadeColor(rgba, 1), 5);
    pushLine([bp[0] + inward * 0.16, bp[1], 0.6], [bp[0] + inward * 0.3, bp[1], 0.42], shadeColor(rgba, 0.9), 4);
  });

  items.sort((a, b) => b.depth - a.depth);
  items.forEach((it) => {
    if (it.kind === 'poly' && it.pts) {
      ctx.beginPath();
      it.pts.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
      ctx.closePath();
      ctx.fillStyle = it.fill || '#888';
      ctx.fill();
      if (it.stroke) {
        ctx.strokeStyle = it.stroke;
        ctx.lineWidth = 1;
        ctx.stroke();
      }
    } else if (it.kind === 'line' && it.a && it.b) {
      ctx.beginPath();
      ctx.moveTo(it.a.x, it.a.y);
      ctx.lineTo(it.b.x, it.b.y);
      ctx.strokeStyle = it.color || '#fff';
      ctx.lineWidth = it.width || 3;
      ctx.lineCap = 'round';
      ctx.stroke();
    }
  });
}

function TwinCanvas3D({ project }: { project: TwinProject }) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [yaw, setYaw] = useState(0.7);
  const [pitch, setPitch] = useState(0.8);
  const [dist, setDist] = useState(1.7);
  const [tick, setTick] = useState(0);
  const dragRef = useRef<{ x: number; y: number; yaw: number; pitch: number } | null>(null);

  useEffect(() => {
    const onResize = () => setTick((t) => t + 1);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  useEffect(() => {
    const el = canvasRef.current;
    if (!el) return;
    const onWheel = (ev: WheelEvent) => {
      ev.preventDefault();
      setDist((d) => Math.max(0.8, Math.min(3.4, d * Math.exp(ev.deltaY * 0.0012))));
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, []);

  useEffect(() => {
    const el = canvasRef.current;
    if (!el) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const cssW = Math.max(200, el.clientWidth || 520);
    const cssH = Math.max(200, el.clientHeight || 340);
    const pxW = Math.round(cssW * dpr);
    const pxH = Math.round(cssH * dpr);
    if (el.width !== pxW || el.height !== pxH) {
      el.width = pxW;
      el.height = pxH;
    }
    const ctx = el.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawTwin3D(ctx, cssW, cssH, project, yaw, pitch, dist);
  }, [project, yaw, pitch, dist, tick]);

  const onDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* ignore */ }
    dragRef.current = { x: e.clientX, y: e.clientY, yaw, pitch };
  };
  const onMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const d = dragRef.current;
    if (!d) return;
    const dx = e.clientX - d.x;
    const dy = e.clientY - d.y;
    setYaw(d.yaw + dx * 0.008);
    setPitch(Math.max(0.2, Math.min(1.45, d.pitch + dy * 0.006)));
  };
  const onUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    dragRef.current = null;
    try { e.currentTarget.releasePointerCapture(e.pointerId); } catch { /* ignore */ }
  };

  return (
    <div className="c3d-wrap">
      <canvas
        ref={canvasRef}
        className="c3d-canvas"
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerCancel={onUp}
      />
      <div className="c3d-hint">左键拖拽旋转 360° · 滚轮缩放</div>
      <button
        type="button"
        className="btn btn-sm c3d-reset"
        onClick={() => { setYaw(0.7); setPitch(0.8); setDist(1.7); }}
      >重置视角</button>
    </div>
  );
}

/* ======================= 建模工坊主组件 ======================= */

export default function TwinStudio({ onNavigate }: { onNavigate?: (tab: string) => void }) {
  const [files, setFiles] = useState<File[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [mOpts, setMOpts] = useState({
    model_engine: 'cv_color', calibration_mode: 'aruco', primitive_type: 'auto', llm_profile_id: 'muse-30b-desktop-ssh',
  });
  const [mCatalog, setMCatalog] = useState<{
    model_engines: Record<string, { label: string; desc?: string }>;
    calibration_modes: Record<string, string>;
    primitive_types: Record<string, string>;
  }>({ model_engines: {}, calibration_modes: {}, primitive_types: {} });
  const [llmProfiles, setLlmProfiles] = useState<AgentProfile[]>([]);
  const [mMgrOpen, setMMgrOpen] = useState(false);
  const [mSaveBusy, setMSaveBusy] = useState(false);
  const [mSaveMsg, setMSaveMsg] = useState('');
  const [squareMm, setSquareMm] = useState('25');
  const [submitting, setSubmitting] = useState(false);
  const [err, setErr] = useState('');
  const [notice, setNotice] = useState('');

  const [projects, setProjects] = useState<TwinProject[]>([]);
  const [selectedId, setSelectedId] = useState('');
  const [selected, setSelected] = useState<TwinProject | null>(null);
  const [nonce, setNonce] = useState(1);
  const [previewTab, setPreviewTab] = useState<'persp' | 'top' | 'overlay'>('persp');
  const [previewErr, setPreviewErr] = useState(false);
  const [objBusy, setObjBusy] = useState(false);
  const [edits, setEdits] = useState<Record<string, [string, string, string]>>({});

  const [addColor, setAddColor] = useState('blue');
  const [addName, setAddName] = useState('');
  const [addX, setAddX] = useState('0');
  const [addY, setAddY] = useState('0');
  const [addSx, setAddSx] = useState('0.04');
  const [addSy, setAddSy] = useState('0.04');
  const [addSz, setAddSz] = useState('0.04');

  const projectsRef = useRef<TwinProject[]>([]);
  const selectedIdRef = useRef('');
  const selectedRef = useRef<TwinProject | null>(null);
  useEffect(() => { projectsRef.current = projects; }, [projects]);
  useEffect(() => { selectedIdRef.current = selectedId; }, [selectedId]);
  useEffect(() => { selectedRef.current = selected; }, [selected]);

  const pickProject = useCallback(async (p: TwinProject, refetch = true) => {
    setSelectedId(p.id);
    selectedIdRef.current = p.id;
    setSelected(p);
    selectedRef.current = p;
    setPreviewErr(false);
    setNonce((n) => n + 1);
    if (refetch) {
      try {
        const d = await getTwinProject(p.id);
        if (d.project && selectedIdRef.current === p.id) {
          setSelected(d.project);
          selectedRef.current = d.project;
          setNonce((n) => n + 1);
        }
      } catch {
        /* 保留列表项数据 */
      }
    }
  }, []);

  const refreshProjects = useCallback(async () => {
    try {
      const r = await listTwinProjects();
      const items = r.items || [];
      setProjects(items);
      const sid = selectedIdRef.current;
      if (!sid) return;
      const anyRunning = items.some((p) => p.status === 'running');
      const prev = selectedRef.current;
      if (anyRunning) {
        try {
          const d = await getTwinProject(sid);
          if (d.project) {
            const changed = !prev
              || prev.status !== d.project.status
              || prev.stage_text !== d.project.stage_text
              || prev.progress !== d.project.progress
              || JSON.stringify(prev.objects || []) !== JSON.stringify(d.project.objects || []);
            setSelected(d.project);
            selectedRef.current = d.project;
            if (changed) setNonce((n) => n + 1);
          }
        } catch {
          /* 详情可能尚未就绪 */
        }
      } else if (prev && prev.status === 'running') {
        try {
          const d = await getTwinProject(sid);
          if (d.project) {
            setSelected(d.project);
            selectedRef.current = d.project;
            setNonce((n) => n + 1);
          }
        } catch {
          /* ignore */
        }
      }
    } catch {
      /* 轮询失败静默忽略 */
    }
  }, []);

  // 首次加载
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const r = await listTwinProjects();
        if (!alive) return;
        const items = r.items || [];
        setProjects(items);
        projectsRef.current = items;
        if (items.length && !selectedIdRef.current) {
          const pick = items.find((p) => p.is_active) || items[0];
          pickProject(pick, false);
        }
      } catch (e: any) {
        if (alive) setErr('加载建模项目失败：' + (e?.message || String(e)));
      }
    })();
    return () => { alive = false; };
  }, [pickProject]);

  // 每 2 秒轮询直到没有 running 状态项目
  useEffect(() => {
    const t = window.setInterval(() => {
      if (projectsRef.current.some((p) => p.status === 'running')) refreshProjects();
    }, 2000);
    return () => window.clearInterval(t);
  }, [refreshProjects]);

  const objectsKey = useMemo(() => JSON.stringify((selected?.objects || []).map((o) => [o.name, o.pos])), [selected]);
  useEffect(() => {
    const m: Record<string, [string, string, string]> = {};
    (selected?.objects || []).forEach((o) => {
      const p = Array.isArray(o.pos) ? o.pos : [0, 0, 0];
      m[o.name] = [round3(p[0] ?? 0), round3(p[1] ?? 0), round3(p[2] ?? 0)];
    });
    setEdits(m);
  }, [selected?.id, objectsKey]);

  useEffect(() => { setPreviewErr(false); }, [previewTab, selectedId, nonce]);

  const addFiles = (list: FileList | File[] | null) => {
    if (!list) return;
    const arr = Array.from(list).filter((f) => f.type.startsWith('video/') || f.type.startsWith('image/')
      || /\.(mp4|mov|avi|mkv|webm|m4v|jpg|jpeg|png|bmp|webp)$/i.test(f.name));
    if (!arr.length) {
      setErr('请选择视频（mp4 / mov / avi 等）或图片（jpg / png 等）文件');
      return;
    }
    setErr('');
    setFiles((prev) => {
      const seen = new Set(prev.map((f) => `${f.name}::${f.size}::${f.lastModified}`));
      const next = [...prev];
      arr.forEach((f) => {
        const k = `${f.name}::${f.size}::${f.lastModified}`;
        if (!seen.has(k)) { seen.add(k); next.push(f); }
      });
      return next;
    });
  };

  const reloadModelingDefaults = useCallback(async () => {
    try {
      const r = await getModelConfig();
      if (r && r.config) {
        setMOpts({
          model_engine: r.config.modeling.model_engine || 'cv_color',
          calibration_mode: r.config.modeling.calibration_mode || 'aruco',
          primitive_type: r.config.modeling.primitive_type || 'auto',
          llm_profile_id: r.config.modeling.llm_profile_id || 'muse-30b-desktop-ssh',
        });
        setMCatalog(r.config.options as any);
      }
      setLlmProfiles(r.llm_profiles || []);
    } catch { /* keep local defaults */ }
  }, []);

  useEffect(() => {
    reloadModelingDefaults();
    const onEvt = () => { reloadModelingDefaults(); };
    window.addEventListener(MODEL_CFG_EVENT, onEvt);
    return () => window.removeEventListener(MODEL_CFG_EVENT, onEvt);
  }, [reloadModelingDefaults]);

  const saveModelingDefaults = async (opts?: typeof mOpts) => {
    setMSaveBusy(true); setMSaveMsg(''); setErr('');
    const target = opts || mOpts;
    try {
      await updateModelConfig({ section: 'modeling', patch: target });
      setMOpts(target);
      notifyModelConfigChanged();
      setMSaveMsg('已保存为默认建模配置（建模页 Copilot 与后续新建模默认沿用）');
    } catch (e: any) {
      setErr('保存建模默认配置失败：' + (e?.message || String(e)));
    } finally {
      setMSaveBusy(false);
    }
  };

  const submitModeling = async () => {
    setErr(''); setNotice('');
    if (!files.length && !description.trim()) {
      setErr('请上传视频/照片文件，或至少填写自然语言场景描述（纯文字也能生成默认布局场景）。');
      return;
    }
    setSubmitting(true);
    try {
      const fd = new FormData();
      files.forEach((f) => fd.append('files', f));
      const finalName = name.trim() || `场景建模 ${new Date().toLocaleString('zh-CN', { hour12: false })}`;
      fd.append('name', finalName);
      fd.append('description', description.trim());
      fd.append('square_mm', String(num(squareMm, 25)));
      fd.append('mode', 'auto_cv');
      fd.append('model_engine', mOpts.model_engine);
      fd.append('calibration_mode', mOpts.calibration_mode);
      fd.append('primitive_type', mOpts.primitive_type);
      fd.append('modeling_llm_profile_id', mOpts.llm_profile_id);
      const r = await createTwinProject(fd);
      const proj = r && r.project;
      if (!proj) throw new Error('后端未返回建模项目');
      setProjects((ps) => [proj, ...ps.filter((p) => p.id !== proj.id)]);
      await pickProject(proj, false);
      setNotice(proj.status === 'running'
        ? `建模任务已提交并开始后台处理：${proj.name}（${proj.id}），进度每 2 秒自动刷新`
        : `建模任务已完成：${proj.name}（${proj.id}），可在右侧查看预览、3D 模型与物体参数`);
      if (proj.status === 'running') refreshProjects();
      setFiles([]);
      setDescription('');
      setName('');
    } catch (e: any) {
      setErr('开始建模失败：' + (e?.message || String(e)));
    } finally {
      setSubmitting(false);
    }
  };

  const applyPatch = async (patch: TwinObjectsPatch, okMsg: string): Promise<boolean> => {
    if (!selectedId) return false;
    setObjBusy(true); setErr(''); setNotice('');
    try {
      const r = await updateTwinObjects(selectedId, patch);
      if (r && r.project) {
        setSelected(r.project);
        selectedRef.current = r.project;
        setProjects((ps) => ps.map((p) => (p.id === r.project.id ? { ...p, ...r.project } : p)));
        setNonce((n) => n + 1);
        setNotice(okMsg);
      }
      return true;
    } catch (e: any) {
      setErr('更新物体失败：' + (e?.message || String(e)));
      return false;
    } finally {
      setObjBusy(false);
    }
  };

  const updateObjectPos = (o: TwinObject) => {
    const e = edits[o.name];
    if (!e) return;
    const x = Number(e[0]), y = Number(e[1]), z = Number(e[2]);
    if (![x, y, z].every((v) => Number.isFinite(v))) {
      setErr(`物体「${o.label || o.name}」的坐标不是合法数字，请检查后重试`);
      return;
    }
    applyPatch({ update: [{ name: o.name, pos: [x, y, z] }] }, `已更新「${o.label || o.name}」位置，MJCF 与预览图已重新生成`);
  };

  const removeObject = (o: TwinObject) => {
    applyPatch({ remove: [o.name] }, `已删除物体「${o.label || o.name}」，MJCF 与预览图已重新生成`);
  };

  const addObject = () => {
    const colorDef = ADD_COLORS.find((c) => c.key === addColor) || ADD_COLORS[0];
    const nm = addName.trim() || `${colorDef.key}_box_${(selected?.objects?.length || 0) + 1}`;
    const x = Number(addX), y = Number(addY);
    const sx = Number(addSx), sy = Number(addSy), sz = Number(addSz);
    if (![x, y, sx, sy, sz].every((v) => Number.isFinite(v))) {
      setErr('新增物体的坐标与尺寸必须是合法数字');
      return;
    }
    if ([sx, sy, sz].some((v) => v <= 0.005 || v > 0.6)) {
      setErr('新增物体尺寸需在 0.005 ~ 0.6 米之间');
      return;
    }
    if ((selected?.objects || []).some((o) => o.name === nm)) {
      setErr(`已存在同名物体「${nm}」，请换一个名字`);
      return;
    }
    applyPatch(
      { add: [{ name: nm, pos: [x, y, sz / 2], size: [sx, sy, sz], rgba: colorDef.rgba }] },
      `已新增「${colorDef.label}」物体 ${nm}（X=${x}, Y=${y}），MJCF 与预览图已重新生成`,
    ).then((ok) => { if (ok) setAddName(''); });
  };

  const selectAsActive = async (p: TwinProject) => {
    setErr(''); setNotice('');
    try {
      await selectTwinProject(p.id);
      setProjects((ps) => ps.map((x) => ({ ...x, is_active: x.id === p.id })));
      setSelected((cur) => (cur && cur.id === p.id ? { ...cur, is_active: true } : cur));
      if (selectedRef.current && selectedRef.current.id === p.id) {
        selectedRef.current = { ...selectedRef.current, is_active: true };
      }
      setNotice(`已将「${p.name}」设为当前训练场景，自进化仿真将默认使用它`);
    } catch (e: any) {
      setErr('设为当前训练场景失败：' + (e?.message || String(e)));
    }
  };

  const runningCount = projects.filter((p) => p.status === 'running').length;
  const sel = selected;
  const previewPath = sel
    ? (sel.previews?.[previewTab] || (sel.status === 'done' ? `/api/twin/${sel.id}/file/${previewTab}` : ''))
    : '';
  const previewSrc = previewPath ? `${assetUrl(previewPath)}${previewPath.includes('?') ? '&' : '?'}t=${nonce}` : '';
  const objectsFound = sel ? (sel.stats?.objects_found ?? sel.objects?.length ?? 0) : 0;
  const calibrated = Boolean(sel?.stats?.calibrated);

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">建模工坊 · Real2Sim 自动建模</h2>
          <p className="page-desc">上传现场照片或视频（也可只用自然语言描述），自动识别桌面物体、估计三维位置与尺寸，生成带预览图、MJCF / USD 场景包与可交互 3D 模型的仿真场景。</p>
        </div>
        {runningCount > 0 && (
          <span className="badge badge-info"><span className="spin" /> 正在建模 {runningCount} 个任务…</span>
        )}
      </div>

      {err && <div className="notice notice-err">{err}</div>}
      {notice && <div className="notice">{notice}</div>}

      <div className="studio-layout">
        {/* 左侧：上传与建模 */}
        <div className="card">
          <div className="card-title">新建场景建模</div>
          <div
            className={`dropzone ${dragOver ? 'drag' : ''}`}
            onClick={() => fileInputRef.current?.click()}
            onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
            onDragLeave={() => setDragOver(false)}
            onDrop={(e) => { e.preventDefault(); setDragOver(false); addFiles(e.dataTransfer.files); }}
          >
            <div style={{ fontWeight: 700, marginBottom: 4 }}>点击选择或拖拽文件到此处</div>
            <div className="small muted">支持多选：视频（mp4 / mov / avi 等）+ 多张照片（jpg / png 等）<br />仅填写自然语言描述也可建模</div>
          </div>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept="video/*,image/*"
            style={{ display: 'none' }}
            onChange={(e) => { addFiles(e.target.files); e.target.value = ''; }}
          />
          {files.length > 0 && (
            <div className="file-list">
              {files.map((f, i) => (
                <div className="file-item" key={`${f.name}-${f.size}-${i}`}>
                  <span className={`badge ${f.type.startsWith('video/') ? 'badge-run' : 'badge-info'}`}>
                    {f.type.startsWith('video/') ? '视频' : '图片'}
                  </span>
                  <span className="file-name" title={f.name}>{f.name}</span>
                  <span className="small muted mono">{fmtSize(f.size)}</span>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    onClick={() => setFiles((prev) => prev.filter((_, idx) => idx !== i))}
                  >移除</button>
                </div>
              ))}
            </div>
          )}

          <label className="field mt-12">
            <span className="field-label">场景名称</span>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：实验室桌面建模（留空自动生成）" />
          </label>
          <label className="field">
            <span className="field-label">自然语言场景描述（越具体，物体布局与颜色解析越准）</span>
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={4}
              placeholder="示例：实验室桌面中央是白色收纳筐，左侧有黄色和蓝色方块，右侧有一个红色小盒，桌面后方放着一个绿色方块。"
            />
          </label>
          <label className="field">
            <span className="field-label">标定方格边长（毫米，有标定板时用于尺度换算；默认 25）</span>
            <input type="number" min={1} step={1} value={squareMm} onChange={(e) => setSquareMm(e.target.value)} />
          </label>
          <div style={{ border: '1px solid var(--border)', borderRadius: 10, padding: 12, background: 'var(--bg-soft)', marginBottom: 12 }}>
            <div className="row" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
              <b className="small">建模模型与参数配置</b>
              <button type="button" className="btn btn-sm btn-ghost" onClick={() => setMMgrOpen(true)}>管理 LLM</button>
            </div>
            <label className="field">
              <span className="field-label">建模模型 / 算法 engine</span>
              <select value={mOpts.model_engine} onChange={(e) => setMOpts((p) => ({ ...p, model_engine: e.target.value }))}>
                {(Object.keys(mCatalog.model_engines).length ? Object.entries(mCatalog.model_engines) : [
                  ['cv_color', { label: '经典视觉基线（HSV 色块 + ArUco 几何）' }],
                  ['cv_motion', { label: '运动前景融合（帧差/背景减除 + 色块）' }],
                  ['llm_scene', { label: 'LLM 语义增强建模' }],
                  ['vlm_assisted', { label: '视觉/多模态大模型辅助建模（VLM）' }],
                ] as Array<[string, { label: string }]>).map(([k, v]) => (
                  <option key={k} value={k}>{v.label}{k === 'cv_color' ? '（默认）' : ''}</option>
                ))}
              </select>
              {mCatalog.model_engines[mOpts.model_engine]?.desc && (
                <span className="small muted" style={{ lineHeight: 1.45 }}>{mCatalog.model_engines[mOpts.model_engine].desc}</span>
              )}
            </label>
            <label className="field">
              <span className="field-label">建模环节使用的 LLM（语义建模 / 视觉辅助 / 本页交互助手）</span>
              <select value={mOpts.llm_profile_id} onChange={(e) => setMOpts((p) => ({ ...p, llm_profile_id: e.target.value }))}>
                {llmProfiles.map((p) => (
                  <option key={p.id} value={p.id}>{p.name}{p.vision_capable ? ' · 多模态' : ''}</option>
                ))}
                {mOpts.llm_profile_id && !llmProfiles.some((p) => p.id === mOpts.llm_profile_id) && (
                  <option value={mOpts.llm_profile_id}>{mOpts.llm_profile_id}</option>
                )}
              </select>
              <span className="small muted">
                {mOpts.model_engine === 'cv_color'
                  ? '提示：当前建模引擎为纯视觉基线，几何建模本身不调用 LLM；该 LLM 同时是本页下方建模交互助手与修改建模参数时的默认模型。'
                  : '该 LLM 将参与本次建模（若端点不可用或超时，会自动回退经典视觉并如实标注回退原因）。'}
              </span>
            </label>
            <div className="form-grid">
              <label className="field">
                <span className="field-label">标定方式 calibration</span>
                <select value={mOpts.calibration_mode} onChange={(e) => setMOpts((p) => ({ ...p, calibration_mode: e.target.value }))}>
                  <option value="aruco">ArUco 自动标定（默认，无板回退平面）</option>
                  <option value="table_plane">固定桌面平面近似</option>
                </select>
              </label>
              <label className="field">
                <span className="field-label">几何形状先验 primitive</span>
                <select value={mOpts.primitive_type} onChange={(e) => setMOpts((p) => ({ ...p, primitive_type: e.target.value }))}>
                  <option value="auto">自动长方体/容器（默认）</option>
                  <option value="box">统一长方体 box</option>
                  <option value="cylinder">圆柱体 cylinder（瓶罐杯）</option>
                </select>
              </label>
            </div>
            <div className="row" style={{ gap: 8 }}>
              <button type="button" className="btn btn-sm" disabled={mSaveBusy} onClick={() => saveModelingDefaults()}>保存为默认建模配置</button>
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                disabled={mSaveBusy}
                onClick={() => saveModelingDefaults({
                  model_engine: 'cv_color', calibration_mode: 'aruco', primitive_type: 'auto', llm_profile_id: 'muse-30b-desktop-ssh',
                })}
              >恢复默认建模配置</button>
            </div>
            {mSaveMsg && <div className="small text-ok mt-8" style={{ marginTop: 6 }}>{mSaveMsg}</div>}
          </div>
          <button type="button" className="btn btn-primary btn-block mt-12" onClick={submitModeling} disabled={submitting}>
            {submitting ? (<><span className="spin" /> 正在上传并启动建模…</>) : '开始自动建模'}
          </button>
          <div className="small muted mt-12">纯文字建模：不选任何文件，直接填写自然语言描述（如“左边放一个红方块，右边放一个蓝盒子”）再点击开始，即可创建默认桌面布局 + 解析出的颜色物体场景。</div>
        </div>

        {/* 右侧：场景详情 */}
        {!sel ? (
          <div className="card">
            <div className="card-title">场景详情</div>
            <p className="muted">还没有可展示的建模项目。上传文件或填写描述开始建模，或从下方历史列表中选择一个项目，查看预览图、3D 交互模型与物体参数。</p>
          </div>
        ) : (
          <div className="card detail-card">
            <div className="card-title">
              <span style={{ minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                {sel.name} <span className="mono small muted">{sel.id}</span>
              </span>
              <span className="row" style={{ gap: 8 }}>
                {sel.is_active && <span className="badge badge-ok">当前训练场景</span>}
                <span className={`badge ${statusBadge(sel.status)}`}>{statusText(sel.status)}</span>
              </span>
            </div>

            {sel.status === 'running' && (
              <div className="mb-12">
                <div className="pbar"><div style={{ width: `${clampPct(sel.progress)}%` }} /></div>
                <div className="small muted mt-8">{sel.stage_text || '正在处理…'} · {clampPct(sel.progress).toFixed(0)}%</div>
              </div>
            )}
            {sel.status === 'failed' && (
              <div className="notice notice-err">建模失败：{sel.error || sel.stage_text || '未知错误'}</div>
            )}

            <div className="row mb-12" style={{ gap: 8 }}>
              <span className="badge">检出物体 {objectsFound}</span>
              <span className="badge">方法：{sel.stats?.method || '—'}</span>
              {sel.stats?.frames !== undefined && <span className="badge">输入帧数 {sel.stats.frames}</span>}
              {calibrated
                ? <span className="badge badge-ok">已标定（毫米级尺度）</span>
                : <span className="badge badge-warn">未标定 · 桌面平面近似</span>}
            </div>
            {sel.stats?.modeling_llm && sel.stats.modeling_llm.status !== 'disabled' && (
              <div className="small muted mb-12">
                <span className="badge badge-info">实际生效引擎：{sel.stats.effective_engine || sel.stats.model_engine}</span>{' '}
                {sel.stats.modeling_llm.llm_used && <span>建模 LLM 已参与（{sel.stats.modeling_llm.model || sel.stats.modeling_llm.profile_id}）</span>}
                {sel.stats.modeling_llm.method_note && <div className="mt-8" style={{ marginTop: 4 }}>{sel.stats.modeling_llm.method_note}</div>}
              </div>
            )}
            {!calibrated && (
              <div className="notice notice-warn mb-12">
                无标定板：当前物体位置由桌面平面近似估计（尺度与绝对位置可能有偏差）。如需毫米级精度，请在拍摄时同框放入 ChArUco 标定板并环拍多个角度后重新建模。
              </div>
            )}

            <div className="row mb-12" style={{ gap: 8 }}>
              <button type="button" className="btn btn-sm" disabled={Boolean(sel.is_active)} onClick={() => selectAsActive(sel)}>
                {sel.is_active ? '已是当前训练场景' : '设为当前训练场景'}
              </button>
              <a className="btn btn-sm" href={assetUrl(sel.download_url || `/api/twin/${sel.id}/download`)} download>下载完整场景包 (.zip)</a>
              {sel.is_active && onNavigate && (
                <button type="button" className="btn btn-sm btn-primary" onClick={() => onNavigate('evolve-studio')}>去自进化仿真用它训练 →</button>
              )}
            </div>

            {/* 预览区 */}
            <div className="tabs studio-tabs">
              {([
                ['persp', '仿真透视视角'],
                ['top', '仿真俯视视角'],
                ['overlay', '实拍检测叠加图'],
              ] as Array<['persp' | 'top' | 'overlay', string]>).map(([k, lb]) => (
                <button key={k} type="button" className={`tab ${previewTab === k ? 'active' : ''}`} onClick={() => setPreviewTab(k)}>{lb}</button>
              ))}
            </div>
            <div className="preview-frame mb-12">
              {previewSrc && !previewErr ? (
                <img
                  key={`${sel.id}-${previewTab}-${nonce}`}
                  src={previewSrc}
                  alt={previewTab}
                  onError={() => setPreviewErr(true)}
                />
              ) : (
                <div className="preview-empty">
                  <div style={{ fontWeight: 700, marginBottom: 4 }}>
                    {sel.status === 'running' ? '预览图正在渲染中…' : (previewErr ? '预览图加载失败' : '暂无预览图')}
                  </div>
                  <div className="small muted">
                    {sel.status === 'running'
                      ? '建模完成后会自动刷新，请稍候。'
                      : '可切换上方标签查看其它视角，或等待建模完成后点击详情重试。'}
                  </div>
                </div>
              )}
            </div>

            {/* 3D 交互查看器 */}
            <div className="section-head">
              <h4 className="section-title">3D 交互查看器</h4>
              <span className="small muted">拖拽旋转 360° 检查物体位置与尺寸是否正确（单位：米）</span>
            </div>
            <TwinCanvas3D project={sel} />

            {/* 物体参数表 */}
            <div className="section-head">
              <h4 className="section-title">检出物体参数表（{sel.objects?.length || 0}）</h4>
              <span className="small muted">可微调坐标（步长 0.01 m）后点击「更新位置」，MJCF 与预览图会自动重算</span>
            </div>
            {(sel.objects || []).length === 0 && (
              <div className="muted small mb-12">当前场景还没有检出物体，可在下方「手动新增物体」添加。</div>
            )}
            {(sel.objects || []).map((o) => {
              const e = edits[o.name] || ['0', '0', '0'];
              return (
                <div className="obj-row" key={o.name}>
                  <span className="swatch" style={{ background: rgbaCss(o.rgba) }} />
                  <div className="obj-name">
                    <div style={{ fontWeight: 700 }}>{o.label || o.name}</div>
                    <div className="mono small muted">{o.name}</div>
                  </div>
                  <div className="obj-pos">
                    {(['X', 'Y', 'Z'] as const).map((ax, i) => (
                      <label key={ax} className="num-field">
                        <span>{ax}</span>
                        <input
                          type="number"
                          step={0.01}
                          value={e[i]}
                          onChange={(ev) => setEdits((m) => ({
                            ...m,
                            [o.name]: (m[o.name] || ['0', '0', '0']).map((v, idx) => (idx === i ? ev.target.value : v)) as [string, string, string],
                          }))}
                        />
                      </label>
                    ))}
                  </div>
                  <div className="small muted mono">尺寸 {fmtSize3(o.size)}</div>
                  <div className="row obj-actions" style={{ gap: 6 }}>
                    <button type="button" className="btn btn-sm btn-primary" disabled={objBusy} onClick={() => updateObjectPos(o)}>更新位置</button>
                    <button type="button" className="btn btn-sm btn-danger" disabled={objBusy} onClick={() => removeObject(o)}>删除</button>
                  </div>
                </div>
              );
            })}

            {/* 手动新增 */}
            <div className="obj-add">
              <div className="small" style={{ fontWeight: 700, marginBottom: 8 }}>手动新增物体</div>
              <div className="obj-add-row">
                <label className="num-field">
                  <span>颜色</span>
                  <select value={addColor} onChange={(e) => setAddColor(e.target.value)}>
                    {ADD_COLORS.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
                  </select>
                </label>
                <label className="num-field">
                  <span>名称（可选）</span>
                  <input value={addName} onChange={(e) => setAddName(e.target.value)} placeholder={`${addColor}_box`} />
                </label>
                <label className="num-field"><span>位置 X</span><input type="number" step={0.01} value={addX} onChange={(e) => setAddX(e.target.value)} /></label>
                <label className="num-field"><span>位置 Y</span><input type="number" step={0.01} value={addY} onChange={(e) => setAddY(e.target.value)} /></label>
                <label className="num-field"><span>长 X（m）</span><input type="number" step={0.01} value={addSx} onChange={(e) => setAddSx(e.target.value)} /></label>
                <label className="num-field"><span>宽 Y（m）</span><input type="number" step={0.01} value={addSy} onChange={(e) => setAddSy(e.target.value)} /></label>
                <label className="num-field"><span>高 Z（m）</span><input type="number" step={0.01} value={addSz} onChange={(e) => setAddSz(e.target.value)} /></label>
                <button type="button" className="btn btn-sm btn-primary" disabled={objBusy} onClick={addObject}>＋ 添加并重画场景</button>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 建模进度与任务历史 */}
      <div className="card mt-16">
        <div className="card-title">
          <span>建模进度与任务历史（{projects.length}）</span>
          <button type="button" className="btn btn-sm" onClick={() => refreshProjects()}>刷新</button>
        </div>
        {projects.length === 0 && <div className="muted small">暂无建模项目</div>}
        <div className="proj-list">
          {projects.map((p) => {
            const pct = p.status === 'done' && !(Number(p.progress) > 0) ? 100 : clampPct(p.progress);
            return (
              <div
                key={p.id}
                className={`proj-item ${selectedId === p.id ? 'active' : ''}`}
                onClick={() => pickProject(p)}
              >
                <div className="row space-between" style={{ gap: 8 }}>
                  <div className="row" style={{ gap: 8, minWidth: 0 }}>
                    <b style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{p.name}</b>
                    <span className="mono small muted">{p.id}</span>
                    {p.is_active && <span className="badge badge-ok">当前训练场景</span>}
                  </div>
                  <span className={`badge ${statusBadge(p.status)}`}>{statusText(p.status)}</span>
                </div>
                <div className="mt-8">
                  <div className="pbar"><div style={{ width: `${pct}%` }} /></div>
                  <div className="small muted mt-8">
                    {p.stage_text || (p.status === 'running' ? '正在建模…' : p.status === 'done' ? '建模完成' : p.status === 'failed' ? '建模失败' : '—')} · {pct.toFixed(0)}%
                  </div>
                </div>
                <div className="row mt-8" style={{ gap: 14 }}>
                  <span className="small muted">检出物体 <b>{p.stats?.objects_found ?? p.objects?.length ?? 0}</b></span>
                  <span className="small muted">创建时间 {fmtDateTime(p.created_at)}</span>
                  {typeof p.stats?.calibrated === 'boolean' && (
                    <span className="small muted">{p.stats.calibrated ? '已标定' : '未标定 · 平面近似估计'}</span>
                  )}
                </div>
                <div className="row mt-8" style={{ gap: 8 }}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={Boolean(p.is_active)}
                    onClick={(e) => { e.stopPropagation(); selectAsActive(p); }}
                  >{p.is_active ? '已是当前训练场景' : '设为当前训练场景'}</button>
                  <a
                    className="btn btn-sm"
                    href={assetUrl(p.download_url || `/api/twin/${p.id}/download`)}
                    download
                    onClick={(e) => e.stopPropagation()}
                  >下载完整场景包 (.zip)</a>
                  <button type="button" className="btn btn-sm" onClick={(e) => { e.stopPropagation(); pickProject(p); }}>查看详情</button>
                </div>
              </div>
            );
          })}
        </div>
      </div>
      <ScopedCopilotCard scope="modeling" />
      <LLMManagerModal open={mMgrOpen} onClose={() => setMMgrOpen(false)} profiles={llmProfiles} onProfilesChanged={(items) => setLlmProfiles(items)} />
    </div>
  );
}
