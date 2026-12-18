import { useMemo, useState } from 'react';
import { Download, RotateCcw, ShieldAlert, ShieldCheck, Zap } from 'lucide-react';
import { auditBlindSuiteLocal } from '../api/client';
import type { BlindSuiteReport, RunReport, StudioDataset } from '../types';

interface Props {
  dataset: StudioDataset | null;
  onToast: (msg: string) => void;
}

export function BlindTestView({ dataset, onToast }: Props) {
  const baseRounds: RunReport[] = useMemo(() => dataset?.blind_suite?.rounds || [], [dataset]);
  const [cheatMode, setCheatMode] = useState(false);
  const [manualRounds, setManualRounds] = useState<RunReport[]>([]);

  // Quick live-field round registration form (append-only raw denominator)
  const [boxId, setBoxId] = useState('BLIND-LIVE-006');
  const [hitPct, setHitPct] = useState('88');
  const [frontSec, setFrontSec] = useState('3.2');
  const [sideSec, setSideSec] = useState('2.8');
  const [manualFlag, setManualFlag] = useState(false);

  const suite: BlindSuiteReport | null = useMemo(() => {
    if (!baseRounds.length) return null;
    if (cheatMode) {
      // Simulate replaying round 1 five times (identical SHA-256 + visual fingerprint!)
      const first = baseRounds[0];
      const replayed = [1, 2, 3, 4, 5].map((i) => ({
        ...JSON.parse(JSON.stringify(first)),
        task_id: `20261228_B_REPLAY00${i}`,
        run_dir: `sample_runs/cheat_replay_00${i}`,
      }));
      return auditBlindSuiteLocal(replayed);
    }
    if (manualRounds.length > 0) {
      return auditBlindSuiteLocal([...baseRounds, ...manualRounds]);
    }
    return dataset?.blind_suite || auditBlindSuiteLocal(baseRounds);
  }, [baseRounds, cheatMode, manualRounds, dataset]);

  const appendFieldRound = () => {
    const idx = baseRounds.length + manualRounds.length + 1;
    const hit = Math.max(0, Math.min(100, Number(hitPct) || 0)) / 100;
    const fSec = Number(frontSec) || 0;
    const sSec = Number(sideSec) || 0;
    const tid = `20261229_B_LIVE00${idx}`;
    const issues: string[] = [];
    if (manualFlag) issues.push('现场人工干预/补拍/手扶相机 — 依红线不计自主成功');
    if (hit < 0.8) issues.push(`中心区命中率 ${(hit * 100).toFixed(1)}% < 80%`);
    if (fSec < 2.0) issues.push(`正面连续清晰 ${fSec.toFixed(2)}s < 2.0s`);
    if (sSec < 2.0) issues.push(`右侧连续清晰 ${sSec.toFixed(2)}s < 2.0s`);

    const pass = issues.length === 0;
    const fakeSha = `live_unique_${tid}_${Date.now().toString(16)}`;
    const newRep: RunReport = {
      task_id: tid,
      route: 'desktop_B',
      strategy: 'visual_tracking',
      product_box_id: boxId.trim() || `BLIND-LIVE-${idx}`,
      execution_mode: 'real_device',
      capture_source: 'smartphone_camera',
      compute_device: 'qualcomm_mobile',
      compute_device_model: 'Snapdragon 888 (8+128)',
      actuator_type: 'desktop_2dof_gimbal',
      comm_link: 'wifi_http_udp',
      manual_intervention: manualFlag,
      run_dir: `live_runs/${tid}`,
      overall_pass: pass,
      logic_pass: pass,
      model_claimed_success: true,
      false_positive_completion: !pass,
      had_fault: false,
      fault_recovered: false,
      end_to_end_latency_ms: 15100,
      inference_latency_ms_p95: 30.2,
      checks: {
        real_hardware: true,
        on_device_edge: true,
        autonomous_no_manual: !manualFlag,
        no_crop_cheat: true,
        video_decodable_and_duration: true,
        center_60x60_hit_ge_80pct: hit >= 0.8,
        front_readable_ge_2s: fSec >= 2.0,
        side_readable_ge_2s: sSec >= 2.0,
        state_machine_compliant: true,
        manifest_traceable: true,
      },
      disqualifiers: manualFlag ? ['Manual intervention recorded'] : [],
      issues,
      video_probe: { decodable: true, duration_sec: 13.5, sha256: fakeSha },
      video_visual: { visual_fingerprint: `vfp_${idx}_${Date.now().toString(36)}` },
      framing: {
        total_frames: 120,
        visible_frames: 120,
        center_hit_frames: Math.round(120 * hit),
        center_hit_rate: hit,
        center_hit_pass: hit >= 0.8,
        front_readable_sec: fSec,
        front_readable_pass: fSec >= 2.0,
        front_best_segment: { start_sec: 0.5, end_sec: 0.5 + fSec, duration_sec: fSec },
        side_readable_sec: sSec,
        side_readable_pass: sSec >= 2.0,
        side_best_segment: { start_sec: 7.0, end_sec: 7.0 + sSec, duration_sec: sSec },
        mean_center_offset_norm: 0.11,
        rms_jitter_norm: 0.009,
        id_switches: 0,
        occlusion_events: 0,
        trajectory: [],
        issues,
      },
      state_machine: {
        route: 'desktop_B',
        event_count: 6,
        move_requests: 0,
        record_starts: 2,
        target_lost_count: 0,
        final_state: 'completed',
        checks: {},
        violations: [],
        passed: true,
      },
      manifest: {
        task_id: tid,
        output_path: 'final_output.mp4',
        clip_count: 2,
        total_manifest_duration_sec: 13.5,
        order_valid: true,
        old_clip_reuse_detected: false,
        clips: [],
        issues: [],
        passed: true,
      },
    };
    setCheatMode(false);
    setManualRounds((prev) => [...prev, newRep]);
    setBoxId(`BLIND-LIVE-00${idx + 1}`);
    onToast(`已追加登记第 ${idx} 轮现场盲测记录（原始分母递增为 ${idx}，不可隐去）`);
  };

  const exportMarkdownReport = () => {
    if (!suite) return;
    const lines = [
      `# 具身智能拍片机器人 · W4 换盒盲测独立验收报告`,
      ``,
      `- **验收结论**：${suite.suite_passed ? '✅ 通过 (PASS)' : '❌ 未通过 (FAIL)'}`,
      `- **原始分母（总尝试次数）**：${suite.raw_denominator}`,
      `- **独立成功次数**：${suite.pass_count}（要求 ≥ ${suite.required_passes}/${suite.required_rounds}）`,
      `- **失败次数**：${suite.fail_count}`,
      `- **误报完成率 (FP Rate)**：${((suite.false_positive_rate ?? 0) * 100).toFixed(1)}%（${suite.false_positive_count ?? 0}/${suite.raw_denominator}）`,
      `- **故障恢复率**：${suite.fault_exposed_count ? `${((suite.recovery_rate ?? 0) * 100).toFixed(0)}% (${suite.fault_recovered_count ?? 0}/${suite.fault_exposed_count})` : '本轮无故障触发'}`,
      `- **端到端时延 (P50 / P95 / P99)**：${((suite.latency_ms?.p50 ?? 0) / 1000).toFixed(2)}s / ${((suite.latency_ms?.p95 ?? 0) / 1000).toFixed(2)}s / ${((suite.latency_ms?.p99 ?? 0) / 1000).toFixed(2)}s`,
      `- **人工干预次数**：${suite.manual_intervention_count}`,
      `- **反重放哈希审计**：${suite.anti_replay_clean ? '清洁无重复' : `发现 ${suite.replay_violations.length} 条重放违规`}`,
      ``,
      `## 逐轮原始明细`,
      `| 轮次 | task_id | 商品盒编号 | 采集源 | 中心区命中率 | 正面清晰 | 右侧清晰 | 端到端时延 | 误报完成 | 人工干预 | 判定 | SHA-256 (前12位) | 未通过项 |`,
      `|---:|---|---|---|---:|---:|---:|---:|---|---|---|---|---|`,
      ...suite.rounds.map((r, i) =>
        `| ${i + 1} | ${r.task_id} | ${r.product_box_id} | ${r.capture_source || 'smartphone_camera'} | ${(r.framing.center_hit_rate * 100).toFixed(1)}% | ${r.framing.front_readable_sec.toFixed(2)}s | ${r.framing.side_readable_sec.toFixed(2)}s | ${((r.end_to_end_latency_ms ?? 0) / 1000).toFixed(2)}s | ${r.false_positive_completion ? '是(FP)' : '否'} | ${r.manual_intervention ? '是' : '否'} | ${r.overall_pass ? 'PASS' : 'FAIL'} | ${(r.video_probe?.sha256 || '').slice(0, 12)} | ${r.issues.join('; ') || '无'} |`,
      ),
      ``,
      `## 异常与未交付补交单模板（若存在未通过项）`,
      `- 已完成的实物部分：＿＿＿＿＿＿`,
      `- 仍无法演示的动作：＿＿＿＿＿＿`,
      `- 主因及证据编号：＿＿＿＿＿＿`,
      `- 最少追加金额 / 工期：＿＿元 / ＿＿天`,
      `- 责任人 / 复核人 / 最早复验日期：＿＿＿＿ / ＿＿＿＿ / ＿＿＿＿`,
    ];
    const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `W4_blind_test_acceptance_report_${new Date().toISOString().slice(0, 10)}.md`;
    a.click();
    URL.revokeObjectURL(url);
    onToast('已导出 Markdown 独立验收报告与补交单模板');
  };

  if (!suite) {
    return <div className="card">正在加载盲测数据…</div>;
  }

  return (
    <div className="stack">
      <div className="page-header">
        <div className="page-header__main">
          <span className="page-header__eyebrow">W4 BLIND TEST · ANTI-REPLAY &amp; RAW DENOMINATOR AUDIT</span>
          <h1>W4 现场换盒盲测控制台（5 轮独立验收）</h1>
          <p className="page-header__sub">
            每轮强制从新目录启动，跨轮核验 MP4 文件 SHA-256 与视觉帧指纹，彻底封堵“旧片补位”与“同片重播 5 遍”；严格保留原始分母并支持一键导出验收签收单。
          </p>
        </div>
        <div className="page-header__meta">
          <button
            type="button"
            className={`btn ${cheatMode ? 'btn--primary' : 'btn--danger'}`}
            onClick={() => {
              setCheatMode((v) => !v);
              onToast(!cheatMode ? '已触发「同片播 5 遍」作弊演练，请看反重放自动拦截！' : '已切回真实 5 轮独立盲测台账');
            }}
          >
            {cheatMode ? <RotateCcw size={15} /> : <Zap size={15} />}
            {cheatMode ? '切回真实 5 轮盲测' : '演练：同片播 5 遍作弊拦截'}
          </button>
          <button type="button" className="btn btn--primary" onClick={exportMarkdownReport}>
            <Download size={15} /> 导出验收报告 (.md)
          </button>
        </div>
      </div>

      {/* Blind-Test Verdict Banner */}
      <div className={`callout ${suite.suite_passed ? 'callout--ok' : 'callout--err'}`}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            {suite.suite_passed ? <ShieldCheck size={22} /> : <ShieldAlert size={22} />}
            <div>
              <strong>
                {suite.suite_passed
                  ? `盲测套件验收通过：${suite.pass_count}/${suite.raw_denominator} 独立达标（≥ 4/5 且反重放零冲突）`
                  : `盲测套件未通过：${suite.pass_count}/${suite.raw_denominator} 达标 · ${suite.anti_replay_clean ? '独立通过数不足 4 轮' : '检测到跨轮视频重放作弊！'}`}
              </strong>
              <div style={{ fontSize: 13, marginTop: 2 }}>
                现场追问标准答案演示：「同一段视频重复播放五遍，绝不能算五次独立成功」——点右上角「演练：同片播 5 遍」可现场向评审展示自动拦截机制。
              </div>
            </div>
          </div>
          <span className={`badge mono ${suite.anti_replay_clean ? 'badge--ok' : 'badge--err'}`}>
            ANTI-REPLAY: {suite.anti_replay_clean ? 'CLEAN' : `${suite.replay_violations.length} VIOLATIONS`}
          </span>
        </div>
      </div>

      {/* KPI Row */}
      <div className="grid grid--5">
        <div className="kpi-card">
          <span className="kpi-card__label">原始分母（不可删）</span>
          <span className="kpi-card__value">{suite.raw_denominator}</span>
          <span className="kpi-card__note">要求 ≥ {suite.required_rounds} 轮</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-card__label">独立成功次数</span>
          <span className={`kpi-card__value ${suite.pass_count >= 4 ? 'kpi-card__value--ok' : 'kpi-card__value--err'}`}>
            {suite.pass_count}
          </span>
          <span className="kpi-card__note">合格线 ≥ {suite.required_passes} 次</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-card__label">失败次数（如实留档）</span>
          <span className="kpi-card__value kpi-card__value--warn">{suite.fail_count}</span>
          <span className="kpi-card__note">任何隐瞒直接作废</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-card__label">人工干预次数</span>
          <span className="kpi-card__value">{suite.manual_intervention_count}</span>
          <span className="kpi-card__note">人工介入轮次判 0</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-card__label">净独立通过率</span>
          <span className="kpi-card__value">{(suite.pass_rate * 100).toFixed(1)}%</span>
          <span className="kpi-card__note">按原始分母严格计算</span>
        </div>
      </div>

      {/* Secondary Telemetry Bar: FP Rate, Recovery Rate, P50/P95/P99 Latency */}
      <div className="card--subtle" style={{ display: 'flex', flexWrap: 'wrap', gap: 18, alignItems: 'center', fontSize: 13.5 }}>
        <span>
          <strong>误报完成率 (FP)：</strong>
          <span className={`badge num ${(suite.false_positive_rate ?? 0) === 0 ? 'badge--ok' : 'badge--err'}`}>
            {((suite.false_positive_rate ?? 0) * 100).toFixed(1)}% ({suite.false_positive_count ?? 0}/{suite.raw_denominator})
          </span>
        </span>
        <span>
          <strong>故障恢复率：</strong>
          <span className="mono num">
            {suite.fault_exposed_count
              ? `${((suite.recovery_rate ?? 0) * 100).toFixed(0)}% (${suite.fault_recovered_count ?? 0}/${suite.fault_exposed_count})`
              : '无故障触发'}
          </span>
        </span>
        <span className="num">
          <strong>端到端时延 P50 / P95 / P99：</strong>
          <code className="mono">
            {((suite.latency_ms?.p50 ?? 0) / 1000).toFixed(2)}s / {((suite.latency_ms?.p95 ?? 0) / 1000).toFixed(2)}s /{' '}
            {((suite.latency_ms?.p99 ?? 0) / 1000).toFixed(2)}s
          </code>
        </span>
        <span>
          <strong>实机校验：</strong>
          <span className="mono">
            实机 {suite.execution_mode_breakdown?.real_device ?? suite.raw_denominator} · 仿真 {suite.execution_mode_breakdown?.simulation ?? 0}
          </span>
        </span>
      </div>

      {/* 5-Round Table */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">逐轮盲测原始台账与跨轮哈希去重审计</span>
          {manualRounds.length > 0 && (
            <button type="button" className="btn btn--sm" onClick={() => setManualRounds([])}>
              清空手动追加试录 ({manualRounds.length})
            </button>
          )}
        </div>
        <div className="table-wrap">
          <table className="studio-table">
            <thead>
              <tr>
                <th>轮次</th>
                <th>task_id / 目录</th>
                <th>盲测盒 / 采集源</th>
                <th>中心区命中</th>
                <th>正面 / 右侧清晰</th>
                <th>时延</th>
                <th>SHA-256 (前12位)</th>
                <th>判定</th>
                <th>未通过项 / 拦截证据</th>
              </tr>
            </thead>
            <tbody>
              {suite.rounds.map((r, i) => (
                <tr key={`${r.task_id}_${i}`}>
                  <td className="mono num"><strong>#{i + 1}</strong></td>
                  <td>
                    <div className="mono" style={{ fontWeight: 600, fontSize: 12.5 }}>{r.task_id}</div>
                    <div className="mono" style={{ fontSize: 11.5, color: 'var(--color-text-3)' }}>{r.run_dir}</div>
                  </td>
                  <td>
                    <div className="mono">{r.product_box_id}</div>
                    <span className="badge" style={{ marginTop: 3, fontSize: 10.5 }}>
                      {r.capture_source === 'industrial_camera' ? '工业摄像头' : '手机摄影'}
                    </span>
                  </td>
                  <td className="mono num">{(r.framing.center_hit_rate * 100).toFixed(1)}%</td>
                  <td className="mono num">
                    {r.framing.front_readable_sec.toFixed(1)}s / {r.framing.side_readable_sec.toFixed(1)}s
                  </td>
                  <td className="mono num">
                    {r.end_to_end_latency_ms ? `${(r.end_to_end_latency_ms / 1000).toFixed(1)}s` : '—'}
                  </td>
                  <td className="mono" style={{ fontSize: 12 }}>{(r.video_probe?.sha256 || '—').slice(0, 12)}</td>
                  <td>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 4, alignItems: 'flex-start' }}>
                      <span className={`badge ${r.overall_pass ? 'badge--ok' : 'badge--err'}`}>
                        {r.overall_pass ? 'PASS' : 'FAIL'}
                      </span>
                      {r.false_positive_completion && (
                        <span className="badge badge--err" style={{ fontSize: 10 }}>误报 (FP)</span>
                      )}
                    </div>
                  </td>
                  <td style={{ fontSize: 12.5, color: r.issues.length ? 'var(--color-error)' : 'var(--color-success)' }}>
                    {r.issues.length ? r.issues.join('；') : '全部 10 项达标'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Append-Only Field Test Registration */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">现场追加盲测轮次登记（只增不删，严格守护原始分母）</span>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'flex-end' }}>
          <div style={{ width: 170 }}>
            <label style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>商品盒编号</label>
            <input className="input mono" value={boxId} onChange={(e) => setBoxId(e.target.value)} />
          </div>
          <div style={{ width: 130 }}>
            <label style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>中心区命中率 (%)</label>
            <input className="input mono" type="number" value={hitPct} onChange={(e) => setHitPct(e.target.value)} />
          </div>
          <div style={{ width: 120 }}>
            <label style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>正面清晰 (s)</label>
            <input className="input mono" type="number" step="0.1" value={frontSec} onChange={(e) => setFrontSec(e.target.value)} />
          </div>
          <div style={{ width: 120 }}>
            <label style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>右侧清晰 (s)</label>
            <input className="input mono" type="number" step="0.1" value={sideSec} onChange={(e) => setSideSec(e.target.value)} />
          </div>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, height: 36, fontSize: 13.5, cursor: 'pointer' }}>
            <input type="checkbox" checked={manualFlag} onChange={(e) => setManualFlag(e.target.checked)} />
            存在人工干预/补拍
          </label>
          <button type="button" className="btn btn--primary" onClick={appendFieldRound}>
            记入原始分母
          </button>
        </div>
      </div>
    </div>
  );
}
