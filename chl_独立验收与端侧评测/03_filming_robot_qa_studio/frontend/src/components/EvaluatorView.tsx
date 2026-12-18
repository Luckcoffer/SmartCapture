import { useMemo, useState } from 'react';
import { CheckCircle2, FileVideo, FolderSearch, Play, XCircle } from 'lucide-react';
import { runDirectoryEvaluation } from '../api/client';
import type { RunReport, StudioDataset } from '../types';

const CHECK_LABELS: Record<string, string> = {
  real_hardware: '真实硬件运行',
  on_device_edge: '端侧手机推理',
  autonomous_no_manual: '全程自主无干预',
  no_crop_cheat: '无数字裁切冒充',
  video_decodable_and_duration: '可解码且 10–20s',
  center_60x60_hit_ge_80pct: '中心区命中 ≥ 80%',
  front_readable_ge_2s: '正面清晰 ≥ 2.0s',
  side_readable_ge_2s: '右侧清晰 ≥ 2.0s',
  state_machine_compliant: 'Agent 状态机合规',
  manifest_traceable: '剪辑清单可溯源',
};

const CAPTURE_LABELS: Record<string, string> = {
  smartphone_camera: '手机摄影',
  industrial_camera: '工业摄像头',
  sim_camera: '仿真相机',
};

const ACTUATOR_LABELS: Record<string, string> = {
  desktop_2dof_gimbal: '桌面二轴云台',
  desktop_6dof_arm: '桌面六轴机械臂',
  mobile_chassis_arm: '移动底盘+机械臂',
  sim_arm: '仿真执行器',
};

interface Props {
  dataset: StudioDataset | null;
  backendLive: boolean;
  backendUrl: string;
  onToast: (msg: string) => void;
}

