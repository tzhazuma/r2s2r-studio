export interface GpuInfo {
  index: number;
  name: string;
  total_mib: number;
  used_mib: number;
  free_mib: number;
  util_pct: number;
}

export interface ProbeResult {
  ok: boolean;
  host_id: string;
  latency_ms?: number;
  hostname?: string;
  uname?: string;
  gpus?: GpuInfo[];
  mem_total_mb?: number;
  mem_avail_mb?: number;
  disk_free_mb?: number;
  error?: string | null;
}

export type AuthType = 'agent' | 'key' | 'password';

export interface HostItem {
  id: string;
  name: string;
  host: string;
  port: number;
  username: string;
  auth_type: AuthType;
  key_path: string;
  fallback_ids: string[];
  note: string;
  connect_timeout_s: number;
  has_session_password: boolean;
}

export interface JobItem {
  id: string;
  preset: string;
  summary?: string;
  host_id: string;
  used_host_id?: string | null;
  fallback_used: boolean;
  status: string;
  params: Record<string, unknown>;
  created_at?: number;
  started_at?: number | null;
  ended_at?: number | null;
  exit_code?: number | null;
  result?: Record<string, any> | null;
  error?: string | null;
  logs?: string[];
}

export interface BenchRecord {
  id: number;
  engine: string;
  model: string;
  host_label: string;
  config_label: string;
  params: Record<string, any>;
  decode_tok_s?: number | null;
  prefill_tok_s?: number | null;
  ttft_s?: number | null;
  vram_gb?: number | null;
  repair_sem_acc?: number | null;
  source: string;
  created_at: number;
}

export interface Scenario {
  id: string;
  title: string;
  user: string;
  instruction: string;
  candidate_dsl: string;
  gt: string;
}

export interface PlanResponse {
  model_only: string;
  final_dsl: string;
  before_parse: ParseInfo;
  after_parse: ParseInfo;
  diff_changed: boolean;
  model_only_eval: EvalInfo | null;
  with_rule_eval: EvalInfo | null;
  generation?: { url: string; model: string; wall_s: number; raw: string } | null;
}

export interface ParseInfo {
  syntax_ok: boolean;
  errors: string[];
  chain_errors?: string[];
  invariants: { holder_chain_ok: boolean; envelope_ok: boolean };
}

export interface EvalInfo {
  syntax_ok: boolean;
  semantic_ok: boolean;
  reason: string;
}
