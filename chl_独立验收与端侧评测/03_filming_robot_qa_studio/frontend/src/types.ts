export type WorkspaceView =
  | 'overview'
  | 'slides'
  | 'spec'
  | 'evaluator'
  | 'faults'
  | 'compare'
  | 'planner'
  | 'blindtest';

export interface ForkCommitItem {
  sha: string;
  short_sha: string;
  message: string;
  date: string;
  author: string;
  html_url: string;
}

export interface ForkFileItem {
  path: string;
  status: string;
  category: 'prompt' | 'python' | 'docs' | 'output_test' | string;
  additions: number;
  deletions: number;
  size_bytes?: number;
  content: string;
  patch: string;
  blob_url: string;
  raw_url: string;
}

export interface ForkRepoSnapshot {
  id: string;
  owner: string;
  repo: string;
  upstream: string;
  branch: string;
  title: string;
  tagline: string;
  repo_url: string;
  upstream_url: string;
  compare_url: string;
  base_sha: string;
  head_sha: string;
  head_short_sha: string;
  total_files_changed: number;
  total_additions: number;
  total_deletions: number;
  commits: ForkCommitItem[];
  files: ForkFileItem[];
}

export interface CompiledPlannerScenario {
  id: string;
  label: string;
  route: string;
  scene: Record<string, unknown>;
  plan: {
    task_cohesion?: {
      task_sequence?: string[];
      step_instructions?: string[];
      target_view_roles?: string[];
    };
    expected_postconditions?: Record<string, unknown>;
    safety_and_audit_gates?: string[];
    instruction_summary?: string;
  };
  agent_events: AgentEvent[];
  edit_manifest: Record<string, unknown>;
}

export interface MicrosoftForksBundle {
  generated_at: string;
  schema_version: string;
  repos: ForkRepoSnapshot[];
  compiled_scenarios: CompiledPlannerScenario[];
}

export type ThemeMode = 'light' | 'dark';

export interface TrajectoryPoint {
  t: number;
  nx: number;
  ny: number;
  visible: boolean;
  in_center: boolean;
  view_label: string;
  sharpness: number;
  confidence: number;
  track_id: string;
  readable: boolean;
}

export interface SegmentWindow {
  start_sec: number;
  end_sec: number;
  duration_sec: number;
}

export interface FramingReport {
  total_frames: number;
  visible_frames: number;
  center_hit_frames: number;
  center_hit_rate: number;
  center_hit_pass: boolean;
  front_readable_sec: number;
  front_readable_pass: boolean;
  front_best_segment: SegmentWindow;
  side_readable_sec: number;
  side_readable_pass: boolean;
  side_best_segment: SegmentWindow;
  mean_center_offset_norm: number;
  rms_jitter_norm: number;
  id_switches: number;
  occlusion_events: number;
  trajectory: TrajectoryPoint[];
  issues: string[];
}

export interface StateMachineViolation {
  index: number;
  timestamp_sec: number;
  rule: string;
  severity: string;
  message: string;
}

export interface StateMachineReport {
  route: string;
  event_count: number;
  event_span_ms?: number;
  move_requests: number;
  record_starts: number;
  target_lost_count: number;
  fault_events_count?: number;
  recovered_fault_count?: number;
  agent_claimed_completed?: boolean;
  final_state: string;
  checks: Record<string, boolean>;
  violations: StateMachineViolation[];
  passed: boolean;
}

export interface ManifestClipReport {
  clip_id: string;
  source_task_id: string;
  source_file: string;
  view_role: string;
  start_sec: number;
  end_sec: number;
  duration_sec: number;
  reason: string;
  valid: boolean;
}

export interface ManifestReport {
  task_id: string;
  output_path: string;
  clip_count: number;
  total_manifest_duration_sec: number;
  order_valid: boolean;
  old_clip_reuse_detected: boolean;
  clips: ManifestClipReport[];
  issues: string[];
  passed: boolean;
}

export interface VideoProbe {
  exists?: boolean;
  decodable?: boolean;
  size_bytes?: number;
  duration_sec?: number;
  width?: number;
  height?: number;
  fps?: number;
  nb_frames?: number;
  codec?: string;
  sha256?: string;
  error?: string;
}

