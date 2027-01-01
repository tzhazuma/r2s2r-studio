import { api, apiGet, apiPost, apiPut } from './api';

/** 拼接后端资源地址（用于 <img> 的 MJPEG 流、预览图与下载链接等不经过 fetch 的场景） */
export function assetUrl(path: string): string {
  if (!path) return path;
  try {
    const base = localStorage.getItem('r2s2r_api_base') || '';
    if (base) return base.replace(/\/+$/, '') + path;
  } catch {
    /* ignore storage errors */
  }
  return path;
}

export function fmtDateTime(t?: number | null): string {
  if (!t) return '—';
  return new Date(t * 1000).toLocaleString('zh-CN', { hour12: false });
}

/* ======================= 1. Real2Sim 自动建模 ======================= */

export interface TwinObject {
  name: string;
  label?: string;
  pos: [number, number, number];
  size: [number, number, number];
  rgba: [number, number, number, number];
}

export interface TwinStats {
  frames?: number;
  objects_found?: number;
  calibrated?: boolean;
  method?: string;
  [key: string]: any;
}

export interface TwinProject {
  id: string;
  name: string;
  description?: string;
  status: 'running' | 'done' | 'failed' | string;
  progress?: number;
  stage_text?: string;
  created_at?: number;
  is_active?: boolean;
  stats?: TwinStats;
  objects?: TwinObject[];
  bases?: { baseL?: number[]; baseR?: number[]; [key: string]: number[] | undefined };
  previews?: { persp?: string; top?: string; overlay?: string };
  download_url?: string;
  xml_url?: string;
  usd_url?: string;
  table_size?: [number, number];
  error?: string | null;
}

export interface TwinObjectUpdate {
  name: string;
  pos?: [number, number, number];
  size?: [number, number, number];
  rgba?: [number, number, number, number];
  label?: string;
}

export interface TwinObjectAdd {
  name: string;
  pos: [number, number, number];
  size: [number, number, number];
  rgba: [number, number, number, number];
  label?: string;
}

export interface TwinObjectsPatch {
  update?: TwinObjectUpdate[];
  add?: TwinObjectAdd[];
  remove?: string[];
  container_pos?: [number, number];
}

export function listTwinProjects() {
  return apiGet<{ items: TwinProject[] }>('/api/twin/projects');
}

export function createTwinProject(form: FormData) {
  return api<{ project: TwinProject }>('/api/twin/projects', { method: 'POST', body: form });
}

export function getTwinProject(pid: string) {
  return apiGet<{ project: TwinProject }>(`/api/twin/${encodeURIComponent(pid)}`);
}

export function updateTwinObjects(pid: string, patch: TwinObjectsPatch) {
  return apiPost<{ project: TwinProject }>(`/api/twin/${encodeURIComponent(pid)}/objects`, patch);
}

export function selectTwinProject(pid: string) {
  return apiPost<{ ok: boolean; active_id: string }>(`/api/twin/${encodeURIComponent(pid)}/select`, {});
}

export function getActiveTwin() {
  return apiGet<{ active_id: string; project: TwinProject }>('/api/twin/active');
}

/* ======================= 2. 仿真 RSI 自进化与实时画面 ======================= */

export interface EvolveConfig {
  mode: string;
  difficulty: string;
  generations: number;
  pop_size: number;
  heldout_seeds: number;
  mutation_scale: number;
  policy_params: Record<string, number>;
  [key: string]: any;
}

export interface EvolveHistoryPoint {
  gen: number;
  train_sr?: number;
  heldout_sr?: number;
  mean_reward?: number;
  best_reward?: number;
}

export interface EvolveJob {
  id: string;
  name?: string;
  policy_model?: string;
  hierarchy?: string;
  llm_assist?: Record<string, any>;
  status: 'running' | 'done' | 'stopped' | 'failed' | string;
  mode?: string;
  scene_id?: string;
  task_nl?: string;
  difficulty?: string;
  generations?: number;
  pop_size?: number;
  current_gen?: number;
  progress?: number;
  created_at?: number;
  updated_at?: number;
  baseline?: { heldout_sr?: number; mean_reward?: number };
  best?: { heldout_sr?: number; train_sr?: number; mean_reward?: number; params?: Record<string, number> };
  history?: EvolveHistoryPoint[];
  policy_label?: string;
  error?: string | null;
}

export interface EvolveJobCreateBody {
  name?: string;
  policy_model?: string;
  hierarchy?: string;
  training_llm_enabled?: boolean;
  training_llm_profile_id?: string;
  subgoal_prior_scale?: number;
  scene_id?: string;
  task_nl?: string;
  mode?: string;
  difficulty?: string;
  generations?: number;
  pop_size?: number;
  heldout_seeds?: number;
  mutation_scale?: number;
  policy_params?: Record<string, number>;
  focus_hint?: string;
}

