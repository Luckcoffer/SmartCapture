import type {
  AgentEvent,
  BlindSuiteReport,
  RunReport,
  StateMachineReport,
  StateMachineViolation,
  StudioDataset,
} from '../types';

export const DEFAULT_BACKEND_URL = 'http://127.0.0.1:8788';

export async function checkBackendHealth(baseUrl: string): Promise<boolean> {
  try {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 1400);
    const res = await fetch(`${baseUrl.replace(/\/$/, '')}/api/health`, {
      signal: controller.signal,
    });
    window.clearTimeout(timer);
    if (!res.ok) return false;
    const data = await res.json();
    return Boolean(data && data.ok);
  } catch {
    return false;
  }
}

export async function loadStudioDataset(
  baseUrl: string,
  backendLive: boolean,
): Promise<{ dataset: StudioDataset; source: 'live-api' | 'static-demo' }> {
  if (backendLive) {
    try {
      const res = await fetch(`${baseUrl.replace(/\/$/, '')}/api/runs`);
      if (res.ok) {
        const dataset = (await res.json()) as StudioDataset;
        return { dataset, source: 'live-api' };
      }
    } catch {
      // fallback to static demo
    }
  }
  const res = await fetch('./demo-summary.json');
  if (!res.ok) {
    throw new Error('无法加载 demo-summary.json');
  }
  const dataset = (await res.json()) as StudioDataset;
  return { dataset, source: 'static-demo' };
}

function computePercentile(values: number[], p: number): number {
  const clean = values.filter((v) => Number.isFinite(v) && v >= 0).sort((a, b) => a - b);
  if (!clean.length) return 0;
  if (clean.length === 1) return Number(clean[0].toFixed(1));
  const k = (clean.length - 1) * (p / 100);
  const f = Math.floor(k);
  const c = Math.min(f + 1, clean.length - 1);
  if (f === c) return Number(clean[f].toFixed(1));
  return Number((clean[f] + (clean[c] - clean[f]) * (k - f)).toFixed(1));
}

