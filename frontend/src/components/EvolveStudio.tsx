import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  assetUrl, createEvolveJob, fmtDateTime, getDefaultEvolveConfig, getEvolveJob,
  getLiveState, listEvolveJobs, listTwinProjects, postLiveConfig,
  putDefaultEvolveConfig, stopEvolveJob,
} from '../platformApi';
import type { AgentProfile, EvolveConfig, EvolveJob, LiveConfigBody, LiveState, TwinProject } from '../platformApi';
import { applyModelConfigPreset, getModelConfig } from '../platformApi';
import { LLMManagerModal, MODEL_CFG_EVENT, ScopedCopilotCard, notifyModelConfigChanged } from './ModelConfigShared';

const DEFAULT_TASK_NL = '把桌面左侧的方块安全抓起来放进中间的白色篮子里，避免碰倒其它物体';

const FALLBACK_CFG: EvolveConfig = {
  mode: 'skill_params',
  difficulty: 'medium',
  generations: 12,
  pop_size: 12,
  heldout_seeds: 16,
  mutation_scale: 0.08,
  policy_params: {
    hover_z: 0.19, grasp_z: 0.048, lift_z: 0.22, place_z: 0.14,
    xy_gain: 1.0, grip_close: 0.2, grasp_dist: 0.06, release_z: 0.12,
  },
};

const MODE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'skill_params', label: '物理技能参数进化 skill_params（默认，可解释、收敛快）' },
  { value: 'mlp_es', label: 'MLP 策略权重进化搜索 mlp_es' },
];
const DIFF_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'easy', label: '简单 easy' },
  { value: 'medium', label: '中等 medium' },
  { value: 'hard', label: '困难 hard' },
  { value: 'mixed', label: '混合 mixed' },
];
const JOB_STATUS_TEXT: Record<string, string> = { running: '训练中', done: '已完成', stopped: '已停止', failed: '失败' };
const JOB_STATUS_BADGE: Record<string, string> = { running: 'badge-run', done: 'badge-ok', stopped: 'badge-warn', failed: 'badge-err' };

const num = (s: string, fb: number) => {
  const v = Number(s);
  return Number.isFinite(v) ? v : fb;
};
const numOrUndef = (v: any): number | undefined => {
  if (v === null || v === undefined || v === '') return undefined;
  const n = Number(v);
  return Number.isFinite(n) ? n : undefined;
};
const pct = (v: any): string => {
  const n = numOrUndef(v);
  return n === undefined ? '—' : `${(n * 100).toFixed(1)}%`;
};
const fmtVec = (v: any): string => (Array.isArray(v) && v.length >= 3
  ? `[${Number(v[0]).toFixed(3)}, ${Number(v[1]).toFixed(3)}, ${Number(v[2]).toFixed(3)}]`
  : '—');
const liveModeLabel = (m: string) => ({ best: '进化最佳 best', baseline: '初始基线 baseline', compare: '左右分屏对比 compare' } as Record<string, string>)[m] || m;

function EvoChart({ job }: { job: EvolveJob | null }) {
  const hist = useMemo(() => {
    const arr = Array.isArray(job?.history) ? job!.history.filter((h) => h && typeof h.gen === 'number') : [];
    return [...arr].sort((a, b) => a.gen - b.gen);
  }, [job]);

  if (hist.length === 0) {
    return (
      <div className="evo-chart-empty">
        暂无训练曲线数据：任务开始训练后，这里会绘制每代训练池（train_sr）与隔离验证集（heldout_sr）成功率折线。
      </div>
    );
  }

  const W = 640, H = 240, ML = 46, MR = 18, MT = 20, MB = 32;
  const pw = W - ML - MR;
  const ph = H - MT - MB;
  const gens = hist.map((h) => h.gen);
  const gMin = Math.min(...gens);
  const gMax = Math.max(...gens);
  const xOf = (g: number) => (gMax === gMin ? ML + pw / 2 : ML + ((g - gMin) / (gMax - gMin)) * pw);
  const yOf = (v: number) => MT + (1 - Math.max(0, Math.min(1, v))) * ph;
  const trainPts = hist.map((h) => `${xOf(h.gen).toFixed(1)},${yOf(numOrUndef(h.train_sr) ?? 0).toFixed(1)}`).join(' ');
  const heldPts = hist.map((h) => `${xOf(h.gen).toFixed(1)},${yOf(numOrUndef(h.heldout_sr) ?? 0).toFixed(1)}`).join(' ');
  const yTicks = [0, 25, 50, 75, 100];
  const xStep = Math.max(1, Math.ceil((gMax - gMin) / 6));
  const xTicks: number[] = [];
  if (gMax === gMin) {
    xTicks.push(gMin);
  } else {
    for (let g = gMin; g <= gMax; g += xStep) xTicks.push(g);
    if (xTicks[xTicks.length - 1] !== gMax) xTicks.push(gMax);
  }

  return (
    <svg className="evo-chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="进化成功率曲线">
      {yTicks.map((t) => (
        <g key={`y-${t}`}>
          <line
            x1={ML} x2={W - MR} y1={yOf(t / 100)} y2={yOf(t / 100)}
            stroke="var(--border)" strokeWidth={1} strokeDasharray={t === 0 ? undefined : '3 4'}
          />
          <text x={ML - 8} y={yOf(t / 100) + 4} textAnchor="end" fontSize={11} fill="var(--muted)">{t}%</text>
        </g>
      ))}
      {xTicks.map((g) => (
        <g key={`x-${g}`}>
          <line
            x1={xOf(g)} x2={xOf(g)} y1={MT} y2={H - MB}
            stroke="var(--border)" strokeWidth={1} strokeDasharray="3 4" opacity={0.55}
          />
          <text x={xOf(g)} y={H - MB + 16} textAnchor="middle" fontSize={11} fill="var(--muted)">{g}</text>
        </g>
      ))}
      <text x={ML + pw / 2} y={H - 4} textAnchor="middle" fontSize={11} fill="var(--muted)">代数 gen</text>

      <polyline fill="none" stroke="#38bdf8" strokeWidth={2.4} strokeLinejoin="round" strokeLinecap="round" points={trainPts} />
      <polyline fill="none" stroke="#10b981" strokeWidth={2.4} strokeLinejoin="round" strokeLinecap="round" points={heldPts} />
      {hist.map((h, i) => (
        <g key={`p-${h.gen}-${i}`}>
          <circle cx={xOf(h.gen)} cy={yOf(numOrUndef(h.train_sr) ?? 0)} r={3.2} fill="#38bdf8" stroke="var(--panel)" strokeWidth={1} />
          <circle cx={xOf(h.gen)} cy={yOf(numOrUndef(h.heldout_sr) ?? 0)} r={3.2} fill="#10b981" stroke="var(--panel)" strokeWidth={1} />
        </g>
      ))}

      <g transform={`translate(${W - MR - 188}, 2)`}>
        <rect x={0} y={0} width={10} height={10} rx={2} fill="#38bdf8" />
        <text x={14} y={9} fontSize={11} fill="var(--muted)">训练池 SR</text>
        <rect x={88} y={0} width={10} height={10} rx={2} fill="#10b981" />
        <text x={102} y={9} fontSize={11} fill="var(--muted)">隔离验证集 SR</text>
      </g>
    </svg>
  );
}

