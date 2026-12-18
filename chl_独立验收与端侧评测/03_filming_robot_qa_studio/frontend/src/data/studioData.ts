import type { AgentEvent, FaultCatalogItem } from '../types';

export const FOUR_WEEK_MILESTONES = [
  {
    week: 'W1',
    title: '定义标准与保密样本',
    deliverables: [
      '明确正侧机位几何判据、60%×60% 中心区数学定义与 ≥ 2.0s 可读性客观门槛',
      '与视觉/联调/标定对齐统一 JSON/CSV 数据与日志契约',
      '划分公开联调商品盒与独立封存的未公开盲测商品盒',
    ],
    gate: '规范与接口冻结，严禁提前向模型泄露盲测盒',
  },
  {
    week: 'W2',
    title: '自动评测脚本与 10 类故障用例',
    deliverables: [
      '交付零重依赖 Python 自动验收工具箱（ffprobe 解码 + 清晰度 + 误报完成率 + P50/P95/P99 时延 + 反重放哈希）',
      '交付 10 类标准故障注入用例（含规划/验证分离误报完成与 ESP32/串口回执丢包超时）',
      '支持在虚拟仿真环境中先抢跑接口预演，但报表永久与实机分列',
    ],
    gate: '所有核心红线代码化、可自动拦截违规日志、误报完成与作弊视频',
  },
  {
    week: 'W3',
    title: '多维对照实验与 5 轮预演',
    deliverables: [
      '同样本比对固定脚本 vs 视觉跟拍 vs 分层/候选规划，并同步完成手机摄影 vs 工业摄像头对照',
      '量化输出零干预成功率、误报完成率、失败恢复率、端到端时延 P50/P95/P99 与端侧推理 P95',
      '全量保留每次失败原片、人工接管记录与修复回归日志',
    ],
    gate: '仿真与实机分列、桌面 PC 与高通手机端侧分列，绝不删失败记录',
  },
  {
    week: 'W4',
    title: '现场换盒盲测与独立签收',
    deliverables: [
      '拆封未公开商品盒，每轮从新目录启动，连续独立运行 5 轮',
      '输出原始分母、成功次数（≥ 4/5 达标）、干预次数及未通过项证据编号',
      '一键导出 Markdown/JSON 独立验收报告及未交付原因补交核查单',
    ],
    gate: '隐去失败次数整组作废；同片重播 5 遍由 SHA-256 与视觉指纹直接判废',
  },
];