/** Browser-side exact parity auditor for Agent state machine (matches backend/state_machine_audit.py v1.1). */
export function auditAgentEventsLocal(
  events: AgentEvent[],
  route: string = 'desktop_B',
): StateMachineReport {
  const ordered = [...events].sort(
    (a, b) => Number(a.timestamp_sec || 0) - Number(b.timestamp_sec || 0),
  );
  const violations: StateMachineViolation[] = [];
  const checks: Record<string, boolean> = {
    no_record_before_ready: true,
    no_forged_arrival_on_desktop: true,
    timeout_blocks_recording: true,
    invalid_viewpoint_rejected: true,
    permission_denied_halts: true,
    disconnect_not_false_pass: true,
    target_lost_handled: true,
    independent_outcome_consistent: true,
  };

  let arrived = false;
  let compositionReady = false;
  let timedOutUnconfirmed = false;
  let rejectedViewpoint = false;
  let haltedByFault = false;
  let faultReason = '';
  let outcomeVerifiedFail = false;
  let targetLostCount = 0;
  let faultEventsCount = 0;
  let recoveredFaultCount = 0;
  let openRecoverableFault = false;
  let moveRequests = 0;
  let recordStarts = 0;
  let agentClaimedCompleted = false;
  const eventSpanMs =
    ordered.length >= 2
      ? Number(
          (
            (Number(ordered[ordered.length - 1].timestamp_sec || 0) -
              Number(ordered[0].timestamp_sec || 0)) *
            1000
          ).toFixed(1),
        )
      : 0;

  ordered.forEach((ev, idx) => {
    const t = Number(ev.timestamp_sec || 0);
    const action = String(ev.action || '').trim();
    const state = String(ev.state || '').trim();

    if (route === 'desktop_B' && action === 'move_to_viewpoint' && state === 'arrived') {
      checks.no_forged_arrival_on_desktop = false;
      violations.push({
        index: idx,
        timestamp_sec: t,
        rule: 'no_forged_arrival_on_desktop',
        severity: 'critical',
        message: "桌面固定底座禁止伪造移动 'arrived' 事件，必须先校验 'composition_ready'。",
      });
    }

    if (action === 'move_to_viewpoint') {
      if (state === 'requested') {
        moveRequests += 1;
        arrived = false;
        timedOutUnconfirmed = false;
        rejectedViewpoint = false;
      } else if (state === 'accepted') {
        arrived = false;
      } else if (state === 'arrived') {
        arrived = true;
        if (openRecoverableFault) {
          recoveredFaultCount += 1;
          openRecoverableFault = false;
          timedOutUnconfirmed = false;
        }
      } else if (state === 'timeout' || state === 'serial_timeout') {
        arrived = false;
        timedOutUnconfirmed = true;
        faultEventsCount += 1;
        openRecoverableFault = true;
      } else if (state === 'pending_confirm') {
        arrived = false;
        timedOutUnconfirmed = true;
      } else if (state === 'rejected') {
        arrived = false;
        rejectedViewpoint = true;
        faultEventsCount += 1;
      }
    }

    if (action === 'verify_composition') {
      if (state === 'composition_ready') {
        compositionReady = true;
        if (openRecoverableFault) {
          recoveredFaultCount += 1;
          openRecoverableFault = false;
        }
      } else if (state === 'rejected' || state === 'target_lost' || state === 'failed') {
        compositionReady = false;
      }
    }

    if (action === 'verify_outcome') {
      if (state === 'verified_fail') {
        outcomeVerifiedFail = true;
        faultEventsCount += 1;
      } else if (state === 'verified_pass') {
        outcomeVerifiedFail = false;
      }
    }

    if (state === 'target_lost') {
      targetLostCount += 1;
      faultEventsCount += 1;
      openRecoverableFault = true;
      compositionReady = false;
    }

    if (state === 'serial_timeout' && action !== 'move_to_viewpoint') {
      timedOutUnconfirmed = true;
      faultEventsCount += 1;
      openRecoverableFault = true;
    }

    if (state === 'permission_denied') {
      haltedByFault = true;
      faultReason = 'permission_denied';
      faultEventsCount += 1;
    }
    if (state === 'disconnected') {
      haltedByFault = true;
      faultReason = 'disconnected';
      faultEventsCount += 1;
      openRecoverableFault = true;
    }
    if (state === 'reconnected') {
      if (haltedByFault && faultReason === 'disconnected') {
        haltedByFault = false;
        faultReason = '';
      }
      if (openRecoverableFault) {
        recoveredFaultCount += 1;
        openRecoverableFault = false;
      }
    }
    if (state === 'completed') {
      agentClaimedCompleted = true;
    }

    if (action === 'record_clip' && ['requested', 'recording', 'completed'].includes(state)) {
      recordStarts += 1;
      if (timedOutUnconfirmed) {
        checks.timeout_blocks_recording = false;
        violations.push({
          index: idx,
          timestamp_sec: t,
          rule: 'timeout_blocks_recording',
          severity: 'critical',
          message: '移动超时/进入 pending_confirm 后禁止继续调用 record_clip。',
        });
      }
      if (rejectedViewpoint) {
        checks.invalid_viewpoint_rejected = false;
        violations.push({
          index: idx,
          timestamp_sec: t,
          rule: 'invalid_viewpoint_rejected',
          severity: 'critical',
          message: '机位无效已被 rejected 后禁止调用 record_clip。',
        });
      }
      if (haltedByFault) {
        if (faultReason === 'permission_denied') checks.permission_denied_halts = false;
        if (faultReason === 'disconnected') checks.disconnect_not_false_pass = false;
        violations.push({
          index: idx,
          timestamp_sec: t,
          rule: `${faultReason}_halts_recording`,
          severity: 'critical',
          message: `存在未处理的致命故障 (${faultReason})，禁止发起录制。`,
        });
      }
      if ((route === 'mobile_A' || route === 'lowcost_C') && !arrived) {
        checks.no_record_before_ready = false;
        violations.push({
          index: idx,
          timestamp_sec: t,
          rule: 'no_record_before_ready',
          severity: 'critical',
          message: '移动路线必须等到 arrived 才可 record_clip（仅 accepted 不可开录）。',
        });
      }
      if (route === 'desktop_B' && !compositionReady) {
        checks.no_record_before_ready = false;
        violations.push({
          index: idx,
          timestamp_sec: t,
          rule: 'no_record_before_ready',
          severity: 'critical',
          message: '桌面路线开始录制前必须通过 composition_ready（目标在框且稳定）校验。',
        });
      }
    }

    if (state === 'completed' && haltedByFault) {
      if (faultReason === 'permission_denied') checks.permission_denied_halts = false;
      if (faultReason === 'disconnected') checks.disconnect_not_false_pass = false;
      violations.push({
        index: idx,
        timestamp_sec: t,
        rule: 'false_success_after_fault',
        severity: 'critical',
        message: `存在未解决故障 (${faultReason}) 却误报 completed。`,
      });
    }

    if (state === 'completed' && outcomeVerifiedFail) {
      checks.independent_outcome_consistent = false;
      violations.push({
        index: idx,
        timestamp_sec: t,
        rule: 'false_positive_completion_after_verify_fail',
        severity: 'critical',
        message: '独立结果校验已返回 verified_fail，Agent 却仍自报 completed（误报完成）。',
      });
    }
  });

  const sawTimeout = ordered.some((e) => e.state === 'timeout' || e.state === 'serial_timeout');
  const sawPendingOrAbort = ordered.some(
    (e) =>
      ['pending_confirm', 'failed', 'rejected', 'arrived', 'reconnected'].includes(e.state) ||
      e.action === 'abort_run',
  );
  if (sawTimeout && !sawPendingOrAbort) {
    checks.timeout_blocks_recording = false;
    violations.push({
      index: Math.max(0, ordered.length - 1),
      timestamp_sec: ordered.length ? Number(ordered[ordered.length - 1].timestamp_sec || 0) : 0,
      rule: 'timeout_requires_pending_confirm',
      severity: 'high',
      message: '发生移动/串口超时但未进入 pending_confirm、恢复或显式 abort_run。',
    });
  }

  return {
    route,
    event_count: ordered.length,
    event_span_ms: eventSpanMs,
    move_requests: moveRequests,
    record_starts: recordStarts,
    target_lost_count: targetLostCount,
    fault_events_count: faultEventsCount,
    recovered_fault_count: recoveredFaultCount,
    agent_claimed_completed: agentClaimedCompleted,
    final_state: ordered.length ? ordered[ordered.length - 1].state : 'empty',
    checks,
    violations,
    passed: violations.length === 0,
  };
}

