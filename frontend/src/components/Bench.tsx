import React, { useEffect, useMemo, useState } from 'react';
import { apiGet, apiPost } from '../api';
import type { BenchRecord, HostItem, JobItem } from '../types';
import { BarCompare, PALETTE } from './Charts';
import JobConsole from './JobConsole';

type EngineKind = 'llamacpp' | 'vllm' | 'basalt';

const MODEL_PRESETS: Record<EngineKind, { label: string; model: string; host_id: string; llama_bin?: string; python_bin?: string; basalt_bin?: string }[]> = {
  llamacpp: [
    { label: 'Qwen3.8-27B GGUF（148 /dev/shm 内存盘）', model: '/dev/shm/tzh_148_bench/qwen38_27b.gguf', host_id: 'srv149', llama_bin: '/mnt/data/tzh_llamacpp/llama_cpp_src/build/bin/llama-server' },
    { label: 'Qwen4-35B-A3B GGUF（桌面本地）', model: '/home/fourdvlab/tzh_models/Qwen4-35B-A3B-GGUF/UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf', host_id: 'desk5090', llama_bin: '/home/fourdvlab/tzh_llama_bin/llama-server' },
    { label: 'Qwen3.8-27B GGUF（NAS 原始路径）', model: '/mnt/nas_datasets/models/qwen3.8-27b-gguf/Qwen3.8-27B-UD-Q4_K_XL.gguf', host_id: 'srv148', llama_bin: '/mnt/data/tzh_llamacpp/llama_cpp_src/build/bin/llama-server' },
  ],
  vllm: [
    { label: 'Qwen3.6-27B FP8（148 干净链接目录）', model: '/dev/shm/tzh_148_bench/qwen36_27b_fp8_clean', host_id: 'srv149', python_bin: '/home/tangzh/exp23/venv312/bin/python' },
    { label: 'Qwen3.5-4B HF（148 缓存）', model: 'Qwen/Qwen3.5-4B', host_id: 'srv148', python_bin: '/home/tangzh/exp23/venv312/bin/python' },
  ],
  basalt: [
    { label: 'Qwen4-35B-A3B NVFP4 Pack（桌面 Basalt）', model: '/home/fourdvlab/basalt_rsi/models/Qwen4-35B-A3B-NVFP4.basalt', host_id: 'desk5090', basalt_bin: '/home/fourdvlab/basalt_rsi/basalt-v0.12.0-linux-x64/bin/basalt' },
  ],
};