export interface LiveState {
  frame_seq?: number;
  mode?: string;
  camera?: string;
  speed?: number;
  job_id?: string | null;
  scene_id?: string | null;
  policy_label?: string;
  step?: number;
  episode?: number;
  live_sr?: number;
  best_heldout_sr?: number;
  baseline_sr?: number;
  tcp_pos?: [number, number, number];
  block_pos?: [number, number, number];
  basket_pos?: [number, number, number];
  grip?: number;
  status_text?: string;
}

export interface LiveConfigBody {
  camera?: 'persp' | 'topcam';
  speed?: number;
  mode?: 'best' | 'baseline' | 'compare';
  job_id?: string | null;
  scene_id?: string | null;
}

export function getDefaultEvolveConfig() {
  return apiGet<{ config: EvolveConfig }>('/api/evolve/default-config');
}

export function putDefaultEvolveConfig(payload: { config: EvolveConfig } | Partial<EvolveConfig>) {
  return apiPut<{ config: EvolveConfig }>('/api/evolve/default-config', payload);
}

export function listEvolveJobs() {
  return apiGet<{ items: EvolveJob[] }>('/api/evolve/jobs');
}

export function createEvolveJob(body: EvolveJobCreateBody) {
  return apiPost<{ job: EvolveJob }>('/api/evolve/jobs', body);
}

export function getEvolveJob(jid: string) {
  return apiGet<{ job: EvolveJob }>(`/api/evolve/jobs/${encodeURIComponent(jid)}`);
}

export function stopEvolveJob(jid: string) {
  return apiPost<{ job: EvolveJob }>(`/api/evolve/jobs/${encodeURIComponent(jid)}/stop`, {});
}

export function getLiveState() {
  return apiGet<LiveState>('/api/sim/live/state');
}

export function postLiveConfig(patch: LiveConfigBody) {
  return apiPost<LiveState>('/api/sim/live/config', patch);
}

/* ======================= 3. 后端交互 Agent ======================= */

export interface AgentProfile {
  id: string;
  name: string;
  kind: 'api' | 'local' | string;
  base_url: string;
  model: string;
  has_key?: boolean;
  has_headers?: boolean;
  builtin?: boolean;
  transport?: 'http' | 'ssh' | string;
  ssh_host_id?: string;
  vision_capable?: boolean;
  context_tokens?: number;
  extra_body?: Record<string, any> | null;
  reasoning_effort?: string | null;
  note?: string;
}

export interface AgentProfileInput {
  name?: string;
  kind?: string;
  base_url?: string;
  model?: string;
  api_key?: string;
  extra_headers?: Record<string, string>;
  transport?: 'http' | 'ssh' | string;
  ssh_host_id?: string;
  vision_capable?: boolean;
  context_tokens?: number;
  extra_body?: Record<string, any> | string | null;
  reasoning_effort?: string | null;
  note?: string;
}

export interface AgentTestResult {
  ok: boolean;
  latency_ms?: number;
  model?: string;
  reply_preview?: string;
  error?: string;
}

export interface AgentToolCall {
  name: string;
  args?: any;
  ok: boolean;
  result_summary?: string;
}

export interface AgentChatSnapshot {
  active_twin?: string;
  running_jobs?: number;
  best_job_sr?: number | null;
}

export interface AgentChatRequest {
  message: string;
  profile_id?: string;
  session_id?: string;
  scope?: 'copilot' | 'modeling' | 'training' | string;
  images?: string[];
}

export interface AgentChatResponse {
  reply: string;
  session_id?: string;
  model_used?: string;
  tool_calls?: AgentToolCall[];
  snapshot?: AgentChatSnapshot;
  profile_id?: string;
  profile_name?: string;
  scope?: string;
  fallback_from?: string | null;
}

export function listAgentProfiles() {
  return apiGet<{ items: AgentProfile[] }>('/api/agent/profiles');
}

export function createAgentProfile(body: AgentProfileInput) {
  return apiPost<{ profile: AgentProfile }>('/api/agent/profiles', body);
}

export function updateAgentProfile(pid: string, body: AgentProfileInput) {
  return apiPut<{ profile: AgentProfile }>(`/api/agent/profiles/${encodeURIComponent(pid)}`, body);
}

export function testAgent(profileId: string) {
  return apiPost<AgentTestResult>('/api/agent/test', { profile_id: profileId });
}