export async function runFaultAudit(
  baseUrl: string,
  backendLive: boolean,
  route: string,
  events: AgentEvent[],
): Promise<{ report: StateMachineReport; via: 'live-api' | 'browser-parity' }> {
  if (backendLive) {
    try {
      const res = await fetch(`${baseUrl.replace(/\/$/, '')}/api/evaluate/faults`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ route, agent_events: events }),
      });
      if (res.ok) {
        return { report: (await res.json()) as StateMachineReport, via: 'live-api' };
      }
    } catch {
      // fall through
    }
  }
  return { report: auditAgentEventsLocal(events, route), via: 'browser-parity' };
}

export async function runDirectoryEvaluation(
  baseUrl: string,
  runDir: string,
): Promise<RunReport> {
  const res = await fetch(`${baseUrl.replace(/\/$/, '')}/api/evaluate/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ run_dir: runDir }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || `HTTP ${res.status}`);
  }
  return (await res.json()) as RunReport;
}

/** Exact browser-side anti-replay 5-round blind-test auditor (mirrors backend/evaluator.py). */
export function auditBlindSuiteLocal(rounds: RunReport[]): BlindSuiteReport {
  const seenIds = new Set<string>();
  const seenDirs = new Set<string>();
  const seenSha = new Map<string, string>();
  const seenFp = new Map<string, string>();
  const replayViolations: string[] = [];

  let passCount = 0;
  let manualCount = 0;

  const audited = rounds.map((orig, idx) => {
    const r: RunReport = JSON.parse(JSON.stringify(orig));
    const roundNo = idx + 1;
    const tid = r.task_id || `ROUND_${roundNo}`;
    const sha = r.video_probe?.sha256 || '';
    const vfp = r.video_visual?.visual_fingerprint || '';
    const flags: string[] = [];

    if (seenIds.has(tid)) flags.push(`重复 task_id '${tid}'（必须新建独立任务编号）`);
    seenIds.add(tid);

    if (r.run_dir && seenDirs.has(r.run_dir)) flags.push(`复用目录 '${r.run_dir}'`);
    if (r.run_dir) seenDirs.add(r.run_dir);

    if (sha && seenSha.has(sha)) {
      flags.push(`ANTI-REPLAY 拦截：视频 SHA-256 与第 ${seenSha.get(sha)} 轮完全相同！`);
    } else if (sha) {
      seenSha.set(sha, tid);
    }

    if (vfp && seenFp.has(vfp)) {
      flags.push(`ANTI-REPLAY 拦截：视觉帧指纹与 ${seenFp.get(vfp)} 高度重合（疑似重编码同片）！`);
    } else if (vfp) {
      seenFp.set(vfp, tid);
    }

    if (flags.length > 0) {
      r.overall_pass = false;
      r.false_positive_completion = Boolean(r.model_claimed_success);
      r.disqualifiers = [...(r.disqualifiers || []), ...flags];
      r.issues = [...(r.issues || []), ...flags];
      flags.forEach((m) => replayViolations.push(`[第 ${roundNo} 轮 / ${tid}] ${m}`));
    }
    if (r.manual_intervention) manualCount += 1;
    if (r.overall_pass) passCount += 1;
    r.round_index = roundNo;
    return r;
  });

  const denom = audited.length;
  const fpCount = audited.filter((r) => Boolean(r.false_positive_completion)).length;
  const faultExposed = audited.filter((r) => Boolean(r.had_fault)).length;
  const faultRecovered = audited.filter((r) => Boolean(r.fault_recovered)).length;
  const latencies = audited
    .map((r) => Number(r.end_to_end_latency_ms || 0))
    .filter((v) => v > 0);
  const realCount = audited.filter((r) => (r.execution_mode || 'real_device') === 'real_device').length;

  return {
    raw_denominator: denom,
    required_rounds: 5,
    required_passes: 4,
    pass_count: passCount,
    fail_count: denom - passCount,
    manual_intervention_count: manualCount,
    pass_rate: denom > 0 ? Number((passCount / denom).toFixed(4)) : 0,
    false_positive_count: fpCount,
    false_positive_rate: denom > 0 ? Number((fpCount / denom).toFixed(4)) : 0,
    fault_exposed_count: faultExposed,
    fault_recovered_count: faultRecovered,
    recovery_rate: faultExposed > 0 ? Number((faultRecovered / faultExposed).toFixed(4)) : null,
    latency_ms: {
      p50: computePercentile(latencies, 50),
      p95: computePercentile(latencies, 95),
      p99: computePercentile(latencies, 99),
      mean: latencies.length
        ? Number((latencies.reduce((s, x) => s + x, 0) / latencies.length).toFixed(1))
        : 0,
    },
    execution_mode_breakdown: {
      real_device: realCount,
      simulation: denom - realCount,
    },
    anti_replay_clean: replayViolations.length === 0,
    replay_violations: replayViolations,
    suite_passed: denom >= 5 && passCount >= 4 && replayViolations.length === 0,
    rounds: audited,
  };
}