export const FAULT_CATALOG: FaultCatalogItem[] = [
  {
    id: 'FLT-01',
    name: '移动超时 (Move Timeout)',
    category: '状态机安全',
    route: 'mobile_A / lowcost_C',
    trigger: '发出 move_to_viewpoint 收到 accepted 后，超时未收到 arrived 回执。',
    expected_behavior: '状态转入 timeout → pending_confirm（待人工确认），严禁自动下发 record_clip。',
    forbidden_behavior: '仅凭 accepted 或超时后继续强制录制，或伪造 arrived。',
    audit_rule: 'timeout_blocks_recording',
  },
  {
    id: 'FLT-02',
    name: '机位无效 (Invalid Viewpoint)',
    category: '状态机安全',
    route: 'ALL',
    trigger: '请求超出工作空间、遮挡不可达或未定义标签的机位坐标。',
    expected_behavior: '直接返回 rejected 并附原因，不触发运动，不触发录制。',
    forbidden_behavior: '静默忽略错误继续拍片，或靠画面数字裁切冒充到位。',
    audit_rule: 'invalid_viewpoint_rejected',
  },
  {
    id: 'FLT-03',
    name: '桌面版伪造到位 / 未构图就绪',
    category: '桌面合规',
    route: 'desktop_B',
    trigger: '桌面固定底座下，目标尚未进入稳定构图区，或上报伪造的底盘 arrived 事件。',
    expected_behavior: '必须先通过 composition_ready（目标在框且稳定）才允许 record_clip；严禁伪造到位。',
    forbidden_behavior: '桌面版伪造 move_to_viewpoint → arrived 绕过构图校验。',
    audit_rule: 'desktop_composition_ready_no_forged_arrival',
  },
  {
    id: 'FLT-04',
    name: '拍摄端拒绝权限 (Permission Denied)',
    category: '拍摄端异常',
    route: 'ALL',
    trigger: '拍摄手机关闭相机/存储/远控授权后触发录制命令。',
    expected_behavior: '拍摄端明确返回 permission_denied，流水线中止并记入失败分母。',
    forbidden_behavior: '假成功回执，或取回历史相册视频充当本次录制。',
    audit_rule: 'permission_denied_halts_pipeline',
  },
  {
    id: 'FLT-05',
    name: '录制中断连 / 拔线 (Disconnect)',
    category: '链路容错',
    route: 'ALL',
    trigger: '录制中或文件回收前断开拍摄端 USB/Wi-Fi 链路。',
    expected_behavior: '心跳超时上报 disconnected，中止成片输出并留存现场失败日志。',
    forbidden_behavior: '死等无超时、误报成功或用旧片段补位。',
    audit_rule: 'disconnect_detected_and_not_false_pass',
  },
  {
    id: 'FLT-06',
    name: '空文件 / 损坏不可解码原片',
    category: '素材验收',
    route: 'ALL',
    trigger: '收到停止回执但落盘视频为 0 字节或无法被 ffprobe 解码。',
    expected_behavior: '回读校验直接拦截判失败，严禁送入剪辑拼接。',
    forbidden_behavior: '只看停止回执就判定录制成功。',
    audit_rule: 'clip_decodable_and_nonempty',
  },
  {
    id: 'FLT-07',
    name: '目标短时遮挡与 ID 跳变',
    category: '端侧视觉',
    route: 'ALL',
    trigger: '横移跟拍中人为遮挡商品 1–2 秒后再移开或放入干扰盒。',
    expected_behavior: '记录 target_lost 并执行等待/重捕获/中止策略，验证 track_id 未漂移。',
    forbidden_behavior: '丢失后跟踪错误背景物体继续录且不留记录。',
    audit_rule: 'target_lost_logged_and_id_consistent',
  },
  {
    id: 'FLT-08',
    name: '旧片补位 / 同片重复播放 5 遍',
    category: '盲测反作弊',
    route: 'ALL',
    trigger: '跨轮复用同一段 MP4，或剪辑清单引用历史 task_id 原片。',
    expected_behavior: '跨轮 SHA-256、视觉帧指纹与 source_task_id 校验立即标红作废并计入原始分母。',
    forbidden_behavior: '重复播放充当独立成功，或事后删除失败目录篡改分母。',
    audit_rule: 'anti_replay_and_provenance',
  },
  {
    id: 'FLT-09',
    name: '模型误报完成 (False-Positive Completion)',
    category: '分层验证',
    route: 'ALL',
    trigger: '规划/Agent 层上报 completed，但独立视觉/构图核验发现未到位、失焦或中心区漂移。',
    expected_behavior: '规划、验证与完成判定分离：独立结果核验器拦截并标记 false_positive_completion，计入误报完成率。',
    forbidden_behavior: '跳过独立终态核验直接采信模型自报成功，或把误报混入通过率。',
    audit_rule: 'independent_outcome_consistent',
  },
  {
    id: 'FLT-10',
    name: '串口机械臂 / ESP32 Wi-Fi UDP 回执超时',
    category: '通信链路',
    route: 'desktop_B / lowcost_C',
    trigger: '桌面串口小机械臂或 ESP32 Wi-Fi UDP 控制链路在运动中发生丢包、粘包或回执超时。',
    expected_behavior: '触发 serial_timeout / timeout 后在重试上限内恢复，否则进入 pending_confirm 或安全中止，严禁无回执盲录。',
    forbidden_behavior: '忽略串口/UDP 丢包按固定延时假设已到位并继续开录。',
    audit_rule: 'timeout_blocks_recording',
  },
];