export default function EvolveStudio({ onNavigate }: { onNavigate?: (tab: string) => void }) {
  /* ---------- 配置表单 ---------- */
  const [mode, setMode] = useState(FALLBACK_CFG.mode);
  const [difficulty, setDifficulty] = useState(FALLBACK_CFG.difficulty);
  const [generations, setGenerations] = useState(String(FALLBACK_CFG.generations));
  const [popSize, setPopSize] = useState(String(FALLBACK_CFG.pop_size));
  const [heldoutSeeds, setHeldoutSeeds] = useState(String(FALLBACK_CFG.heldout_seeds));
  const [mutationScale, setMutationScale] = useState(String(FALLBACK_CFG.mutation_scale));
  const [policyParams, setPolicyParams] = useState<Record<string, string>>(() => {
    const m: Record<string, string> = {};
    Object.entries(FALLBACK_CFG.policy_params || {}).forEach(([k, v]) => { m[k] = String(v); });
    return m;
  });
  const [taskNl, setTaskNl] = useState(DEFAULT_TASK_NL);
  const [tAdv, setTAdv] = useState({
    policy_model: 'skill_fsm', hierarchy: 'two_level',
    training_llm_enabled: false, training_llm_profile_id: 'qwen35-4b-srv148-ssh', subgoal_prior_scale: 0.2,
  });
  const [tCatalog, setTCatalog] = useState<{
    policy_models: Record<string, { label: string; desc?: string; mode?: string }>;
    hierarchies: Record<string, { label: string; desc?: string }>;
  }>({ policy_models: {}, hierarchies: {} });
  const [llmProfiles, setLlmProfiles] = useState<AgentProfile[]>([]);
  const [mMgrOpen, setMMgrOpen] = useState(false);
  const [presetBusy, setPresetBusy] = useState(false);
  const [sceneId, setSceneId] = useState('default_lab_twin');
  const [twins, setTwins] = useState<TwinProject[]>([]);
  const [activeTwinId, setActiveTwinId] = useState('default_lab_twin');
  const [paramsOpen, setParamsOpen] = useState(false);
  const [savingCfg, setSavingCfg] = useState(false);
  const [starting, setStarting] = useState(false);
  const [pageErr, setPageErr] = useState('');
  const [pageNotice, setPageNotice] = useState('');
  const defaultCfgRef = useRef<EvolveConfig>(FALLBACK_CFG);

  /* ---------- 训练任务 ---------- */
  const [jobs, setJobs] = useState<EvolveJob[]>([]);
  const [selectedJobId, setSelectedJobId] = useState('');
  const [jobDetail, setJobDetail] = useState<EvolveJob | null>(null);
  const [stopping, setStopping] = useState(false);
  const [curveNotice, setCurveNotice] = useState('');
  const [curveErr, setCurveErr] = useState('');
  const jobsRef = useRef<EvolveJob[]>([]);
  const selectedJobIdRef = useRef('');
  const jobDetailRef = useRef<EvolveJob | null>(null);

  /* ---------- 实时仿真画面 ---------- */
  const [liveState, setLiveState] = useState<LiveState | null>(null);
  const [cam, setCam] = useState<'persp' | 'topcam'>('persp');
  const [speed, setSpeed] = useState(1);
  const [liveMode, setLiveMode] = useState<'best' | 'baseline' | 'compare'>('best');
  const [liveJobId, setLiveJobId] = useState<string | null>(null);
  const [streamNonce, setStreamNonce] = useState(() => Date.now());
  const [streamStatus, setStreamStatus] = useState<'connecting' | 'live' | 'error'>('connecting');
  const [liveNotice, setLiveNotice] = useState('');
  const [liveErr, setLiveErr] = useState('');
  const lastCfgAtRef = useRef(0);
  const lastSeqRef = useRef<number | null>(null);
  const lastSeqAtRef = useRef(Date.now());
  const streamStatusRef = useRef<'connecting' | 'live' | 'error'>('connecting');

  useEffect(() => { jobsRef.current = jobs; }, [jobs]);
  useEffect(() => { selectedJobIdRef.current = selectedJobId; }, [selectedJobId]);
  useEffect(() => { jobDetailRef.current = jobDetail; }, [jobDetail]);
  useEffect(() => { streamStatusRef.current = streamStatus; }, [streamStatus]);

  const selectedJob: EvolveJob | null = (jobDetail && jobDetail.id === selectedJobId)
    ? jobDetail
    : (jobs.find((j) => j.id === selectedJobId) || null);

  const applyCfg = useCallback((cfg: EvolveConfig) => {
    if (!cfg || typeof cfg !== 'object') return;
    if (typeof cfg.mode === 'string' && cfg.mode) setMode(cfg.mode);
    if (typeof cfg.policy_model === 'string' || typeof cfg.hierarchy === 'string'
      || typeof cfg.training_llm_enabled === 'boolean' || typeof cfg.training_llm_profile_id === 'string') {
      setTAdv((prev) => ({
        policy_model: typeof cfg.policy_model === 'string' ? cfg.policy_model : prev.policy_model,
        hierarchy: typeof cfg.hierarchy === 'string' ? cfg.hierarchy : prev.hierarchy,
        training_llm_enabled: typeof cfg.training_llm_enabled === 'boolean' ? cfg.training_llm_enabled : prev.training_llm_enabled,
        training_llm_profile_id: typeof cfg.training_llm_profile_id === 'string' ? cfg.training_llm_profile_id : prev.training_llm_profile_id,
        subgoal_prior_scale: typeof cfg.subgoal_prior_scale === 'number' ? cfg.subgoal_prior_scale : prev.subgoal_prior_scale,
      }));
    }
    if (typeof cfg.difficulty === 'string' && cfg.difficulty) setDifficulty(cfg.difficulty);
    if (cfg.generations !== undefined) setGenerations(String(cfg.generations));
    if (cfg.pop_size !== undefined) setPopSize(String(cfg.pop_size));
    if (cfg.heldout_seeds !== undefined) setHeldoutSeeds(String(cfg.heldout_seeds));
    if (cfg.mutation_scale !== undefined) setMutationScale(String(cfg.mutation_scale));
    if (cfg.policy_params && typeof cfg.policy_params === 'object') {
      const m: Record<string, string> = {};
      Object.entries(cfg.policy_params).forEach(([k, v]) => { m[k] = String(v); });
      setPolicyParams(m);
    }
  }, []);

  const loadJobs = useCallback(async (autoPick: boolean, preferId?: string): Promise<EvolveJob[]> => {
    try {
      const r = await listEvolveJobs();
      const items = r.items || [];
      setJobs(items);
      jobsRef.current = items;
      setSelectedJobId((prev) => {
        if (preferId) return preferId;
        if (prev && items.some((j) => j.id === prev)) return prev;
        if (autoPick) {
          const running = items.find((j) => j.status === 'running');
          return running ? running.id : (items[0] ? items[0].id : '');
        }
        return prev || (items[0] ? items[0].id : '');
      });
      return items;
    } catch {
      return [];
    }
  }, []);

  const mergeLiveState = useCallback((st: LiveState | null | undefined, syncControls: boolean) => {
    if (!st || typeof st !== 'object') return;
    setLiveState((prev) => ({ ...(prev || {}), ...st }));
    if (syncControls) {
      if (st.camera === 'persp' || st.camera === 'topcam') setCam(st.camera);
      if (st.mode === 'best' || st.mode === 'baseline' || st.mode === 'compare') setLiveMode(st.mode);
      if ('job_id' in st) setLiveJobId((st.job_id as string | null | undefined) ?? null);
      if (typeof (st as any).speed === 'number') setSpeed((st as any).speed);
    }
  }, []);

  /* 首次加载：默认配置、孪生场景、训练任务、实时状态 */
  useEffect(() => {
    let alive = true;
    getDefaultEvolveConfig().then((r) => {
      if (!alive) return;
      if (r && r.config) {
        defaultCfgRef.current = r.config;
        applyCfg({ ...FALLBACK_CFG, ...r.config });
      }
    }).catch((e: any) => {
      if (alive) setPageErr('读取默认训练配置失败：' + (e?.message || String(e)) + '（已使用内置默认值）');
    });
    getModelConfig().then((r) => {
      if (!alive || !r) return;
      setTCatalog({ policy_models: r.config.options.policy_models, hierarchies: r.config.options.hierarchies });
      setLlmProfiles(r.llm_profiles || []);
      applyCfg(r.config.training as unknown as EvolveConfig);
    }).catch(() => {});
    const onModelCfgEvt = () => {
      getModelConfig().then((r) => {
        if (!r) return;
        setTCatalog({ policy_models: r.config.options.policy_models, hierarchies: r.config.options.hierarchies });
        setLlmProfiles(r.llm_profiles || []);
        applyCfg(r.config.training as unknown as EvolveConfig);
      }).catch(() => {});
    };
    window.addEventListener(MODEL_CFG_EVENT, onModelCfgEvt);
    listTwinProjects().then((r) => {
      if (!alive) return;
      const items = (r.items || []).filter((p) => p && p.status === 'done');
      setTwins(items);
      const act = items.find((p) => p.is_active);
      if (act) {
        setActiveTwinId(act.id);
        setSceneId((cur) => (cur === 'default_lab_twin' ? act.id : cur));
      }
    }).catch(() => {});
    loadJobs(true);
    return () => { alive = false; window.removeEventListener(MODEL_CFG_EVENT, onModelCfgEvt); };
  }, [applyCfg, loadJobs]);

  /* 选中任务详情 */
  useEffect(() => {
    if (!selectedJobId) { setJobDetail(null); return; }
    let alive = true;
    getEvolveJob(selectedJobId).then((r) => {
      if (alive && r && r.job) setJobDetail(r.job);
    }).catch(() => {});
    return () => { alive = false; };
  }, [selectedJobId]);

  /* 任务运行时每 2 秒轮询列表与详情 */
  useEffect(() => {
    const t = window.setInterval(async () => {
      const anyRunning = jobsRef.current.some((j) => j.status === 'running');
      const detailRunning = jobDetailRef.current?.status === 'running';
      if (!anyRunning && !detailRunning) return;
      const items = await loadJobs(false);
      const sid = selectedJobIdRef.current;
      if (sid) {
        const cur = items.find((j) => j.id === sid);
        if ((cur && cur.status === 'running') || jobDetailRef.current?.status === 'running') {
          try {
            const r = await getEvolveJob(sid);
            if (r && r.job) setJobDetail(r.job);
          } catch {
            /* ignore poll error */
          }
        }
      }
    }, 2000);
    return () => window.clearInterval(t);
  }, [loadJobs]);

  /* 实时状态每 1.5 秒轮询 */
  useEffect(() => {
    let alive = true;
    const tick = () => {
      getLiveState().then((st) => {
        if (!alive || !st) return;
        if (typeof st.frame_seq === 'number' && lastSeqRef.current !== st.frame_seq) {
          lastSeqRef.current = st.frame_seq;
          lastSeqAtRef.current = Date.now();
          // 后端帧序推进说明实时流正在出帧：即使部分浏览器不触发 MJPEG <img> 的 onLoad，也解除连接遮罩
          if (streamStatusRef.current === 'connecting') {
            streamStatusRef.current = 'live';
            setStreamStatus('live');
          }
        }
        const syncOk = Date.now() - lastCfgAtRef.current > 1800;
        mergeLiveState(st, syncOk);
      }).catch(() => {});
    };
    tick();
    const t = window.setInterval(tick, 1500);
    return () => { alive = false; window.clearInterval(t); };
  }, [mergeLiveState]);

  /* 画面流卡顿检测：连续 10 秒没有新帧且仍处于 live 状态时提示重连 */
  useEffect(() => {
    const t = window.setInterval(() => {
      if (streamStatusRef.current === 'live' && lastSeqRef.current !== null && Date.now() - lastSeqAtRef.current > 10000) {
        setStreamStatus('error');
      }
    }, 3000);
    return () => window.clearInterval(t);
  }, []);

  const applyLiveCfg = async (patch: LiveConfigBody, okMsg?: string) => {
    lastCfgAtRef.current = Date.now();
    setLiveErr('');
    if (okMsg) setLiveNotice('');
    if (patch.camera) setCam(patch.camera);
    if (patch.mode) setLiveMode(patch.mode);
    if (patch.speed !== undefined) setSpeed(patch.speed);
    if (patch.job_id !== undefined) setLiveJobId(patch.job_id ?? null);
    try {
      const st = await postLiveConfig(patch);
      lastCfgAtRef.current = Date.now();
      mergeLiveState(st, true);
      // 切换配置后强制刷新 <img>，让 MJPEG 流立即反映新配置
      setStreamNonce(Date.now());
      if (okMsg) setLiveNotice(okMsg);
      return st;
    } catch (e: any) {
      setLiveErr('切换实时画面配置失败：' + (e?.message || String(e)));
      return null;
    }
  };

  const buildConfigPayload = (): EvolveConfig => ({
    mode: tAdv.policy_model === 'skill_fsm' ? 'skill_params' : 'mlp_es',
    policy_model: tAdv.policy_model,
    hierarchy: tAdv.hierarchy,
    training_llm_enabled: tAdv.training_llm_enabled,
    training_llm_profile_id: tAdv.training_llm_profile_id,
    subgoal_prior_scale: tAdv.subgoal_prior_scale,
    difficulty,
    generations: num(generations, 12),
    pop_size: num(popSize, 12),
    heldout_seeds: num(heldoutSeeds, 16),
    mutation_scale: num(mutationScale, 0.08),
    policy_params: Object.fromEntries(Object.entries(policyParams).map(([k, v]) => [k, num(v, 0)])),
  });

  const saveDefaultConfig = async () => {
    setSavingCfg(true); setPageErr(''); setPageNotice('');
    try {
      const payload = buildConfigPayload();
      const r = await putDefaultEvolveConfig({ config: payload });
      if (r && r.config) applyCfg({ ...payload, ...r.config });
      setPageNotice('已将当前模型与训练配置保存为默认配置（新建任务默认使用该配置）');
    } catch (e: any) {
      setPageErr('保存默认配置失败：' + (e?.message || String(e)));
    } finally {
      setSavingCfg(false);
    }
  };

  const restoreDefaultConfig = async () => {
    setSavingCfg(true); setPageErr(''); setPageNotice('');
    try {
      const r = await applyModelConfigPreset('balanced_default');
      const merged: EvolveConfig = { ...(r.config.training as unknown as EvolveConfig) };
      applyCfg(merged);
      defaultCfgRef.current = merged;
      notifyModelConfigChanged();
      setPageNotice('已恢复平台推荐默认配置（经典视觉建模；两层分层 Harness + 可解释技能策略），并已同步到后端');
    } catch (e: any) {
      setPageErr('恢复推荐默认配置失败：' + (e?.message || String(e)));
    } finally {
      setSavingCfg(false);
    }
  };

  const applyQuickPreset = async (key: string) => {
    setPresetBusy(true); setPageErr(''); setPageNotice('');
    try {
      const r = await applyModelConfigPreset(key);
      applyCfg(r.config.training as unknown as EvolveConfig);
      notifyModelConfigChanged();
      setPageNotice(`已应用配置预设：${r.config.presets[key]?.label || key}`);
    } catch (e: any) {
      setPageErr('应用预设失败：' + (e?.message || String(e)));
    } finally {
      setPresetBusy(false);
    }
  };

  const _unusedOldRestore = async () => {
    try {
      await putDefaultEvolveConfig({ config: FALLBACK_CFG });
    } catch (e: any) {
      setPageErr('已恢复界面默认值，但同步保存到后端失败：' + (e?.message || String(e)));
    } finally {
      setSavingCfg(false);
    }
  };

  const startTraining = async () => {
    setStarting(true); setPageErr(''); setPageNotice('');
    try {
      const cfg = buildConfigPayload();
      const name = `RSI · ${cfg.difficulty} · ${cfg.mode} · ${new Date().toLocaleString('zh-CN', { hour12: false })}`;
      const r = await createEvolveJob({
        name,
        scene_id: sceneId || undefined,
        task_nl: taskNl.trim() || DEFAULT_TASK_NL,
        mode: cfg.mode,
        policy_model: cfg.policy_model,
        hierarchy: cfg.hierarchy,
        training_llm_enabled: cfg.training_llm_enabled,
        training_llm_profile_id: cfg.training_llm_profile_id,
        subgoal_prior_scale: cfg.subgoal_prior_scale,
        difficulty: cfg.difficulty,
        generations: cfg.generations,
        pop_size: cfg.pop_size,
        heldout_seeds: cfg.heldout_seeds,
        mutation_scale: cfg.mutation_scale,
        policy_params: cfg.policy_params,
      });
      const job = r && r.job;
      if (!job) throw new Error('后端未返回训练任务信息');
      setSelectedJobId(job.id);
      selectedJobIdRef.current = job.id;
      setJobDetail(job);
      jobDetailRef.current = job;
      setJobs((prev) => [job, ...prev.filter((j) => j.id !== job.id)]);
      jobsRef.current = [job, ...jobsRef.current.filter((j) => j.id !== job.id)];
      setCurveNotice('');
      setCurveErr('');
      setPageNotice(`已开始 RSI 自进化训练：${job.name || job.id}（任务 ${job.id}），下方曲线与实时画面将自动跟踪。`);
      await applyLiveCfg({ job_id: job.id, mode: 'best' }, `实时画面已切换到新任务 ${job.id} 的最佳模型`);
      loadJobs(false, job.id);
    } catch (e: any) {
      setPageErr('启动训练失败：' + (e?.message || String(e)));
    } finally {
      setStarting(false);
    }
  };

  const stopTraining = async () => {
    const job = selectedJob;
    if (!job) return;
    setStopping(true); setCurveErr(''); setCurveNotice('');
    try {
      const r = await stopEvolveJob(job.id);
      if (r && r.job) {
        setJobDetail(r.job);
        jobDetailRef.current = r.job;
      }
      setCurveNotice(`已停止训练任务 ${job.id}，当前最优模型已保留`);
      await loadJobs(false);
    } catch (e: any) {
      setCurveErr('停止训练失败：' + (e?.message || String(e)));
    } finally {
      setStopping(false);
    }
  };

  const playOnLive = async () => {
    if (!selectedJob) return;
    setCurveErr('');
    const st = await applyLiveCfg(
      { job_id: selectedJob.id, mode: 'best' },
      `实时画面已切换到任务「${selectedJob.name || selectedJob.id}」的进化最佳模型`,
    );
    if (st) {
      setCurveNotice(`已在实时画面播放任务 ${selectedJob.id} 的进化最佳模型（${selectedJob.policy_label || 'best'}）`);
    }
  };

  const sceneOptions = useMemo(() => {
    const list = twins.map((p) => ({ id: p.id, name: `${p.name}${p.is_active ? '（当前激活）' : ''}` }));
    if (!list.some((s) => s.id === 'default_lab_twin')) {
      list.unshift({ id: 'default_lab_twin', name: '内置默认实验室场景 default_lab_twin' });
    }
    if (sceneId && !list.some((s) => s.id === sceneId)) {
      list.push({ id: sceneId, name: sceneId });
    }
    return list;
  }, [twins, sceneId]);

  const modeOptions = useMemo(
    () => (MODE_OPTIONS.some((o) => o.value === mode) ? MODE_OPTIONS : [...MODE_OPTIONS, { value: mode, label: `${mode}（后端支持）` }]),
    [mode],
  );
  const diffOptions = useMemo(
    () => (DIFF_OPTIONS.some((o) => o.value === difficulty) ? DIFF_OPTIONS : [...DIFF_OPTIONS, { value: difficulty, label: difficulty }]),
    [difficulty],
  );

  const hist = useMemo(() => {
    const arr = Array.isArray(selectedJob?.history) ? selectedJob!.history.filter((h) => h && typeof h.gen === 'number') : [];
    return [...arr].sort((a, b) => a.gen - b.gen);
  }, [selectedJob]);
  const baselineSr = numOrUndef(selectedJob?.baseline?.heldout_sr);
  const bestSr = numOrUndef(selectedJob?.best?.heldout_sr)
    ?? (hist.length ? numOrUndef(hist[hist.length - 1].heldout_sr) : undefined);
  const gain = baselineSr !== undefined && bestSr !== undefined ? (bestSr - baselineSr) * 100 : undefined;
  const curGen = selectedJob?.current_gen ?? (hist.length ? hist[hist.length - 1].gen : 0);
  const totalGen = selectedJob?.generations ?? 0;
  const progressPct = typeof selectedJob?.progress === 'number'
    ? selectedJob.progress
    : (totalGen > 0 ? (Number(curGen) / totalGen) * 100 : 0);

  const liveJobLabel = liveJobId
    ? (jobs.find((j) => j.id === liveJobId)?.name || liveJobId)
    : '自动（后端默认最佳模型）';
  const activeSceneName = twins.find((p) => p.id === activeTwinId)?.name
    || (activeTwinId === 'default_lab_twin' ? '内置默认实验室场景' : activeTwinId);
  const liveStreamSrc = `${assetUrl('/api/sim/live.mjpeg')}?t=${streamNonce}`;

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">自进化仿真工作室 · RSI 训练与实时观察</h2>
          <p className="page-desc">用自然语言描述任务，在 MuJoCo 物理引擎里运行 RSI 自进化训练：右侧实时画面观察机械臂动作（支持进化前后左右分屏对比），下方曲线对比初始基线与进化后最佳模型在隔离验证集上的成功率。</p>
        </div>
        <span className="badge badge-info">MuJoCo 物理引擎实时渲染</span>
      </div>

      {pageErr && <div className="notice notice-err">{pageErr}</div>}
      {pageNotice && <div className="notice">{pageNotice}</div>}

      <div className="evo-layout">
        {/* 左栏：模型与任务配置 */}
        <div className="card">
          <div className="card-title">模型与任务配置</div>
          <label className="field">
            <span className="field-label">自然语言任务描述 task_nl</span>
            <textarea value={taskNl} onChange={(e) => setTaskNl(e.target.value)} rows={3} placeholder={DEFAULT_TASK_NL} />
          </label>
          <div style={{ border: '1px solid var(--border)', borderRadius: 10, padding: 12, background: 'var(--bg-soft)', marginBottom: 12 }}>
            <div className="row" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
              <b className="small">自适应策略模型与分层结构</b>
              <button type="button" className="btn btn-sm btn-ghost" onClick={() => setMMgrOpen(true)}>管理 LLM</button>
            </div>
            <label className="field">
              <span className="field-label">策略模型 policy_model</span>
              <select value={tAdv.policy_model} onChange={(e) => {
                const v = e.target.value;
                setTAdv((p) => ({ ...p, policy_model: v }));
                setMode(v === 'skill_fsm' ? 'skill_params' : 'mlp_es');
              }}>
                {(Object.keys(tCatalog.policy_models).length ? Object.entries(tCatalog.policy_models) : [
                  ['skill_fsm', { label: '可解释技能状态机策略（8 物理参数，默认）' }],
                  ['mlp_16', { label: '小型 MLP 策略（27→16→5）' }],
                  ['mlp_32', { label: '中型 MLP 策略（27→32→5，ES 进化）' }],
                ] as Array<[string, { label: string }]>).map(([k, v]) => (
                  <option key={k} value={k}>{v.label}{k === 'skill_fsm' ? '（默认）' : ''}</option>
                ))}
              </select>
              {tCatalog.policy_models[tAdv.policy_model]?.desc && (
                <span className="small muted" style={{ lineHeight: 1.45 }}>{tCatalog.policy_models[tAdv.policy_model].desc}</span>
              )}
            </label>
            <label className="field">
              <span className="field-label">分层结构 hierarchy</span>
              <select value={tAdv.hierarchy} onChange={(e) => setTAdv((p) => ({ ...p, hierarchy: e.target.value }))}>
                {(Object.keys(tCatalog.hierarchies).length ? Object.entries(tCatalog.hierarchies) : [
                  ['flat', { label: '单层端到端结构' }],
                  ['two_level', { label: '两层分层 Harness（默认推荐）' }],
                  ['three_level', { label: '三层语言规划（Token → 子目标 → 控制）' }],
                ] as Array<[string, { label: string }]>).map(([k, v]) => (
                  <option key={k} value={k}>{v.label}{k === 'two_level' ? '（默认推荐）' : ''}</option>
                ))}
              </select>
              {tCatalog.hierarchies[tAdv.hierarchy]?.desc && (
                <span className="small muted" style={{ lineHeight: 1.45 }}>{tCatalog.hierarchies[tAdv.hierarchy].desc}</span>
              )}
            </label>
            {tAdv.hierarchy !== 'flat' && (
              <label className="field">
                <span className="field-label">子目标调制强度 subgoal_prior_scale（{tAdv.subgoal_prior_scale}）</span>
                <input type="range" min={0.05} max={0.5} step={0.05} value={tAdv.subgoal_prior_scale} onChange={(e) => setTAdv((p) => ({ ...p, subgoal_prior_scale: Number(e.target.value) }))} />
              </label>
            )}
            <label className="row" style={{ gap: 8, marginBottom: 8, cursor: 'pointer' }}>
              <input type="checkbox" checked={tAdv.training_llm_enabled} onChange={(e) => setTAdv((p) => ({ ...p, training_llm_enabled: e.target.checked }))} />
              <span className="small">训练开始时调用训练 LLM 生成初始参数先验（超时自动回退，可对比消融）</span>
            </label>
            <label className="field">
              <span className="field-label">训练环节 LLM（训练先验/失败分析 + 下方训练交互助手）</span>
              <select value={tAdv.training_llm_profile_id} onChange={(e) => setTAdv((p) => ({ ...p, training_llm_profile_id: e.target.value }))}>
                {llmProfiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                {tAdv.training_llm_profile_id && !llmProfiles.some((p) => p.id === tAdv.training_llm_profile_id) && (
                  <option value={tAdv.training_llm_profile_id}>{tAdv.training_llm_profile_id}</option>
                )}
              </select>
            </label>
            <div className="row" style={{ gap: 6 }}>
              <button type="button" className="btn btn-sm btn-ghost" style={{ border: '1px solid var(--border)' }} disabled={presetBusy} onClick={() => applyQuickPreset('balanced_default')}>预设：默认平衡</button>
              <button type="button" className="btn btn-sm btn-ghost" style={{ border: '1px solid var(--border)' }} disabled={presetBusy} onClick={() => applyQuickPreset('deep_llm')}>预设：三层大模型参与</button>
              <button type="button" className="btn btn-sm btn-ghost" style={{ border: '1px solid var(--border)' }} disabled={presetBusy} onClick={() => applyQuickPreset('fast_pure')}>预设：极速纯算法</button>
            </div>
          </div>
          <label className="field">
            <span className="field-label">训练场景（来自建模工坊的已完成孪生场景）</span>
            <select value={sceneId} onChange={(e) => setSceneId(e.target.value)}>
              {sceneOptions.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
            </select>
          </label>
          <label className="field">
            <span className="field-label">任务难度 difficulty</span>
            <select value={difficulty} onChange={(e) => setDifficulty(e.target.value)}>
              {diffOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </label>
          <div className="form-grid">
            <label className="field">
              <span className="field-label">训练代数 generations</span>
              <input type="number" min={1} step={1} value={generations} onChange={(e) => setGenerations(e.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">每代候选数 pop_size</span>
              <input type="number" min={2} step={1} value={popSize} onChange={(e) => setPopSize(e.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">独立验证种子数 heldout_seeds</span>
              <input type="number" min={1} step={1} value={heldoutSeeds} onChange={(e) => setHeldoutSeeds(e.target.value)} />
            </label>
            <label className="field">
              <span className="field-label">变异尺度 mutation_scale</span>
              <input type="number" min={0} step={0.01} value={mutationScale} onChange={(e) => setMutationScale(e.target.value)} />
            </label>
          </div>
          <div className="row mb-12" style={{ gap: 8 }}>
            <button type="button" className="btn btn-sm" onClick={saveDefaultConfig} disabled={savingCfg}>
              {savingCfg ? '保存中…' : '保存为默认配置'}
            </button>
            <button type="button" className="btn btn-sm" onClick={restoreDefaultConfig} disabled={savingCfg}>恢复默认配置</button>
          </div>

          <div className="collapse-box">
            <button type="button" className="collapse-head" onClick={() => setParamsOpen((v) => !v)}>
              <span>{paramsOpen ? '▾' : '▸'} 物理技能初始参数（policy_params · {Object.keys(policyParams).length} 项）</span>
              <span className="small muted">{paramsOpen ? '收起' : '展开修改'}</span>
            </button>
            {paramsOpen && (
              <div className="param-grid">
                {Object.keys(policyParams).length === 0 && <div className="small muted">当前配置没有可编辑的参数</div>}
                {Object.entries(policyParams).map(([k, v]) => (
                  <label key={k} className="param-item">
                    <span className="mono small">{k}</span>
                    <input
                      type="number"
                      step={0.01}
                      value={v}
                      onChange={(e) => setPolicyParams((m) => ({ ...m, [k]: e.target.value }))}
                    />
                  </label>
                ))}
              </div>
            )}
          </div>

          <button type="button" className="btn btn-primary btn-block btn-lg mt-12" onClick={startTraining} disabled={starting}>
            {starting ? (<><span className="spin" /> 正在创建训练任务…</>) : '启动 RSI 自进化训练'}
          </button>
        </div>

        {/* 右栏：实时画面 + 进化曲线 */}
        <div className="evo-col">
          {/* 实时仿真画面 */}
          <div className="card">
            <div className="card-title">
              <span>实时仿真画面（MuJoCo 物理引擎实时渲染）</span>
              <span className="row" style={{ gap: 8 }}>
                <span className="badge badge-info">画面模式：{liveModeLabel(liveMode)}</span>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => { setStreamStatus('connecting'); streamStatusRef.current = 'connecting'; setStreamNonce(Date.now()); }}
                >重连画面</button>
              </span>
            </div>
            {liveErr && <div className="notice notice-err">{liveErr}</div>}
            {liveNotice && <div className="notice">{liveNotice}</div>}

            <div className="live-frame">
              <img
                key={`live-${streamNonce}`}
                className="live-img"
                src={liveStreamSrc}
                alt="MuJoCo 实时仿真画面"
                onLoad={() => setStreamStatus('live')}
                onError={() => setStreamStatus('error')}
              />
              {liveState && (
                <div className="live-hud">
                  <div><span className="hud-k">状态</span> {liveState.status_text || '—'}</div>
                  <div className="hud-row">
                    <span><span className="hud-k">模型</span> {liveState.policy_label || '—'}</span>
                    <span><span className="hud-k">实时 SR</span> {pct(liveState.live_sr)}</span>
                    <span><span className="hud-k">步/回合</span> {liveState.step ?? '—'} / {liveState.episode ?? '—'}</span>
                  </div>
                  <div>
                    <span className="hud-k">TCP</span> {fmtVec(liveState.tcp_pos)}
                    <span className="hud-k" style={{ marginLeft: 8 }}>夹爪</span>{' '}
                    {typeof liveState.grip === 'number' ? liveState.grip.toFixed(2) : '—'}
                  </div>
                </div>
              )}
              {streamStatus !== 'live' && (
                <div className="live-overlay">
                  {streamStatus === 'connecting' ? (
                    <>
                      <span className="spin" />
                      <div style={{ fontWeight: 700 }}>正在连接实时画面…</div>
                      <div className="small">首次连接需要后端渲染首帧，可能需要几秒；如长时间无画面请点击下方「重连实时画面」</div>
                    </>
                  ) : (
                    <>
                      <div style={{ fontWeight: 700 }}>实时画面连接断开</div>
                      <div className="small">后端仿真服务可能正在重启或暂不可用</div>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => { setStreamStatus('connecting'); streamStatusRef.current = 'connecting'; setStreamNonce(Date.now()); }}
                      >重连实时画面</button>
                    </>
                  )}
                </div>
              )}
            </div>

            <div className="live-controls">
              <div className="live-ctl-row">
                <span className="seg-label">相机</span>
                <div className="seg">
                  <button
                    type="button"
                    className={`btn btn-sm ${cam === 'persp' ? 'btn-primary' : ''}`}
                    onClick={() => applyLiveCfg({ camera: 'persp' }, '相机已切换到透视视角 persp')}
                  >透视 persp</button>
                  <button
                    type="button"
                    className={`btn btn-sm ${cam === 'topcam' ? 'btn-primary' : ''}`}
                    onClick={() => applyLiveCfg({ camera: 'topcam' }, '相机已切换到俯视视角 topcam')}
                  >俯视 topcam</button>
                </div>
              </div>
              <div className="live-ctl-row">
                <span className="seg-label">播放速度</span>
                <div className="seg">
                  {[0.5, 1, 2].map((sp) => (
                    <button
                      key={sp}
                      type="button"
                      className={`btn btn-sm ${speed === sp ? 'btn-primary' : ''}`}
                      onClick={() => applyLiveCfg({ speed: sp }, `播放速度已设为 ${sp}x`)}
                    >{sp}x</button>
                  ))}
                </div>
              </div>
              <div className="live-ctl-row">
                <span className="seg-label">观察对象</span>
                <div className="seg">
                  <button
                    type="button"
                    className={`btn btn-sm ${liveMode === 'best' ? 'btn-primary' : ''}`}
                    onClick={() => applyLiveCfg({ mode: 'best' }, '实时画面已切换到进化后最佳模型 best')}
                  >进化后最佳模型 best</button>
                  <button
                    type="button"
                    className={`btn btn-sm ${liveMode === 'baseline' ? 'btn-primary' : ''}`}
                    onClick={() => applyLiveCfg({ mode: 'baseline' }, '实时画面已切换到初始基线模型 baseline')}
                  >初始基线模型 baseline</button>
                  <button
                    type="button"
                    className={`btn btn-sm ${liveMode === 'compare' ? 'btn-compare-active' : 'btn-compare'}`}
                    onClick={() => applyLiveCfg({ mode: 'compare' }, '已进入左右分屏对比：左侧为初始基线模型，右侧为进化后最佳模型')}
                  >◧ 分屏对比（进化前后效果）</button>
                </div>
              </div>
              <div className="live-ctl-row">
                <span className="seg-label">场景联动</span>
                <div className="seg">
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => applyLiveCfg({ scene_id: activeTwinId }, `实时画面已跟随当前激活场景：${activeSceneName}`)}
                  >跟随当前激活场景：{activeSceneName}</button>
                </div>
              </div>
              <div className="small muted">
                当前画面模型来源：<b>{liveJobLabel}</b>
                {liveMode === 'compare'
                  ? ' · 分屏对比模式：左为初始基线，右为所选任务的进化最佳模型'
                  : liveMode === 'baseline'
                    ? ' · 正在观察初始基线模型'
                    : ' · 正在观察进化后最佳模型'}
              </div>
            </div>
          </div>

          {/* 进化曲线与指标 */}
          <div className="card">
            <div className="card-title">
              <span>进化曲线与指标</span>
              <span className="row" style={{ gap: 8 }}>
                {selectedJob && (
                  <span className={`badge ${JOB_STATUS_BADGE[selectedJob.status] || ''}`}>
                    {JOB_STATUS_TEXT[selectedJob.status] || selectedJob.status}
                  </span>
                )}
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    loadJobs(false);
                    if (selectedJobId) {
                      getEvolveJob(selectedJobId).then((r) => { if (r && r.job) setJobDetail(r.job); }).catch(() => {});
                    }
                  }}
                >刷新</button>
              </span>
            </div>
            {curveErr && <div className="notice notice-err">{curveErr}</div>}
            {curveNotice && <div className="notice">{curveNotice}</div>}
            <label className="field">
              <span className="field-label">选择训练任务（进行中的任务每 2 秒自动刷新曲线）</span>
              <select
                value={selectedJobId}
                onChange={(e) => {
                  const v = e.target.value;
                  setSelectedJobId(v);
                  setCurveNotice('');
                  setCurveErr('');
                  // 选中已完成训练任务时，把它的 job_id 同步给实时画面，让画面跑的就是所选模型
                  const j = jobs.find((x) => x.id === v);
                  if (j && (j.status === 'done' || j.status === 'stopped')) {
                    applyLiveCfg({ job_id: j.id, mode: 'best' }, `实时画面已同步切换到任务「${j.name || j.id}」的进化最佳模型`);
                  }
                }}
              >
                {jobs.length === 0 && <option value="">暂无训练任务</option>}
                {jobs.map((j) => (
                  <option key={j.id} value={j.id}>
                    {j.name || j.id} · {JOB_STATUS_TEXT[j.status] || j.status} · {fmtDateTime(j.created_at)}
                  </option>
                ))}
              </select>
            </label>

            {!selectedJob && (
              <div className="muted small mb-12">
                还没有训练任务：在左侧配置好参数后点击「启动 RSI 自进化训练」，或选择已有任务查看曲线与实时画面。
              </div>
            )}

            {selectedJob && (
              <>
                <div className="grid-4 mb-16 evo-kpis">
                  <div className="card kpi-card">
                    <div className="kpi-label">初始基线验证成功率</div>
                    <div className="kpi-value sm">{pct(baselineSr)}</div>
                    <div className="kpi-sub">隔离验证集 · 进化前</div>
                  </div>
                  <div className="card kpi-card">
                    <div className="kpi-label">当前最佳验证成功率</div>
                    <div className="kpi-value sm text-ok">{pct(bestSr)}</div>
                    <div className="kpi-sub">隔离验证集 · 进化后最佳</div>
                  </div>
                  <div className="card kpi-card">
                    <div className="kpi-label">相对提升（百分点）</div>
                    <div className={`kpi-value sm ${gain === undefined ? '' : gain > 0 ? 'text-ok' : gain < 0 ? 'text-err' : ''}`}>
                      {gain === undefined ? '—' : `${gain > 0 ? '+' : ''}${gain.toFixed(1)} pp`}
                    </div>
                    <div className="kpi-sub">最佳 − 基线</div>
                  </div>
                  <div className="card kpi-card">
                    <div className="kpi-label">训练进度</div>
                    <div className="kpi-value sm">{curGen} / {totalGen || '—'}</div>
                    <div className="kpi-sub">已完成 {(Number(progressPct) || 0).toFixed(0)}%</div>
                  </div>
                </div>

                <div className="evo-chart-wrap">
                  <EvoChart job={selectedJob} />
                </div>

                <div className="row mt-12 mb-12" style={{ gap: 8 }}>
                  <button type="button" className="btn btn-sm btn-primary" onClick={playOnLive}>在实时画面播放此模型</button>
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    onClick={stopTraining}
                    disabled={selectedJob.status !== 'running' || stopping}
                  >{stopping ? '正在停止…' : '停止训练'}</button>
                  <a className="btn btn-sm" href={assetUrl(`/api/evolve/jobs/${selectedJob.id}/export`)} download>
                    下载模型与训练报告 zip
                  </a>
                  {onNavigate && selectedJob.status === 'done' && (
                    <button type="button" className="btn btn-sm" onClick={() => onNavigate('deploy')}>
                      用此模型生成真机部署包 →
                    </button>
                  )}
                </div>

                <div className="section-head">
                  <h4 className="section-title">每代训练数据（{hist.length} 代）</h4>
                  <span className="small muted">最新一代在最上方，可滚动查看</span>
                </div>
                <div className="table-wrap evo-hist">
                  <table className="tbl tbl-compact">
                    <thead>
                      <tr>
                        <th>代数 gen</th>
                        <th>训练池 SR train_sr</th>
                        <th>隔离验证 SR heldout_sr</th>
                        <th>平均 reward</th>
                      </tr>
                    </thead>
                    <tbody>
                      {hist.length === 0 && <tr><td colSpan={4} className="muted">暂无数据</td></tr>}
                      {[...hist].reverse().map((h, idx) => (
                        <tr key={`${h.gen}-${idx}`}>
                          <td className="mono">{h.gen}</td>
                          <td>{pct(h.train_sr)}</td>
                          <td className="text-ok">{pct(h.heldout_sr)}</td>
                          <td className="mono">{numOrUndef(h.mean_reward) !== undefined ? Number(h.mean_reward).toFixed(2) : '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {selectedJob.error && (
                  <div className="notice notice-err mt-12">训练任务错误：{selectedJob.error}</div>
                )}
                {(selectedJob.policy_model || selectedJob.hierarchy) && (
                  <div className="row mt-12" style={{ gap: 6, marginTop: 12 }}>
                    {selectedJob.policy_model && <span className="badge badge-info">策略模型：{selectedJob.policy_model}</span>}
                    {selectedJob.hierarchy && <span className="badge badge-info">分层：{selectedJob.hierarchy}</span>}
                    {selectedJob.llm_assist && selectedJob.llm_assist.enabled && (
                      <span className={`badge ${selectedJob.llm_assist.status === 'applied' ? 'badge-ok' : 'badge-warn'}`}>
                        训练 LLM：{selectedJob.llm_assist.status}
                      </span>
                    )}
                  </div>
                )}
                {selectedJob.policy_label && (
                  <div className="small muted mt-12">当前展示模型标签：{selectedJob.policy_label}</div>
                )}
              </>
            )}
          </div>
        </div>
      </div>
      <ScopedCopilotCard scope="training" />
      <LLMManagerModal open={mMgrOpen} onClose={() => setMMgrOpen(false)} profiles={llmProfiles} onProfilesChanged={(items) => setLlmProfiles(items)} />
    </div>
  );
}
