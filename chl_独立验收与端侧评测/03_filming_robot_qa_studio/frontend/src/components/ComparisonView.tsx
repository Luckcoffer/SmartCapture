import { AlertCircle, BarChart3, Camera, Cpu, Layers } from 'lucide-react';
import type { StudioDataset } from '../types';

interface Props {
  dataset: StudioDataset | null;
}

const fmtSec = (ms?: number) => (ms && ms > 0 ? `${(ms / 1000).toFixed(2)}s` : '—');
const fmtRecovery = (rate?: number | null, exposed?: number, recovered?: number) => {
  if (!exposed || rate == null) return '无故障';
  return `${(rate * 100).toFixed(0)}% (${recovered ?? 0}/${exposed})`;
};

export function ComparisonView({ dataset }: Props) {
  const comp = dataset?.comparison;
  if (!comp) {
    return <div className="card">正在加载多维对照实验数据…</div>;
  }

  const realCount = comp.real_runs_count ?? comp.total_runs_audited;
  const simCount = comp.simulation_runs_count ?? 0;
  const captureSources = comp.capture_sources || [];
  const executionModes = comp.execution_modes || [];
  const simStrategies = comp.simulation_strategies || [];

  return (
    <div className="stack">
      <div className="page-header">
        <div className="page-header__main">
          <span className="page-header__eyebrow">W3 MULTI-DIMENSIONAL BENCHMARK · STRATEGY, SENSOR &amp; SIM-VS-REAL ISOLATION</span>
          <h1>W3 多维对照实验（策略 / 手机 vs 工业摄像头 / 实机与仿真隔离）</h1>
          <p className="page-header__sub">
            在同一批公开商品盒与相同光照条件下，严格隔离真实硬件与虚拟仿真，量化对比不同控制策略及「高通手机摄影 vs 工业摄像头」的零干预通过率、误报完成率、失败恢复率与 P50/P95/P99 时延，并全量保留失败记录。
          </p>
        </div>
        <div className="page-header__meta">
          <span className="badge badge--ok mono">实机计入验收：{realCount} 轮</span>
          <span className="badge badge--warn mono">仿真隔离预演：{simCount} 轮</span>
          <span className="badge badge--gold">规划 / 验证 / 终态分离</span>
        </div>
      </div>

      {/* Section 1: Real-Hardware Strategy Comparison Table */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">
            <BarChart3 size={18} />
            ① 实机策略同样本同口径对比表（仅统计 real_device，绝不混入仿真）
          </span>
          <span className="badge mono">策略组数：{comp.strategies.length}</span>
        </div>
        <div className="table-wrap">
          <table className="studio-table">
            <thead>
              <tr>
                <th>策略方案</th>
                <th>原始分母</th>
                <th>通过 / 失败</th>
                <th>零干预通过率</th>
                <th>误报完成率 (FP)</th>
                <th>失败恢复率</th>
                <th>中心区命中均值</th>
                <th>RMS 抖动</th>
                <th>端到端 P50 / P95</th>
                <th>端侧推理 P95</th>
              </tr>
            </thead>
            <tbody>
              {comp.strategies.map((s) => {
                const fpRate = s.false_positive_rate ?? 0;
                return (
                  <tr key={s.strategy}>
                    <td><strong>{s.label}</strong></td>
                    <td className="mono num">{s.raw_denominator}</td>
                    <td className="mono num">
                      <span style={{ color: 'var(--color-success)', fontWeight: 700 }}>{s.pass_count}</span>
                      {' / '}
                      <span style={{ color: s.fail_count > 0 ? 'var(--color-error)' : 'var(--color-text-3)', fontWeight: 700 }}>{s.fail_count}</span>
                    </td>
                    <td>
                      <span className={`badge num ${s.pass_rate >= 0.8 ? 'badge--ok' : s.pass_rate >= 0.5 ? 'badge--warn' : 'badge--err'}`}>
                        {(s.pass_rate * 100).toFixed(0)}%
                      </span>
                    </td>
                    <td>
                      <span className={`badge num ${fpRate === 0 ? 'badge--ok' : fpRate <= 0.35 ? 'badge--warn' : 'badge--err'}`}>
                        {(fpRate * 100).toFixed(0)}% ({s.false_positive_count ?? 0})
                      </span>
                    </td>
                    <td className="mono num">
                      {fmtRecovery(s.recovery_rate, s.fault_exposed_count, s.fault_recovered_count)}
                    </td>
                    <td className="mono num">{(s.mean_center_hit_rate * 100).toFixed(1)}%</td>
                    <td className="mono num">{s.mean_rms_jitter_norm.toFixed(4)}</td>
                    <td className="mono num">
                      {fmtSec(s.latency_p50_ms)} / {fmtSec(s.latency_p95_ms)}
                    </td>
                    <td className="mono num">
                      {s.mean_inf_p95_ms != null ? `${s.mean_inf_p95_ms.toFixed(1)} ms` : '—'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Visual SVG Comparisons */}
      <div className="grid grid--2">
        <div className="card">
          <div className="card__header">
            <span className="card__title">60%×60% 中心区命中率对比（虚线 = 80% 合格线）</span>
          </div>
          <div className="svg-stage">
            <svg viewBox="0 0 460 210" width="100%" role="img" aria-label="策略中心区命中率对比图">
              <rect x="0" y="0" width="460" height="210" fill="var(--color-surface)" stroke="var(--color-border-strong)" strokeWidth="1.5" />
              <line x1={150 + 270 * 0.8} y1="18" x2={150 + 270 * 0.8} y2="188" stroke="var(--color-error)" strokeWidth="1.5" strokeDasharray="5 4" />
              <text x={150 + 270 * 0.8 - 22} y="14" fontSize="10.5" fill="var(--color-error)" fontFamily="var(--font-mono)">80% 线</text>

              {comp.strategies.map((s, idx) => {
                const y = 38 + idx * 52;
                const w = Math.max(4, s.mean_center_hit_rate * 270);
                const pass = s.mean_center_hit_rate >= 0.8;
                return (
                  <g key={s.strategy}>
                    <text x="12" y={y + 18} fontSize="12" fontWeight="600" fill="var(--color-text)">
                      {s.label.split(' ')[0]}
                    </text>
                    <rect x="150" y={y} width="270" height="28" fill="var(--color-surface-2)" stroke="var(--color-border)" />
                    <rect x="150" y={y} width={w} height="28" fill={pass ? 'var(--color-success)' : 'var(--color-error)'} opacity={0.85} />
                    <text x={156 + Math.min(w, 215)} y={y + 18} fontSize="12" fontWeight="700" fill="var(--color-text)" fontFamily="var(--font-mono)">
                      {(s.mean_center_hit_rate * 100).toFixed(1)}%
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>
        </div>

        <div className="card">
          <div className="card__header">
            <span className="card__title">零干预通过率 (绿) vs 误报完成率 (红)</span>
          </div>
          <div className="svg-stage">
            <svg viewBox="0 0 460 210" width="100%" role="img" aria-label="零干预通过率与误报完成率对比图">
              <rect x="0" y="0" width="460" height="210" fill="var(--color-surface)" stroke="var(--color-border-strong)" strokeWidth="1.5" />
              <text x="150" y="16" fontSize="10.5" fill="var(--color-success)" fontFamily="var(--font-mono)">■ 零干预通过率</text>
              <text x="275" y="16" fontSize="10.5" fill="var(--color-error)" fontFamily="var(--font-mono)">■ 误报完成率 (FP)</text>
              {comp.strategies.map((s, idx) => {
                const y = 34 + idx * 54;
                const passW = Math.max(2, s.pass_rate * 250);
                const fpRate = s.false_positive_rate ?? 0;
                const fpW = Math.max(2, fpRate * 250);
                return (
                  <g key={s.strategy}>
                    <text x="12" y={y + 20} fontSize="12" fontWeight="600" fill="var(--color-text)">
                      {s.label.split(' ')[0]}
                    </text>
                    {/* Pass bar */}
                    <rect x="150" y={y} width="250" height="14" fill="var(--color-surface-2)" stroke="var(--color-border)" />
                    <rect x="150" y={y} width={passW} height="14" fill="var(--color-success)" opacity={0.88} />
                    <text x="406" y={y + 11} fontSize="11" fontWeight="700" fill="var(--color-success)" fontFamily="var(--font-mono)">
                      {(s.pass_rate * 100).toFixed(0)}%
                    </text>
                    {/* FP bar */}
                    <rect x="150" y={y + 18} width="250" height="14" fill="var(--color-surface-2)" stroke="var(--color-border)" />
                    <rect x="150" y={y + 18} width={fpW} height="14" fill="var(--color-error)" opacity={0.85} />
                    <text x="406" y={y + 29} fontSize="11" fontWeight="700" fill="var(--color-error)" fontFamily="var(--font-mono)">
                      {(fpRate * 100).toFixed(0)}%
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>
        </div>
      </div>

      {/* Section 2: Smartphone Camera vs Industrial Camera Benchmark */}
      {captureSources.length > 0 && (
        <div className="card">
          <div className="card__header">
            <span className="card__title">
              <Camera size={18} />
              ② 采集传感器对照：高通手机摄影 vs 工业摄像头（同批商品盒实机对比）
            </span>
            <span className="badge badge--gold">画质清晰度 · 抖动 · 端到端时延</span>
          </div>
          <div className="table-wrap">
            <table className="studio-table">
              <thead>
                <tr>
                  <th>采集传感器</th>
                  <th>实机轮次</th>
                  <th>通过率</th>
                  <th>误报完成率</th>
                  <th>实测清晰度均值 (LapVar)</th>
                  <th>中心区命中均值</th>
                  <th>正面 / 右侧清晰均值</th>
                  <th>RMS 抖动</th>
                  <th>端到端 P50 / P95</th>
                </tr>
              </thead>
              <tbody>
                {captureSources.map((c) => (
                  <tr key={c.capture_source}>
                    <td><strong>{c.label}</strong></td>
                    <td className="mono num">{c.raw_denominator}</td>
                    <td>
                      <span className={`badge num ${c.pass_rate >= 0.8 ? 'badge--ok' : c.pass_rate >= 0.5 ? 'badge--warn' : 'badge--err'}`}>
                        {(c.pass_rate * 100).toFixed(0)}% ({c.pass_count}/{c.raw_denominator})
                      </span>
                    </td>
                    <td className="mono num">{((c.false_positive_rate ?? 0) * 100).toFixed(0)}%</td>
                    <td className="mono num"><strong>{(c.mean_sharpness ?? 0).toFixed(1)}</strong></td>
                    <td className="mono num">{(c.mean_center_hit_rate * 100).toFixed(1)}%</td>
                    <td className="mono num">
                      {c.mean_front_readable_sec.toFixed(2)}s / {c.mean_side_readable_sec.toFixed(2)}s
                    </td>
                    <td className="mono num">{c.mean_rms_jitter_norm.toFixed(4)}</td>
                    <td className="mono num">
                      {fmtSec(c.latency_p50_ms)} / {fmtSec(c.latency_p95_ms)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Section 3: Strict Real-Hardware vs Simulation Isolation Table */}
      {executionModes.length > 0 && (
        <div className="card">
          <div className="card__header">
            <span className="card__title">
              <Layers size={18} />
              ③ 执行环境严格分栏：真实硬件 (real_device) vs 虚拟仿真预演 (simulation)
            </span>
            <span className="badge badge--err">仿真永不抵交第 4 周实物验收</span>
          </div>
          <div className="table-wrap">
            <table className="studio-table">
              <thead>
                <tr>
                  <th>执行环境</th>
                  <th>总轮次</th>
                  <th>实物验收通过 (计分)</th>
                  <th>纯逻辑预演通过 (参考)</th>
                  <th>误报完成率</th>
                  <th>中心区命中均值</th>
                  <th>端到端 P50 / P95 / P99</th>
                </tr>
              </thead>
              <tbody>
                {executionModes.map((m) => (
                  <tr key={m.execution_mode}>
                    <td>
                      <strong>{m.label}</strong>
                    </td>
                    <td className="mono num">{m.raw_denominator}</td>
                    <td>
                      <span className={`badge num ${m.execution_mode === 'real_device' ? 'badge--ok' : 'badge--err'}`}>
                        {m.pass_count} / {m.raw_denominator} ({(m.pass_rate * 100).toFixed(0)}%)
                      </span>
                    </td>
                    <td className="mono num">
                      {m.logic_pass_count ?? m.pass_count} / {m.raw_denominator}
                    </td>
                    <td className="mono num">{((m.false_positive_rate ?? 0) * 100).toFixed(0)}%</td>
                    <td className="mono num">{(m.mean_center_hit_rate * 100).toFixed(1)}%</td>
                    <td className="mono num">
                      {fmtSec(m.latency_p50_ms)} / {fmtSec(m.latency_p95_ms)} / {fmtSec(m.latency_p99_ms)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {simStrategies.length > 0 && (
            <div className="callout callout--warn" style={{ marginTop: 12 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                <Cpu size={16} />
                <strong>虚拟仿真预演明细（仅用于 W1–W2 分层规划/接口联调，不计入实物分母）：</strong>
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, fontSize: 13 }}>
                {simStrategies.map((ss) => (
                  <span key={ss.strategy} className="mono">
                    {ss.label}: 逻辑通过 {ss.pass_count}/{ss.raw_denominator} · P50 {fmtSec(ss.latency_p50_ms)} · 实物计分 = 0
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Honest Retained Failure Ledger */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">
            <AlertCircle size={17} color="var(--color-error)" />
            ④ 实机全量失败案例与误报完成留档（绝不隐去失败轮次）
          </span>
        </div>
        <div className="grid grid--3">
          {comp.strategies.map((s) => (
            <div key={s.strategy} className="card--subtle">
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
                <strong>{s.label}</strong>
                <span className={`badge ${s.failed_runs.length ? 'badge--err' : 'badge--ok'}`}>
                  失败 {s.failed_runs.length} 次
                </span>
              </div>
              {s.failed_runs.length === 0 ? (
                <p style={{ fontSize: 13, color: 'var(--color-success)' }}>当前实机测试样本集零失败、零误报。</p>
              ) : (
                <div className="stack" style={{ gap: 8 }}>
                  {s.failed_runs.map((fr) => (
                    <div key={fr.task_id} style={{ padding: 8, background: 'var(--color-surface)', border: '1px solid var(--color-error-border)' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <span className="mono" style={{ fontSize: 12, fontWeight: 700 }}>{fr.task_id}</span>
                        {fr.false_positive_completion && (
                          <span className="badge badge--err" style={{ fontSize: 10.5 }}>误报完成 (FP)</span>
                        )}
                      </div>
                      <ul style={{ margin: '4px 0 0', paddingLeft: 16, fontSize: 12.5, color: 'var(--color-error)' }}>
                        {fr.issues.map((m, idx) => (
                          <li key={idx}>{m}</li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