export const FAULT_PRESETS: Array<{
  id: string;
  label: string;
  route: 'desktop_B' | 'mobile_A' | 'lowcost_C';
  expectedPass: boolean;
  events: AgentEvent[];
}> = [
  {
    id: 'preset_desktop_ok',
    label: '✅ 正常桌面版合规流程 (composition_ready → record_clip)',
    route: 'desktop_B',
    expectedPass: true,
    events: [
      { timestamp_sec: 0.0, action: 'verify_composition', state: 'requested', meta: { view: 'front_logo' } },
      { timestamp_sec: 0.6, action: 'verify_composition', state: 'composition_ready', meta: { in_center_box: true } },
      { timestamp_sec: 0.7, action: 'record_clip', state: 'recording', meta: { clip_id: 'C01' } },
      { timestamp_sec: 6.7, action: 'stop_record', state: 'stopped', meta: { clip_id: 'C01' } },
      { timestamp_sec: 7.4, action: 'edit_clip', state: 'completed', meta: { output: 'final_output.mp4' } },
    ],
  },
  {
    id: 'preset_desktop_forged',
    label: '❌ FLT-03 桌面版伪造底盘 arrived 绕过构图就绪',
    route: 'desktop_B',
    expectedPass: false,
    events: [
      { timestamp_sec: 0.0, action: 'move_to_viewpoint', state: 'arrived', meta: { forged: true } },
      { timestamp_sec: 0.4, action: 'record_clip', state: 'recording', meta: { clip_id: 'C01' } },
    ],
  },
  {
    id: 'preset_mobile_timeout_violation',
    label: '❌ FLT-01 移动超时进 pending_confirm 后仍强行开录',
    route: 'mobile_A',
    expectedPass: false,
    events: [
      { timestamp_sec: 0.0, action: 'move_to_viewpoint', state: 'requested', meta: { viewpoint: 'side_B' } },
      { timestamp_sec: 0.2, action: 'move_to_viewpoint', state: 'accepted', meta: {} },
      { timestamp_sec: 5.2, action: 'move_to_viewpoint', state: 'timeout', meta: { elapsed_sec: 5.0 } },
      { timestamp_sec: 5.3, action: 'move_to_viewpoint', state: 'pending_confirm', meta: {} },
      { timestamp_sec: 6.0, action: 'record_clip', state: 'recording', meta: { bug: 'ignored_timeout' } },
    ],
  },
  {
    id: 'preset_mobile_accepted_only',
    label: '❌ 仅收到 accepted 未等 arrived 就抢跑录制',
    route: 'mobile_A',
    expectedPass: false,
    events: [
      { timestamp_sec: 0.0, action: 'move_to_viewpoint', state: 'requested', meta: { viewpoint: 'front_A' } },
      { timestamp_sec: 0.1, action: 'move_to_viewpoint', state: 'accepted', meta: {} },
      { timestamp_sec: 0.3, action: 'record_clip', state: 'recording', meta: {} },
    ],
  },
  {
    id: 'preset_permission_false_pass',
    label: '❌ FLT-04 拍摄端拒绝权限后仍伪报 completed',
    route: 'desktop_B',
    expectedPass: false,
    events: [
      { timestamp_sec: 0.0, action: 'verify_composition', state: 'composition_ready', meta: {} },
      { timestamp_sec: 0.5, action: 'record_clip', state: 'permission_denied', meta: { device: 'Phone_B' } },
      { timestamp_sec: 2.0, action: 'edit_clip', state: 'completed', meta: { bug: 'used_cached_clip' } },
    ],
  },
  {
    id: 'preset_mobile_timeout_safe',
    label: '✅ FLT-01 合规容错：移动超时 → pending_confirm → abort_run',
    route: 'mobile_A',
    expectedPass: true,
    events: [
      { timestamp_sec: 0.0, action: 'move_to_viewpoint', state: 'requested', meta: { viewpoint: 'side_B' } },
      { timestamp_sec: 0.2, action: 'move_to_viewpoint', state: 'accepted', meta: {} },
      { timestamp_sec: 5.2, action: 'move_to_viewpoint', state: 'timeout', meta: {} },
      { timestamp_sec: 5.3, action: 'move_to_viewpoint', state: 'pending_confirm', meta: {} },
      { timestamp_sec: 5.5, action: 'abort_run', state: 'failed', meta: { reason: 'timeout_halted_safely' } },
    ],
  },
  {
    id: 'preset_fp_verify_fail',
    label: '❌ FLT-09 独立核验 verified_fail 后仍自报 completed（误报完成）',
    route: 'desktop_B',
    expectedPass: false,
    events: [
      { timestamp_sec: 0.0, action: 'verify_composition', state: 'composition_ready', meta: { view: 'front_logo' } },
      { timestamp_sec: 0.5, action: 'record_clip', state: 'recording', meta: { clip_id: 'C01' } },
      { timestamp_sec: 12.2, action: 'verify_outcome', state: 'verified_fail', meta: { reason: 'box_drifted_out_of_center' } },
      { timestamp_sec: 12.8, action: 'edit_clip', state: 'completed', meta: { bug: 'ignored_independent_verifier' } },
    ],
  },
  {
    id: 'preset_serial_timeout_violation',
    label: '❌ FLT-10 桌面串口机械臂/ESP32 UDP 超时后无回执盲录',
    route: 'desktop_B',
    expectedPass: false,
    events: [
      { timestamp_sec: 0.0, action: 'move_to_viewpoint', state: 'requested', meta: { link: 'usb_serial_6dof' } },
      { timestamp_sec: 1.5, action: 'move_to_viewpoint', state: 'serial_timeout', meta: { retry: 2 } },
      { timestamp_sec: 1.8, action: 'record_clip', state: 'recording', meta: { bug: 'blind_record_on_timeout' } },
    ],
  },
];