export default function Bench() {
  const [tab, setTab] = useState<'run' | 'compare'>('run');
  const [engine, setEngine] = useState<EngineKind>('llamacpp');
  const [hosts, setHosts] = useState<HostItem[]>([]);
  const [hostId, setHostId] = useState('srv149');
  const [allowFailover, setAllowFailover] = useState(true);
  const [label, setLabel] = useState('');
  const [model, setModel] = useState(MODEL_PRESETS.llamacpp[0].model);
  const [gpus, setGpus] = useState('0,3');
  const [port, setPort] = useState(18420);
  const [concurrency, setConcurrency] = useState(4);
  const [nCases, setNCases] = useState(12);

  // llama params
  const [llamaBin, setLlamaBin] = useState(MODEL_PRESETS.llamacpp[0].llama_bin || 'llama-server');
  const [ngl, setNgl] = useState(99);
  const [ncmoe, setNcmoe] = useState('');
  const [cmoe, setCmoe] = useState(false);
  const [nkvo, setNkvo] = useState(false);
  const [splitMode, setSplitMode] = useState('layer');
  const [kvQuant, setKvQuant] = useState(true);

  // vllm params
  const [pyBin, setPyBin] = useState('/home/tangzh/exp23/venv312/bin/python');
  const [tp, setTp] = useState(2);
  const [gmu, setGmu] = useState(0.30);
  const [cpuOff, setCpuOff] = useState(10);
  const [kvDtype, setKvDtype] = useState('fp8');
  const [maxLen, setMaxLen] = useState(4096);
  const [eager, setEager] = useState(true);

  // basalt params
  const [basaltBin, setBasaltBin] = useState(MODEL_PRESETS.basalt[0].basalt_bin || 'basalt');
  const [bKv, setBKv] = useState('int8');
  const [bCtx, setBCtx] = useState(8192);
  const [pleIo, setPleIo] = useState('direct');
  const [bGpuMode, setBGpuMode] = useState('');

  const [preview, setPreview] = useState('');
  const [previewErr, setPreviewErr] = useState('');
  const [activeJob, setActiveJob] = useState<string | null>(null);
  const [records, setRecords] = useState<BenchRecord[]>([]);
  const [filterEng, setFilterEng] = useState('all');
  const [err, setErr] = useState('');

  useEffect(() => {
    apiGet<HostItem[]>('/api/hosts').then(setHosts).catch(() => {});
    loadBench();
  }, []);

  const loadBench = () => apiGet<{ records: BenchRecord[] }>('/api/benchmarks').then((r) => setRecords(r.records)).catch(() => {});

  const switchEngine = (e: EngineKind) => {
    setEngine(e);
    const p = MODEL_PRESETS[e][0];
    setModel(p.model); setHostId(p.host_id); setLabel('');
    if (p.llama_bin) setLlamaBin(p.llama_bin);
    if (p.python_bin) setPyBin(p.python_bin);
    if (p.basalt_bin) setBasaltBin(p.basalt_bin);
  };

  const params = useMemo(() => {
    const base: Record<string, any> = { model, gpus: gpus.split(',').map((s) => Number(s.trim())).filter((n) => !isNaN(n)), port, concurrency, n_cases: nCases, label };
    if (engine === 'llamacpp') {
      return { ...base, llama_bin: llamaBin, ngl, ncmoe: ncmoe === '' ? null : Number(ncmoe), cmoe, nkvo, split_mode: splitMode, kv_quant: kvQuant };
    }
    if (engine === 'vllm') {
      return { ...base, python_bin: pyBin, tp, gpu_mem_util: gmu, cpu_offload_gb: cpuOff, kv_cache_dtype: kvDtype, max_model_len: maxLen, enforce_eager: eager };
    }
    return { ...base, basalt_bin: basaltBin, kv: bKv, max_context: bCtx, ple_io: pleIo, gpu_mode: bGpuMode || undefined, runner_python: '/usr/bin/python3' };
  }, [engine, model, gpus, port, concurrency, nCases, label, llamaBin, ngl, ncmoe, cmoe, nkvo, splitMode, kvQuant, pyBin, tp, gmu, cpuOff, kvDtype, maxLen, eager, basaltBin, bKv, bCtx, pleIo, bGpuMode]);

  useEffect(() => {
    const presetMap = { llamacpp: 'llamacpp_bench', vllm: 'vllm_bench', basalt: 'basalt_bench' } as const;
    const timer = setTimeout(() => {
      apiPost<{ preview_command: string }>('/api/jobs/preview', { preset: presetMap[engine], host_id: hostId, allow_failover: allowFailover, params })
        .then((r) => { setPreview(r.preview_command); setPreviewErr(''); })
        .catch((e) => { setPreview(''); setPreviewErr(e.message); });
    }, 260);
    return () => clearTimeout(timer);
  }, [engine, hostId, allowFailover, params]);

  const submit = async () => {
    setErr('');
    const presetMap = { llamacpp: 'llamacpp_bench', vllm: 'vllm_bench', basalt: 'basalt_bench' } as const;
    try {
      const j = await apiPost<JobItem>('/api/jobs', { preset: presetMap[engine], host_id: hostId, allow_failover: allowFailover, params });
      setActiveJob(j.id);
    } catch (e: any) { setErr(e.message); }
  };

  const shown = filterEng === 'all' ? records : records.filter((r) => r.engine.toLowerCase().includes(filterEng));
  const topForChart = shown.slice(-12);

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">多引擎大模型推理优化工作室</h2>
          <p className="page-desc">支持 llama.cpp（GGUF 专家/层卸载、KV 卸载）、vLLM（TP 张量并行 + CPU 权重卸载 + KV 量化）与 Basalt（Blackwell MoE 专家 VRAM/RAM 拆分 + PLE 放置）远程基准下发。</p>
        </div>
        <div className="tabs" style={{ border: 'none', margin: 0, padding: 0 }}>
          <button className={`tab ${tab === 'run' ? 'active' : ''}`} onClick={() => setTab('run')}>下发基准任务</button>
          <button className={`tab ${tab === 'compare' ? 'active' : ''}`} onClick={() => { setTab('compare'); loadBench(); }}>结果对比库</button>
        </div>
      </div>

      {tab === 'run' ? (
        <>
          <div className="card mb-16">
            <div className="card-title">1. 选择推理引擎与目标主机</div>
            <div className="tabs">
              <button className={`tab ${engine === 'llamacpp' ? 'active' : ''}`} onClick={() => switchEngine('llamacpp')}>llama.cpp</button>
              <button className={`tab ${engine === 'vllm' ? 'active' : ''}`} onClick={() => switchEngine('vllm')}>vLLM</button>
              <button className={`tab ${engine === 'basalt' ? 'active' : ''}`} onClick={() => switchEngine('basalt')}>Basalt（Blackwell MoE）</button>
            </div>
            <div className="form-grid">
              <label className="field"><span className="field-label">目标主机（可设置 149→148 自动回退）</span>
                <select value={hostId} onChange={(e) => setHostId(e.target.value)}>
                  {hosts.map((h) => <option key={h.id} value={h.id}>{h.name} ({h.host})</option>)}
                </select></label>
              <div className="field-label">故障切换策略</div>
              <label className="check-row"><input type="checkbox" checked={allowFailover} onChange={(e) => setAllowFailover(e.target.checked)} /> 主目标不可达时自动切换到备用主机（fallback_ids）</label>
              <div className="small muted">当前回退链：{hosts.find((h) => h.id === hostId)?.fallback_ids.join(' → ') || '（未配置备用主机）'}</div>
            </div>
            <label className="field mt-12"><span className="field-label">快速填入已验证模型预设</span>
              <select value="" onChange={(e) => {
                const p = MODEL_PRESETS[engine][Number(e.target.value)];
                if (!p) return;
                setModel(p.model); setHostId(p.host_id);
                if (p.llama_bin) setLlamaBin(p.llama_bin);
                if (p.python_bin) setPyBin(p.python_bin);
                if (p.basalt_bin) setBasaltBin(p.basalt_bin);
              }}>
                <option value="">— 点击选择预设自动填充路径与主机 —</option>
                {MODEL_PRESETS[engine].map((p, i) => <option key={i} value={i}>{p.label}</option>)}
              </select></label>
            <label className="field"><span className="field-label">模型路径（远程服务器上的本地路径 / 模型名）</span>
              <input value={model} onChange={(e) => setModel(e.target.value)} className="mono" /></label>
            <div className="form-grid">
              <label className="field"><span className="field-label">使用 GPU 编号（逗号分隔，例如 0,3）</span>
                <input value={gpus} onChange={(e) => setGpus(e.target.value)} /></label>
              <label className="field"><span className="field-label">服务端端口</span>
                <input type="number" value={port} onChange={(e) => setPort(Number(e.target.value))} /></label>
              <label className="field"><span className="field-label">并发压测路数</span>
                <input type="number" value={concurrency} onChange={(e) => setConcurrency(Number(e.target.value))} /></label>
              <label className="field"><span className="field-label">DSL 修复评测题数（0=跳过）</span>
                <input type="number" value={nCases} onChange={(e) => setNCases(Number(e.target.value))} /></label>
            </div>
            <label className="field"><span className="field-label">实验标签（写入对比表备注）</span>
              <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="例如：TP=2 专家部分卸载对照" /></label>
          </div>

          <div className="card mb-16">
            <div className="card-title">2. 权重驻留 / KV 放置与推理参数</div>
            {engine === 'llamacpp' && (
              <>
                <label className="field"><span className="field-label">llama-server 二进制路径</span><input value={llamaBin} onChange={(e) => setLlamaBin(e.target.value)} className="mono" /></label>
                <div className="form-grid">
                  <label className="field"><span className="field-label">-ngl（GPU 层数，99=全部）</span><input type="number" value={ngl} onChange={(e) => setNgl(Number(e.target.value))} /></label>
                  <label className="field"><span className="field-label">-ncmoe（前 N 层专家放 CPU；留空不指定）</span><input value={ncmoe} onChange={(e) => setNcmoe(e.target.value)} placeholder="0=专家全在 GPU" /></label>
                  <label className="field"><span className="field-label">--split-mode（多卡切分模式）</span>
                    <select value={splitMode} onChange={(e) => setSplitMode(e.target.value)}><option value="layer">layer</option><option value="row">row</option><option value="none">none</option></select></label>
                </div>
                <label className="check-row"><input type="checkbox" checked={cmoe} onChange={(e) => setCmoe(e.target.checked)} /> -cmoe（所有 MoE 专家留在 CPU 内存）</label>
                <label className="check-row"><input type="checkbox" checked={nkvo} onChange={(e) => setNkvo(e.target.checked)} /> -nkvo（KV cache 卸载到 CPU 内存）</label>
                <label className="check-row"><input type="checkbox" checked={kvQuant} onChange={(e) => setKvQuant(e.target.checked)} /> KV 量化 q8_0（节省 KV 显存）</label>
              </>
            )}
            {engine === 'vllm' && (
              <>
                <label className="field"><span className="field-label">vLLM Python 解释器</span><input value={pyBin} onChange={(e) => setPyBin(e.target.value)} className="mono" /></label>
                <div className="form-grid">
                  <label className="field"><span className="field-label">张量并行 TP</span><input type="number" value={tp} onChange={(e) => setTp(Number(e.target.value))} /></label>
                  <label className="field"><span className="field-label">gpu_memory_utilization（占整卡比例，多用户共享建议 ≤0.35）</span><input type="number" step="0.01" value={gmu} onChange={(e) => setGmu(Number(e.target.value))} /></label>
                  <label className="field"><span className="field-label">--cpu-offload-gb（卸载到 CPU 内存的权重 GB）</span><input type="number" step="1" value={cpuOff} onChange={(e) => setCpuOff(Number(e.target.value))} /></label>
                  <label className="field"><span className="field-label">KV cache dtype</span>
                    <select value={kvDtype} onChange={(e) => setKvDtype(e.target.value)}><option value="auto">auto</option><option value="fp8">fp8</option><option value="bfloat16">bfloat16</option></select></label>
                  <label className="field"><span className="field-label">最大上下文长度</span><input type="number" value={maxLen} onChange={(e) => setMaxLen(Number(e.target.value))} /></label>
                </div>
                <label className="check-row"><input type="checkbox" checked={eager} onChange={(e) => setEager(e.target.checked)} /> enforce-eager（关闭 CUDA Graph 降低显存占用，关闭此勾可测试 CUDA Graph 加速）</label>
              </>
            )}
            {engine === 'basalt' && (
              <>
                <label className="field"><span className="field-label">basalt 二进制路径</span><input value={basaltBin} onChange={(e) => setBasaltBin(e.target.value)} className="mono" /></label>
                <div className="form-grid">
                  <label className="field"><span className="field-label">KV 精度</span>
                    <select value={bKv} onChange={(e) => setBKv(e.target.value)}><option value="int8">int8</option><option value="fp16">fp16</option></select></label>
                  <label className="field"><span className="field-label">最大上下文</span><input type="number" value={bCtx} onChange={(e) => setBCtx(Number(e.target.value))} /></label>
                  <label className="field"><span className="field-label">PLE n-gram 表位置（ple-io）</span>
                    <select value={pleIo} onChange={(e) => setPleIo(e.target.value)}><option value="direct">direct（放 NVMe 磁盘，省内存）</option><option value="ram">ram（锁进内存，减少磁盘读取）</option></select></label>
                  <label className="field"><span className="field-label">多卡 gpu-mode（多卡时选）</span>
                    <select value={bGpuMode} onChange={(e) => setBGpuMode(e.target.value)}><option value="">单卡 / 默认</option><option value="peer">peer（专家共享）</option><option value="tensor">tensor</option><option value="split">split</option></select></label>
                </div>
              </>
            )}
            <div className="field-label mt-12">生成的远程启动命令预览</div>
            {previewErr ? <div className="notice notice-err">{previewErr}</div> : <div className="pre-code">{preview || '生成中...'}</div>}
            {err && <div className="notice notice-err mt-12">{err}</div>}
            <div className="row mt-16">
              <button className="btn btn-primary" onClick={submit}>下发远程基准任务</button>
              <span className="small muted">任务会自动通过 SFTP 上传受控基准脚本并隔离运行进程组，完成后自动入库到“结果对比库”。</span>
            </div>
          </div>

          {activeJob && <JobConsole jobId={activeJob} onClose={() => setActiveJob(null)} />}
        </>
      ) : (
        <div>
          <div className="card mb-16">
            <div className="card-title">
              <span>推理吞吐 / 延迟对比（已存 {records.length} 条记录）</span>
              <div className="row">
                <select style={{ width: 'auto', minHeight: 34 }} value={filterEng} onChange={(e) => setFilterEng(e.target.value)}>
                  <option value="all">全部引擎</option><option value="llama">llama.cpp</option><option value="vllm">vLLM</option><option value="basalt">Basalt</option>
                </select>
                <a className="btn btn-sm" href="/api/benchmarks/export.csv" download>导出 CSV</a>
              </div>
            </div>
            <BarCompare
              groups={topForChart.map((r) => ({ label: `${r.engine} · ${r.config_label || r.model}`.slice(0, 30), values: [r.decode_tok_s || 0] }))}
              series={['单请求解码速度 (tok/s)']} unit="" colors={['#38bdf8']} maxVal={Math.max(20, ...topForChart.map((r) => r.decode_tok_s || 0)) * 1.15}
            />
          </div>
          <div className="table-wrap">
            <table className="tbl">
              <thead><tr><th>引擎</th><th>模型</th><th>主机</th><th>配置</th><th>解码 tok/s</th><th>TTFT s</th><th>显存增量 GB</th><th>修复准确率</th></tr></thead>
              <tbody>
                {shown.map((r) => (
                  <tr key={r.id}>
                    <td><span className="badge badge-info">{r.engine}</span></td>
                    <td>{r.model}</td>
                    <td>{r.host_label}</td>
                    <td>{r.config_label}</td>
                    <td className="mono text-accent"><b>{r.decode_tok_s ?? '—'}</b></td>
                    <td className="mono">{r.ttft_s ?? '—'}</td>
                    <td className="mono">{r.vram_gb ?? '—'}</td>
                    <td>{r.repair_sem_acc !== null && r.repair_sem_acc !== undefined ? `${(r.repair_sem_acc * 100).toFixed(1)}%` : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