export function EvaluatorView({ dataset, backendLive, backendUrl, onToast }: Props) {
  const allRuns: RunReport[] = useMemo(() => {
    if (!dataset) return [];
    return [...(dataset.blind_suite?.rounds || []), ...(dataset.comparison_runs || [])];
  }, [dataset]);

  const [selectedId, setSelectedId] = useState<string>('');
  const [customReport, setCustomReport] = useState<RunReport | null>(null);
  const [dirInput, setDirInput] = useState<string>('sample_runs/blind_test_rounds/20261228_B_BLIND001');
  const [runningDir, setRunningDir] = useState(false);

  const activeRun: RunReport | null = useMemo(() => {
    if (customReport) return customReport;
    if (!allRuns.length) return null;
    return allRuns.find((r) => r.task_id === selectedId) || allRuns[0];
  }, [allRuns, selectedId, customReport]);

  const handleEvalLocalDir = async () => {
    if (!backendLive) {
      onToast('请先在本地运行 python -m backend.cli serve --port 8788 以评测本地磁盘 MP4 目录');
      return;
    }
    setRunningDir(true);
    try {
      const rep = await runDirectoryEvaluation(backendUrl, dirInput.trim());
      setCustomReport(rep);
      onToast(`已完成本地实测目录评测：${rep.task_id} (${rep.overall_pass ? 'PASS' : 'FAIL'})`);
    } catch (e) {
      onToast(`评测失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setRunningDir(false);
    }
  };

  if (!activeRun) {
    return <div className="card">正在加载评测样例数据…</div>;
  }

  const traj = activeRun.framing?.trajectory || [];
  const maxT = traj.length ? Math.max(...traj.map((p) => p.t), 12) : 12;
  const maxSharp = traj.length ? Math.max(...traj.map((p) => p.sharpness), 120) : 120;

  return (
    <div className="stack">
      <div className="page-header">
        <div className="page-header__main">
          <span className="page-header__eyebrow">W2 AUTOMATED EVALUATOR · FRAMING, SHARPNESS &amp; PROVENANCE</span>
          <h1>单轮自动化评测与视频/轨迹/溯源诊断</h1>
          <p className="page-header__sub">
            逐项核验 10 条硬指标：真实硬件、端侧计算、60%×60% 中心区轨迹、正侧连续 ≥ 2.0s 清晰度时间线、FFprobe 解码哈希及剪辑原片溯源。
          </p>
        </div>
        <div className="page-header__meta">
          <span className={`badge ${activeRun.execution_mode === 'real_device' ? 'badge--ok' : 'badge--warn'}`}>
            {activeRun.execution_mode === 'real_device' ? '实机硬件' : '虚拟仿真 (不抵交实物)'}
          </span>
          <span className="badge badge--gold">
            {CAPTURE_LABELS[activeRun.capture_source || ''] || activeRun.capture_source || '未标注传感器'}
          </span>
          <span className={`badge ${activeRun.overall_pass ? 'badge--ok' : 'badge--err'}`}>
            {activeRun.overall_pass ? 'VERDICT: PASS' : 'VERDICT: FAIL'}
          </span>
          <span className="badge mono">{activeRun.task_id}</span>
        </div>
      </div>

      {/* Run selector + Live Backend Directory Evaluator */}
      <div className="card">
        <div className="grid grid--2">
          <div className="stack" style={{ gap: 8 }}>
            <label style={{ fontSize: 13, fontWeight: 600 }}>切换已评测运行样本（含盲测 5 轮 + W3 多维对照 10 轮）</label>
            <select
              className="select mono"
              value={customReport ? '__custom__' : activeRun.task_id}
              onChange={(e) => {
                setCustomReport(null);
                setSelectedId(e.target.value);
              }}
            >
              {customReport && <option value="__custom__">[本地实时评测] {customReport.task_id}</option>}
              {allRuns.map((r) => (
                <option key={r.task_id} value={r.task_id}>
                  {r.overall_pass ? '[PASS]' : r.execution_mode === 'simulation' ? '[SIM-仅预演]' : '[FAIL]'}{' '}
                  {r.false_positive_completion ? '[误报!] ' : ''}
                  {r.task_id} · {CAPTURE_LABELS[r.capture_source || ''] || '手机'} · {r.strategy} · 中心区 {(r.framing.center_hit_rate * 100).toFixed(1)}%
                </option>
              ))}
            </select>
          </div>
          <div className="stack" style={{ gap: 8 }}>
            <label style={{ fontSize: 13, fontWeight: 600 }}>
              <FolderSearch size={14} style={{ verticalAlign: 'middle', marginRight: 4 }} />
              实时评测本地运行目录（需开启本地 Python 后端）
            </label>
            <div style={{ display: 'flex', gap: 8 }}>
              <input
                className="input mono"
                value={dirInput}
                onChange={(e) => setDirInput(e.target.value)}
                placeholder="sample_runs/blind_test_rounds/20261228_B_BLIND001"
              />
              <button
                type="button"
                className="btn btn--primary"
                disabled={runningDir}
                onClick={handleEvalLocalDir}
              >
                <Play size={14} /> {runningDir ? '评测中…' : '执行评测'}
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* 10 Hard Gate Items */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">10 项独立验收硬指标总览</span>
          <span className="badge mono">
            路线: {activeRun.route} · 策略: {activeRun.strategy} · 样本: {activeRun.product_box_id}
          </span>
        </div>
        <div className="gate-grid">
          {Object.entries(activeRun.checks).map(([key, ok]) => (
            <div key={key} className={`gate-item ${ok ? 'gate-item--pass' : 'gate-item--fail'}`}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 700 }}>
                {ok ? <CheckCircle2 size={15} color="var(--color-success)" /> : <XCircle size={15} color="var(--color-error)" />}
                <span>{CHECK_LABELS[key] || key}</span>
              </div>
              <span className="mono" style={{ fontSize: 11.5, color: 'var(--color-text-3)' }}>
                {ok ? 'PASS' : 'FAILED'}
              </span>
            </div>
          ))}
        </div>

        {/* V1.1 Telemetry & Hardware Strip */}
        <div
          className="card--subtle"
          style={{
            marginTop: 14,
            display: 'flex',
            flexWrap: 'wrap',
            gap: 16,
            fontSize: 13,
            alignItems: 'center',
          }}
        >
          <span>
            采集源：<strong>{CAPTURE_LABELS[activeRun.capture_source || ''] || activeRun.capture_source || '—'}</strong>
          </span>
          <span>
            计算端：<strong className="mono">{activeRun.compute_device}{activeRun.compute_device_model ? ` (${activeRun.compute_device_model})` : ''}</strong>
          </span>
          <span>
            执行器 / 链路：<strong>{ACTUATOR_LABELS[activeRun.actuator_type || ''] || activeRun.actuator_type || '—'}</strong>
            {' · '}
            <code className="mono">{activeRun.comm_link || '—'}</code>
          </span>
          <span className="num">
            端到端时延：<strong>{((activeRun.end_to_end_latency_ms || 0) / 1000).toFixed(2)} s</strong>
            {activeRun.inference_latency_ms_p95 != null && (
              <> · 推理 P95：<strong>{activeRun.inference_latency_ms_p95} ms</strong></>
            )}
          </span>
          <span>
            故障恢复：
            <strong style={{ color: activeRun.had_fault ? (activeRun.fault_recovered ? 'var(--color-success)' : 'var(--color-error)') : 'var(--color-text-2)' }}>
              {activeRun.had_fault ? (activeRun.fault_recovered ? '已自主恢复' : '未恢复') : '无故障'}
            </strong>
          </span>
        </div>

        {activeRun.false_positive_completion && (
          <div className="callout callout--err" style={{ marginTop: 12 }}>
            <strong>⚠️ 拦截到「误报完成 (False-Positive Completion)」：</strong>
            系统/模型在本次运行中自报 <code className="mono">completed</code>，但独立结果校验判定实际未达标（规划、验证与终态判定分离机制生效，已强制计入误报完成率与失败分母）。
          </div>
        )}

        {activeRun.execution_mode === 'simulation' && (
          <div className="callout callout--warn" style={{ marginTop: 12 }}>
            <strong>虚拟仿真预演标签：</strong>
            本轮算法逻辑校验为 <strong className="mono">{activeRun.logic_pass ? 'LOGIC PASS' : 'LOGIC FAIL'}</strong>，但因 <code className="mono">execution_mode = simulation</code>，按规则永不计入实物验收通过率。
          </div>
        )}

        {activeRun.issues.length > 0 && (
          <div className="callout callout--err" style={{ marginTop: 14 }}>
            <strong>拦截原因明细（原样留档）：</strong>
            <ul style={{ margin: '6px 0 0', paddingLeft: 20 }}>
              {activeRun.issues.map((msg, i) => (
                <li key={i} className="mono" style={{ fontSize: 13 }}>{msg}</li>
              ))}
            </ul>
          </div>
        )}
      </div>

      {/* Framing Trajectory + Sharpness Timeline SVGs */}
      <div className="grid grid--2">
        <div className="card">
          <div className="card__header">
            <span className="card__title">目标中心轨迹（16:9 画面 &amp; 60%×60% 安全框）</span>
            <span className={`badge num ${activeRun.framing.center_hit_pass ? 'badge--ok' : 'badge--err'}`}>
              命中率 {(activeRun.framing.center_hit_rate * 100).toFixed(1)}% ({activeRun.framing.center_hit_frames}/{activeRun.framing.visible_frames})
            </span>
          </div>
          <div className="svg-stage">
            <svg viewBox="0 0 480 270" width="100%" role="img" aria-label="目标中心轨迹图">
              <rect x="0" y="0" width="480" height="270" fill="var(--color-surface)" stroke="var(--color-border-strong)" strokeWidth="1.5" />
              <rect
                x={480 * 0.2}
                y={270 * 0.2}
                width={480 * 0.6}
                height={270 * 0.6}
                fill="var(--color-success-soft)"
                stroke="var(--color-success)"
                strokeWidth="1.8"
                strokeDasharray="6 4"
              />
              {/* Path */}
              {traj.length > 1 && (
                <polyline
                  fill="none"
                  stroke="var(--color-text-3)"
                  strokeWidth="1.4"
                  opacity="0.7"
                  points={traj
                    .filter((p) => p.visible)
                    .map((p) => `${(p.nx * 480).toFixed(1)},${(p.ny * 270).toFixed(1)}`)
                    .join(' ')}
                />
              )}
              {/* Individual points */}
              {traj.map((p, idx) =>
                p.visible ? (
                  <circle
                    key={idx}
                    cx={p.nx * 480}
                    cy={p.ny * 270}
                    r={3.2}
                    fill={p.in_center ? 'var(--color-success)' : 'var(--color-error)'}
                    opacity={0.85}
                  >
                    <title>{`t=${p.t}s | (${p.nx}, ${p.ny}) | ${p.view_label} | sharp=${p.sharpness}`}</title>
                  </circle>
                ) : null,
              )}
            </svg>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14, marginTop: 10, fontSize: 13, color: 'var(--color-text-2)' }} className="num">
            <span>平均偏心距: <strong>{activeRun.framing.mean_center_offset_norm}</strong></span>
            <span>RMS 抖动: <strong>{activeRun.framing.rms_jitter_norm}</strong></span>
            <span>遮挡次数: <strong>{activeRun.framing.occlusion_events}</strong></span>
            <span>ID 跳变: <strong style={{ color: activeRun.framing.id_switches > 0 ? 'var(--color-error)' : 'var(--color-success)' }}>{activeRun.framing.id_switches}</strong></span>
          </div>
        </div>

        <div className="card">
          <div className="card__header">
            <span className="card__title">ROI 清晰度与正/侧连续可读时长曲线</span>
            <span className="badge num">
              正 {activeRun.framing.front_readable_sec.toFixed(2)}s · 侧 {activeRun.framing.side_readable_sec.toFixed(2)}s
            </span>
          </div>
          <div className="svg-stage">
            <svg viewBox="0 0 480 270" width="100%" role="img" aria-label="ROI 清晰度时间线">
              <rect x="0" y="0" width="480" height="270" fill="var(--color-surface)" stroke="var(--color-border-strong)" strokeWidth="1.5" />
              {/* Threshold line at sharpness = 45 */}
              {(() => {
                const thY = 236 - (45 / maxSharp) * 200;
                return (
                  <>
                    <line x1="40" y1={thY} x2="464" y2={thY} stroke="var(--color-error)" strokeWidth="1.5" strokeDasharray="5 4" />
                    <text x="44" y={thY - 5} fontSize="10.5" fill="var(--color-error)" fontFamily="var(--font-mono)">
                      清晰度阈值 LapVar = 45.0
                    </text>
                  </>
                );
              })()}
              {/* Front/side readable bars along bottom */}
              {activeRun.framing.front_readable_sec > 0 && (
                <rect
                  x={40 + (activeRun.framing.front_best_segment.start_sec / maxT) * 424}
                  y={244}
                  width={Math.max(4, (activeRun.framing.front_best_segment.duration_sec / maxT) * 424)}
                  height={14}
                  fill="var(--color-success)"
                  opacity={0.8}
                />
              )}
              {activeRun.framing.side_readable_sec > 0 && (
                <rect
                  x={40 + (activeRun.framing.side_best_segment.start_sec / maxT) * 424}
                  y={244}
                  width={Math.max(4, (activeRun.framing.side_best_segment.duration_sec / maxT) * 424)}
                  height={14}
                  fill="var(--color-gold-accent)"
                  opacity={0.85}
                />
              )}
              {/* Sharpness polyline */}
              {traj.length > 1 && (
                <polyline
                  fill="none"
                  stroke="var(--color-text)"
                  strokeWidth="2"
                  points={traj
                    .map((p) => {
                      const x = 40 + (p.t / maxT) * 424;
                      const y = 236 - (Math.min(p.sharpness, maxSharp) / maxSharp) * 200;
                      return `${x.toFixed(1)},${y.toFixed(1)}`;
                    })
                    .join(' ')}
                />
              )}
              <text x="42" y="20" fontSize="10.5" fill="var(--color-text-3)" fontFamily="var(--font-mono)">Laplacian Variance</text>
              <text x="380" y="20" fontSize="10.5" fill="var(--color-success)" fontFamily="var(--font-mono)">■ 正面可读段</text>
              <text x="295" y="20" fontSize="10.5" fill="var(--color-gold-ink)" fontFamily="var(--font-mono)">■ 右侧可读段</text>
            </svg>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14, marginTop: 10, fontSize: 13, color: 'var(--color-text-2)' }} className="num">
            <span>正面最长清晰段: <strong>{activeRun.framing.front_best_segment.start_sec}s–{activeRun.framing.front_best_segment.end_sec}s</strong></span>
            <span>右侧最长清晰段: <strong>{activeRun.framing.side_best_segment.start_sec}s–{activeRun.framing.side_best_segment.end_sec}s</strong></span>
          </div>
        </div>
      </div>

      {/* Video Probe + Edit Manifest Provenance */}
      <div className="grid grid--2">
        <div className="card">
          <div className="card__header">
            <span className="card__title"><FileVideo size={17} /> FFprobe 真视频解码探针 &amp; 防重放指纹</span>
            <span className={`badge ${activeRun.video_probe?.decodable ? 'badge--ok' : 'badge--err'}`}>
              {activeRun.video_probe?.decodable ? '可解码' : '异常'}
            </span>
          </div>
          <div className="table-wrap">
            <table className="studio-table">
              <tbody>
                <tr><th>编码与分辨率</th><td className="mono">{activeRun.video_probe?.codec || '—'} · {activeRun.video_probe?.width || 0}×{activeRun.video_probe?.height || 0} @ {activeRun.video_probe?.fps || 0} fps</td></tr>
                <tr><th>成片时长 / 大小</th><td className="mono num">{activeRun.video_probe?.duration_sec ?? '—'} s · {((activeRun.video_probe?.size_bytes || 0) / 1024).toFixed(1)} KB</td></tr>
                <tr><th>文件 SHA-256</th><td className="mono" style={{ wordBreak: 'break-all', fontSize: 12 }}>{activeRun.video_probe?.sha256 || '—'}</td></tr>
                <tr><th>视觉帧指纹</th><td className="mono">{activeRun.video_visual?.visual_fingerprint || '—'}（均值清晰度 {activeRun.video_visual?.mean_sharpness ?? '—'}）</td></tr>
              </tbody>
            </table>
          </div>
        </div>

        <div className="card">
          <div className="card__header">
            <span className="card__title">剪辑清单原片溯源（7.3 节）</span>
            <span className={`badge ${activeRun.manifest?.passed ? 'badge--ok' : 'badge--err'}`}>
              {activeRun.manifest?.passed ? '溯源通过' : '溯源异常'}
            </span>
          </div>
          <div className="table-wrap">
            <table className="studio-table">
              <thead>
                <tr>
                  <th>片段 ID</th>
                  <th>视角角色</th>
                  <th>源任务 ID</th>
                  <th>起止区间</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                {(activeRun.manifest?.clips || []).map((c) => (
                  <tr key={c.clip_id}>
                    <td className="mono">{c.clip_id}</td>
                    <td><span className="badge mono">{c.view_role}</span></td>
                    <td className="mono" style={{ fontSize: 12 }}>{c.source_task_id}</td>
                    <td className="mono num">{c.start_sec}s–{c.end_sec}s</td>
                    <td>
                      <span className={`badge ${c.valid ? 'badge--ok' : 'badge--err'}`}>
                        {c.valid ? '可回溯' : '违规'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}