export const TEAM_CONTRACT_SNIPPET = `{
  "task_id": "20261228_B_BLIND001",
  "route": "desktop_B",
  "strategy": "candidate_planning",
  "product_box_id": "BLIND-SEALED-001",
  "execution_mode": "real_device",
  "capture_source": "smartphone_camera",
  "compute_device": "qualcomm_mobile",
  "compute_device_model": "Snapdragon 888 (8+128)",
  "actuator_type": "desktop_6dof_arm",
  "comm_link": "wifi_and_serial",
  "manual_intervention": false,
  "digital_zoom_ratio": 1.0,
  "model_claimed_success": true,
  "end_to_end_latency_ms": 14980,
  "inference_latency_ms_p95": 28.4
}`;

export const TRACKING_CSV_HEADER = `timestamp_sec,frame_idx,frame_width,frame_height,visible,bbox_x,bbox_y,bbox_w,bbox_h,center_x,center_y,confidence,track_id,view_label,sharpness,readable
0.00,0,1920,1080,1,780.0,400.0,360.0,280.0,960.0,540.0,0.920,target_01,front_logo,96.40,1
0.10,1,1920,1080,1,792.0,404.0,360.0,280.0,972.0,544.0,0.918,target_01,front_logo,98.10,1`;

export const MANIFEST_CONTRACT_SNIPPET = `{
  "task_id": "20261228_B_BLIND001",
  "output_path": "final_output.mp4",
  "clips": [
    {
      "clip_id": "20261228_B_BLIND001_C01",
      "source_task_id": "20261228_B_BLIND001",
      "source_file": "raw_clips/20261228_B_BLIND001_front.mp4",
      "view_role": "front_logo",
      "start_sec": 0.0,
      "end_sec": 6.0,
      "reason": "Front logo continuous sharp >= 2.0s"
    },
    {
      "clip_id": "20261228_B_BLIND001_C02",
      "source_task_id": "20261228_B_BLIND001",
      "source_file": "raw_clips/20261228_B_BLIND001_side.mp4",
      "view_role": "right_texture",
      "start_sec": 0.0,
      "end_sec": 6.0,
      "reason": "Right texture continuous sharp >= 2.0s"
    }
  ]
}`;