export interface VideoVisual {
  sampled_frames?: number;
  mean_sharpness?: number;
  min_sharpness?: number;
  max_sharpness?: number;
  visual_fingerprint?: string;
  timeline?: Array<{ timestamp_sec: number; roi_sharpness: number }>;
}

export interface RunReport {
  task_id: string;
  route: string;
  strategy: string;
  product_box_id: string;
  execution_mode: string;
  capture_source?: string;
  compute_device: string;
  compute_device_model?: string;
  actuator_type?: string;
  comm_link?: string;
  manual_intervention: boolean;
  run_dir: string;
  overall_pass: boolean;
  logic_pass?: boolean;
  model_claimed_success?: boolean;
  false_positive_completion?: boolean;
  had_fault?: boolean;
  fault_recovered?: boolean;
  end_to_end_latency_ms?: number;
  inference_latency_ms_p50?: number | null;
  inference_latency_ms_p95?: number | null;
  checks: Record<string, boolean>;
  disqualifiers: string[];
  issues: string[];
  video_probe: VideoProbe;
  video_visual: VideoVisual;
  framing: FramingReport;
  state_machine: StateMachineReport;
  manifest: ManifestReport;
  round_index?: number;
}

export interface LatencySummary {
  p50: number;
  p95: number;
  p99: number;
  mean: number;
}

export interface BlindSuiteReport {
  raw_denominator: number;
  required_rounds: number;
  required_passes: number;
  pass_count: number;
  fail_count: number;
  manual_intervention_count: number;
  pass_rate: number;
  false_positive_count?: number;
  false_positive_rate?: number;
  fault_exposed_count?: number;
  fault_recovered_count?: number;
  recovery_rate?: number | null;
  latency_ms?: LatencySummary;
  execution_mode_breakdown?: {
    real_device: number;
    simulation: number;
  };
  anti_replay_clean: boolean;
  replay_violations: string[];
  suite_passed: boolean;
  rounds: RunReport[];
}

export interface FailedRunDigest {
  task_id: string;
  product_box_id: string;
  execution_mode?: string;
  capture_source?: string;
  false_positive_completion?: boolean;
  issues: string[];
}

export interface BenchmarkBucketSummary {
  key?: string;
  label: string;
  raw_denominator: number;
  pass_count: number;
  fail_count: number;
  pass_rate: number;
  manual_interventions: number;
  false_positive_count?: number;
  false_positive_rate?: number;
  fault_exposed_count?: number;
  fault_recovered_count?: number;
  recovery_rate?: number | null;
  mean_center_hit_rate: number;
  mean_front_readable_sec: number;
  mean_side_readable_sec: number;
  mean_rms_jitter_norm: number;
  mean_sharpness?: number;
  total_id_switches: number;
  latency_p50_ms?: number;
  latency_p95_ms?: number;
  latency_p99_ms?: number;
  mean_inf_p95_ms?: number | null;
  failed_runs: FailedRunDigest[];
}

export interface StrategySummary extends BenchmarkBucketSummary {
  strategy: string;
  acceptance_eligible?: boolean;
}

export interface CaptureSourceSummary extends BenchmarkBucketSummary {
  capture_source: string;
}

export interface ExecutionModeSummary extends BenchmarkBucketSummary {
  execution_mode: string;
  logic_pass_count?: number;
  logic_pass_rate?: number;
}

export interface ComparisonReport {
  total_runs_audited: number;
  real_runs_count?: number;
  simulation_runs_count?: number;
  strategies: StrategySummary[];
  capture_sources?: CaptureSourceSummary[];
  execution_modes?: ExecutionModeSummary[];
  simulation_strategies?: StrategySummary[];
}

export interface StudioDataset {
  blind_suite: BlindSuiteReport;
  comparison: ComparisonReport;
  comparison_runs: RunReport[];
}

export interface FaultCatalogItem {
  id: string;
  name: string;
  category: string;
  route: string;
  trigger: string;
  expected_behavior: string;
  forbidden_behavior: string;
  audit_rule: string;
}

export interface AgentEvent {
  timestamp_sec: number;
  action: string;
  state: string;
  meta?: Record<string, unknown>;
}