export function chatAgent(body: AgentChatRequest) {
  return api<AgentChatResponse>('/api/agent/chat', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

/* ======================= 4. 真机部署与反馈闭环 ======================= */

export interface DeployPackage {
  id: string;
  job_id?: string;
  scene_id?: string;
  robot_type: string;
  control_hz: number;
  force_limit_n: number;
  safety_harness: boolean;
  created_at?: number;
  download_url?: string;
  status?: string;
}

export interface DeployPackageCreateBody {
  job_id?: string;
  scene_id?: string;
  robot_type?: string;
  control_hz?: number;
  force_limit_n?: number;
  safety_harness?: boolean;
}

export interface PreflightResult {
  ok: boolean;
  report?: Record<string, any>;
  raw_tail?: string;
  error?: string | null;
}

export interface DispatchResult {
  ok: boolean;
  mode?: string;
  output_tail?: string;
  error?: string | null;
}

export interface DeployFeedbackInput {
  success: boolean;
  failure_reason?: string | null;
  notes?: string;
  records?: any[];
}

export interface FeedbackItem {
  id?: string;
  timestamp?: number | string;
  source?: string;
  success?: boolean;
  failure_reason?: string | null;
  notes?: string;
  records_count?: number;
  [key: string]: any;
}

export interface FeedbackSummary {
  total?: number;
  success_rate?: number;
  top_failure?: string | null;
}

export interface ReoptimizeResult {
  job?: EvolveJob;
  feedback_summary?: FeedbackSummary;
  adjustment_notes?: string[];
}

export function listDeployPackages() {
  return apiGet<{ items: DeployPackage[] }>('/api/deploy/packages');
}

export function createDeployPackage(body: DeployPackageCreateBody) {
  return apiPost<{ package: DeployPackage }>('/api/deploy/packages', body);
}

export function preflightDeploy(body: { package_id: string; host_id: string }) {
  return apiPost<PreflightResult>('/api/deploy/preflight', body);
}

export function dispatchDeploy(body: { package_id: string; host_id: string; confirm: boolean; mode: string }) {
  return apiPost<DispatchResult>('/api/deploy/dispatch', body);
}

export function stopDeploy(hostId: string) {
  return apiPost<{ ok: boolean }>('/api/deploy/stop', { host_id: hostId });
}

export function listDeployFeedback() {
  return apiGet<{ items: FeedbackItem[]; summary?: FeedbackSummary }>('/api/deploy/feedback');
}

export function postDeployFeedback(body: DeployFeedbackInput) {
  return apiPost<{ item?: FeedbackItem; summary?: FeedbackSummary }>('/api/deploy/feedback', body);
}

export function reoptimizeDeploy(body: { generations?: number; pop_size?: number; generations_note?: string }) {
  return apiPost<ReoptimizeResult>('/api/deploy/reoptimize', body);
}


/* ======================= 5. 统一模型 / 分层 / 作用域 LLM 配置 ======================= */

export interface ModelOptionItem {
  label: string;
  desc?: string;
  mode?: string;
}

export interface ModelingModelCfg {
  model_engine: string;
  calibration_mode: string;
  primitive_type: string;
  llm_profile_id: string;
  vlm_max_frames?: number;
  [key: string]: any;
}

export interface TrainingModelCfg {
  policy_model: string;
  hierarchy: string;
  mode?: string;
  training_llm_enabled: boolean;
  training_llm_profile_id: string;
  subgoal_prior_scale?: number;
  [key: string]: any;
}

export interface ModelConfigData {
  modeling: ModelingModelCfg;
  training: TrainingModelCfg;
  llm_scopes: { copilot: string; modeling: string; training: string };
  options: {
    model_engines: Record<string, ModelOptionItem>;
    calibration_modes: Record<string, string>;
    primitive_types: Record<string, string>;
    policy_models: Record<string, ModelOptionItem>;
    hierarchies: Record<string, ModelOptionItem>;
    scopes: Record<string, string>;
  };
  presets: Record<string, { label: string; desc: string }>;
}

export interface ModelConfigResponse {
  config: ModelConfigData;
  llm_profiles: AgentProfile[];
}

export function getModelConfig() {
  return apiGet<ModelConfigResponse>('/api/model-config');
}

export function updateModelConfig(body: Record<string, any>) {
  return apiPut<ModelConfigResponse>('/api/model-config', body);
}

export function applyModelConfigPreset(preset: string) {
  return apiPost<ModelConfigResponse>('/api/model-config/preset', { preset });
}

export interface DiscoveredEndpoint {
  profile_id: string;
  name: string;
  online: boolean;
  models: string[];
}

export function discoverModelEndpoints() {
  return apiGet<{ endpoints: DiscoveredEndpoint[] }>('/api/model-config/discover-models');
}