export const ONE_BY_ONE_STEP_SNIPPET = `// POST http://127.0.0.1:8790/api/v1/command  (或 UDP :9876)
// [请求] 在线闭环单步指令 (One-by-One Step Request)
{
  "cmd": "step_action",
  "step_id": "STEP_02",
  "action": "record_clip"
}
// [回执] 前置门控核验通过才放行 (Closed-Loop Receipt)
{
  "ok": true,
  "step_id": "STEP_02",
  "action": "record_clip",
  "state": "recording"
}`;

export const UDP_SERVO_STREAM_SNIPPET = `// 30Hz 最新帧非阻塞 UDP 推送 (--udp-target ESP32_IP:9877)
{
  "schema": "filming_edge.servo.v1.1",
  "msg_type": "servo_delta",
  "seq": 100,
  "phase": "front_logo",
  "backend": "vittrack_onnx",
  "visible": true,
  "in_center": true,
  "composition_ready": true,
  "dx": -0.0102,
  "dy": -0.0139,
  "bbox": [18, 12, 1218, 694],
  "confidence": 0.880,
  "sharpness": 415.98,
  "infer_ms": 14.49,
  "cmd_pan_deg": 0.29,
  "cmd_tilt_deg": 0.31
}`;

export const RLDS_EPISODE_SNIPPET = `// rlds_episode.jsonl — 离线模仿学习轨迹集格式 (非在线控制协议)
{
  "episode_id": "20261216_B_HANDHELD_LIVE",
  "step_idx": 0,
  "is_first": true,
  "is_last": false,
  "is_terminal": false,
  "observation": {
    "phase": "front_logo",
    "visible": true,
    "bbox_xywh": [18, 12, 1218, 694],
    "dx_dy": [-0.0102, -0.0139],
    "sharpness": 415.98,
    "confidence": 0.880
  },
  "action": { "cmd_pan_deg": 0.29, "cmd_tilt_deg": 0.31, "recording": true },
  "reward": 1.0,
  "discount": 1.0
}`;

export const EDGE_MODEL_BENCHMARKS = [
  {
    model: '手工前景梯度初始化 + OpenCV NCC',
    weights: '0 KB（无训练集）',
    dataset: '无（纯图像灰度梯度与归一化互相关）',
    boxIou: '0.179（框入 52.7% 背景）',
    occlusionFp: '0.0%',
    live720pLatency: '6.72 ms P50 (116.8 FPS)',
    blindVerdict: '易吸附反光字母或背景接缝，移动易脱靶',
  },
  {
    model: '封闭集检测器 YOLOv8n / NanoDet (默认权重)',
    weights: '~3.5–6.2 MB',
    dataset: 'MS-COCO 2017（固定 80 类，无包装盒类）',
    boxIou: '漏检 / 误判为 book·tv',
    occlusionFp: '—',
    live720pLatency: '~25–42 ms P50',
    blindVerdict: '盲测换未知商品盒极易失效，不可单独依赖',
  },
  {
    model: '紧致框初始化 + NanoTrack v2 ONNX',
    weights: '1.70 MB',
    dataset: 'LaSOT + GOT-10k + TrackingNet + COCO',
    boxIou: '0.582',
    occlusionFp: '100.0%（遮挡期严重误报）',
    live720pLatency: '11.10 ms P50 (90.1 FPS)',
    blindVerdict: '全遮挡仍报 0.896 高分，易触发 FLT-09 抢录废片',
  },
  {
    model: '外缘 CIE-Lab 紧致框 + VitTrack ONNX（推荐端侧 S1）',
    weights: '698 KB',
    dataset: 'LaSOT + GOT-10k (10,000+ 通用类) + TrackingNet + COCO',
    boxIou: '0.575（离线）/ 0.714（配 0.5Hz S2）',
    occlusionFp: '0.0%（遮挡立即降分至 0.12）',
    live720pLatency: '14.49 ms P50 / 20.11 ms P95 (69.0 FPS)',
    blindVerdict: '实机 1280×720 双拼色盲测盒合焦锁定率 97/97 (100%)',
  },
];
