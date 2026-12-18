import { useEffect, useState } from 'react';
import { Copy, Lock, Plus, ShieldCheck } from 'lucide-react';
import {
  EDGE_MODEL_BENCHMARKS,
  MANIFEST_CONTRACT_SNIPPET,
  ONE_BY_ONE_STEP_SNIPPET,
  RLDS_EPISODE_SNIPPET,
  TEAM_CONTRACT_SNIPPET,
  TRACKING_CSV_HEADER,
  UDP_SERVO_STREAM_SNIPPET,
} from '../data/studioData';

interface SealedBoxEntry {
  id: string;
  tier: 'public' | 'blind_sealed';
  shapeSpec: string;
  frontCue: string;
  sideCue: string;
  sealed: boolean;
}

const BOX_STORAGE_KEY = 'filming-qa-sealed-boxes-v1';

const DEFAULT_BOXES: SealedBoxEntry[] = [
  {
    id: 'PUBLIC-SAMPLE-A',
    tier: 'public',
    shapeSpec: '哑光硬纸盒（约 18×12×8 cm）',
    frontCue: '高对比正面印刷商标',
    sideCue: '右侧斜纹/条码与材质纹理',
    sealed: false,
  },
  {
    id: 'PUBLIC-SAMPLE-B',
    tier: 'public',
    shapeSpec: '半反光彩盒（约 14×10×6 cm）',
    frontCue: '居中英文+图形标识',
    sideCue: '右侧细字参数与压纹',
    sealed: false,
  },
  {
    id: 'BLIND-SEALED-001',
    tier: 'blind_sealed',
    shapeSpec: '未公开盲测盒 #1（前 3 周保密）',
    frontCue: '现场拆封核对正面商标',
    sideCue: '现场拆封核对右侧纹理',
    sealed: true,
  },
  {
    id: 'BLIND-SEALED-002',
    tier: 'blind_sealed',
    shapeSpec: '未公开盲测盒 #2（前 3 周保密）',
    frontCue: '现场拆封核对正面商标',
    sideCue: '现场拆封核对右侧纹理',
    sealed: true,
  },
];

interface Props {
  onToast: (msg: string) => void;
}

export function SpecContractView({ onToast }: Props) {
  const [boxes, setBoxes] = useState<SealedBoxEntry[]>(() => {
    try {
      const raw = localStorage.getItem(BOX_STORAGE_KEY);
      return raw ? (JSON.parse(raw) as SealedBoxEntry[]) : DEFAULT_BOXES;
    } catch {
      return DEFAULT_BOXES;
    }
  });
  const [newId, setNewId] = useState('');
  const [newTier, setNewTier] = useState<'public' | 'blind_sealed'>('blind_sealed');
  const [newShape, setNewShape] = useState('');

  useEffect(() => {
    try {
      localStorage.setItem(BOX_STORAGE_KEY, JSON.stringify(boxes));
    } catch {
      // ignore storage errors
    }
  }, [boxes]);

  const copyText = (text: string, label: string) => {
    navigator.clipboard?.writeText(text);
    onToast(`已复制 ${label}，可直接发给队友对齐接口`);
  };

  const addBox = () => {
    if (!newId.trim()) return;
    setBoxes((prev) => [
      ...prev,
      {
        id: newId.trim(),
        tier: newTier,
        shapeSpec: newShape.trim() || '待现场拆封登记尺寸与材质',
        frontCue: newTier === 'blind_sealed' ? 'W4 现场拆封确认' : '正面商标清晰区',
        sideCue: newTier === 'blind_sealed' ? 'W4 现场拆封确认' : '右侧纹理清晰区',
        sealed: newTier === 'blind_sealed',
      },
    ]);
    setNewId('');
    setNewShape('');
    onToast('已登记到本机浏览器样本台账（不会上传到公开 Git 仓库）');
  };

  return (
    <div className="stack">
      <div className="page-header">
        <div className="page-header__main">
          <span className="page-header__eyebrow">W1 SPECIFICATION · VIEWPOINT, FRAMING &amp; DATA CONTRACT</span>
          <h1>W1 验收规范、几何定义与团队统一接口契约</h1>
          <p className="page-header__sub">
            把「正侧机位、60%×60% 目标中心区、连续清晰 ≥ 2.0s 可读性」写成可机检的数学与接口标准，同时隔离公开联调样本与未公开盲测盒。
          </p>
        </div>
      </div>

      {/* Geometry & Framing Visual Diagrams */}
      <div className="grid grid--2">
        <div className="card">
          <div className="card__header">
            <span className="card__title">① 60% × 60% 目标中心构图区数学定义</span>
            <span className="badge badge--ok">可见帧命中率 ≥ 80%</span>
          </div>
          <div className="svg-stage">
            <svg viewBox="0 0 480 270" width="100%" role="img" aria-label="60%x60% 中心构图区示意图">
              <rect x="0" y="0" width="480" height="270" fill="var(--color-surface)" stroke="var(--color-border-strong)" strokeWidth="2" />
              {/* Outer danger/margin zone */}
              <text x="12" y="22" fontSize="11" fill="var(--color-text-3)" fontFamily="var(--font-mono)">16:9 Frame (W × H)</text>
              {/* Safe 60% x 60% box: x in [96, 384], y in [54, 216] */}
              <rect
                x="96"
                y="54"
                width="288"
                height="162"
                fill="var(--color-success-soft)"
                stroke="var(--color-success)"
                strokeWidth="2"
                strokeDasharray="6 4"
              />
              {/* Crosshair */}
              <line x1="240" y1="54" x2="240" y2="216" stroke="var(--color-success)" strokeWidth="1" opacity="0.45" />
              <line x1="96" y1="135" x2="384" y2="135" stroke="var(--color-success)" strokeWidth="1" opacity="0.45" />
              {/* Labels */}
              <text x="104" y="72" fontSize="11.5" fontWeight="700" fill="var(--color-success)" fontFamily="var(--font-mono)">
                SAFE ZONE: x∈[0.20W, 0.80W], y∈[0.20H, 0.80H]
              </text>
              {/* Margin callouts */}
              <text x="20" y="138" fontSize="10.5" fill="var(--color-text-3)" fontFamily="var(--font-mono)">0.20W</text>
              <text x="415" y="138" fontSize="10.5" fill="var(--color-text-3)" fontFamily="var(--font-mono)">0.20W</text>
              <text x="220" y="38" fontSize="10.5" fill="var(--color-text-3)" fontFamily="var(--font-mono)">0.20H</text>
              <text x="220" y="248" fontSize="10.5" fill="var(--color-text-3)" fontFamily="var(--font-mono)">0.20H</text>
              {/* Sample Target Box */}
              <rect x="195" y="96" width="90" height="78" fill="var(--color-gold-soft)" stroke="var(--color-gold-accent)" strokeWidth="2" />
              <circle cx="240" cy="135" r="4.5" fill="var(--color-text)" />
              <text x="204" y="122" fontSize="11" fontWeight="600" fill="var(--color-gold-ink)">商品目标盒</text>
              <text x="210" y="156" fontSize="10" fill="var(--color-text-2)" fontFamily="var(--font-mono)">(cx, cy) ✓</text>
            </svg>
          </div>
          <p style={{ marginTop: 12, fontSize: 13.5, color: 'var(--color-text-2)' }}>
            判定公式：<code className="mono">hit_rate = center_hit_frames / visible_frames ≥ 0.80</code>。遮挡帧（<code className="mono">visible = false</code>）单列统计遮挡次数并核验恢复后 <code className="mono">track_id</code> 未跳变。
          </p>
        </div>

        <div className="card">
          <div className="card__header">
            <span className="card__title">② 正侧机位几何定义与反裁切边界</span>
            <span className="badge badge--gold">方位角变化 ≥ 25°</span>
          </div>
          <div className="svg-stage">
            <svg viewBox="0 0 480 270" width="100%" role="img" aria-label="正侧机位俯视几何示意图">
              <rect x="0" y="0" width="480" height="270" fill="var(--color-surface)" stroke="var(--color-border-strong)" strokeWidth="2" />
              <text x="12" y="22" fontSize="11" fill="var(--color-text-3)" fontFamily="var(--font-mono)">Top-Down Viewpoint Geometry</text>
              {/* Product box at center */}
              <rect x="200" y="74" width="80" height="56" fill="var(--color-gold-soft)" stroke="var(--color-text)" strokeWidth="2.5" />
              <line x1="200" y1="130" x2="280" y2="130" stroke="var(--color-success)" strokeWidth="4" />
              <line x1="280" y1="74" x2="280" y2="130" stroke="var(--color-gold-accent)" strokeWidth="4" />
              <text x="214" y="106" fontSize="12" fontWeight="700" fill="var(--color-text)">商品盒</text>
              <text x="212" y="146" fontSize="11" fontWeight="700" fill="var(--color-success)">正面商标</text>
              <text x="288" y="106" fontSize="11" fontWeight="700" fill="var(--color-gold-ink)">右侧纹理</text>

              {/* Viewpoint A: Front */}
              <rect x="216" y="210" width="48" height="24" fill="var(--color-accent)" />
              <text x="223" y="226" fontSize="11" fill="var(--color-on-accent)" fontFamily="var(--font-mono)">机位 A</text>
              <line x1="240" y1="210" x2="240" y2="136" stroke="var(--color-success)" strokeWidth="2" strokeDasharray="4 3" />
              <text x="128" y="226" fontSize="11" fill="var(--color-text-2)">正面夹角 ≤ 20°</text>

              {/* Viewpoint B: Right-Side */}
              <rect x="366" y="170" width="52" height="24" fill="var(--color-gold-accent)" />
              <text x="373" y="186" fontSize="11" fill="#FAF6EC" fontFamily="var(--font-mono)">机位 B</text>
              <line x1="366" y1="178" x2="284" y2="112" stroke="var(--color-gold-accent)" strokeWidth="2" strokeDasharray="4 3" />
              <path d="M 240 185 A 68 68 0 0 0 322 156" fill="none" stroke="var(--color-text-2)" strokeWidth="1.5" />
              <text x="294" y="196" fontSize="11" fontWeight="700" fill="var(--color-gold-ink)" fontFamily="var(--font-mono)">Δψ ≥ 25°</text>
              <text x="304" y="248" fontSize="11" fill="var(--color-error)">禁止数字裁切/变焦 &gt; 1.15× 冒充换位</text>
            </svg>
          </div>
          <p style={{ marginTop: 12, fontSize: 13.5, color: 'var(--color-text-2)' }}>
            桌面版固定云台只能原地转向：对静止商品原地转向无法露出不可见侧面，测试时按约定由转台或指定操作人转动商品并显式记录操作人；移动版必须固定商品由机器自主换位。
          </p>
        </div>
      </div>

      {/* Team Contracts */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">③ 团队统一数据与日志接口契约（直接发给视觉/联调/拍摄端）</span>
          <span className="badge mono">schema v1.1.0</span>
        </div>
        <div className="grid grid--3">
          <div className="stack" style={{ gap: 8 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong className="mono">run_meta.json</strong>
              <button type="button" className="btn btn--sm" onClick={() => copyText(TEAM_CONTRACT_SNIPPET, 'run_meta.json')}>
                <Copy size={13} /> 复制
              </button>
            </div>
            <pre className="code-block">{TEAM_CONTRACT_SNIPPET}</pre>
          </div>

          <div className="stack" style={{ gap: 8 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong className="mono">tracking_frames.csv</strong>
              <button type="button" className="btn btn--sm" onClick={() => copyText(TRACKING_CSV_HEADER, 'tracking_frames.csv')}>
                <Copy size={13} /> 复制
              </button>
            </div>
            <pre className="code-block">{TRACKING_CSV_HEADER}</pre>
          </div>

          <div className="stack" style={{ gap: 8 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong className="mono">edit_manifest.json</strong>
              <button type="button" className="btn btn--sm" onClick={() => copyText(MANIFEST_CONTRACT_SNIPPET, 'edit_manifest.json')}>
                <Copy size={13} /> 复制
              </button>
            </div>
            <pre className="code-block">{MANIFEST_CONTRACT_SNIPPET}</pre>
          </div>
        </div>
      </div>

      {/* Hardware Topology & Isolation Baseline (v1.1) */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">④ 硬件拓扑、端侧合规与多源对照登记口径（v1.1 新增）</span>
          <span className="badge badge--gold">手机 vs 工业相机 · 实机 vs 仿真分列</span>
        </div>
        <div className="grid grid--4">
          <div className="card--subtle">
            <strong style={{ fontSize: 14 }}>高通计算手机端侧红线</strong>
            <p style={{ fontSize: 13, color: 'var(--color-text-2)', marginTop: 6 }}>
              轻量视觉检测/跟踪（NCNN / MNN / TFLite + OpenCV）须在真实高通安卓计算手机运行，并记录 <code className="mono">compute_device_model</code> 与推理 <code className="mono">P95</code>；桌面 PC 跑分严禁替代实机验收。
            </p>
          </div>
          <div className="card--subtle">
            <strong style={{ fontSize: 14 }}>手机摄影 vs 工业摄像头</strong>
            <p style={{ fontSize: 13, color: 'var(--color-text-2)', marginTop: 6 }}>
              支持以 <code className="mono">capture_source</code> 区分 <code className="mono">smartphone_camera</code>（局域网 Wi-Fi/HTTP 控制与回传）与 <code className="mono">industrial_camera</code>，在同一商品盒上量化对比清晰度、抖动与端到端时延。
            </p>
          </div>
          <div className="card--subtle">
            <strong style={{ fontSize: 14 }}>桌面小臂 / 云台与串口链路</strong>
            <p style={{ fontSize: 13, color: 'var(--color-text-2)', marginTop: 6 }}>
              统一登记 <code className="mono">actuator_type</code>（二轴云台 / 桌面六轴臂）与 <code className="mono">comm_link</code>（Wi-Fi UDP / USB 串口）；丢包或回执超时必须走 <code className="mono">FLT-10</code> 审计阻断盲录。
            </p>
          </div>
          <div className="card--subtle">
            <strong style={{ fontSize: 14 }}>规划 / 验证 / 终态三分离</strong>
            <p style={{ fontSize: 13, color: 'var(--color-text-2)', marginTop: 6 }}>
              虚拟仿真仅记入 <code className="mono">simulation</code> 独立分栏用于逻辑预演；模型自报完成但独立核验未通过一律计入<strong>误报完成率（FP Rate）</strong>。
            </p>
          </div>
        </div>
      </div>

      {/* Protocol Distinction & Real-Hardware Edge Vision Benchmark (v1.2 Sync) */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">⑤ 在线闭环协议（One-by-One Step）vs 30Hz 云台流 vs 离线 RLDS 数据集格式边界</span>
          <span className="badge badge--ok">双向 HTTP REST :8790 + UDP :9876 已落地</span>
        </div>
        <p style={{ fontSize: 13.5, color: 'var(--color-text-2)', marginBottom: 12 }}>
          <strong>One-by-One Step 与 RLDS 是两种完全不同用途的数据格式：</strong>运行期高层动作必须用 <strong>One-by-One Step 闭环请求—回执 JSON</strong>（前置条件不满足直接拒止），底层云台追拍走 <strong>30Hz 非阻塞 UDP 最新帧单行 JSON</strong>（容量=1 零队列积压），而 <strong>RLDS</strong> 仅在采集结束后旁路导出给模仿学习（ACT / SmolVLA）离线训练，绝不用作实时控制总线。
        </p>
        <div className="grid grid--3">
          <div className="stack" style={{ gap: 8 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong className="mono">1. 在线闭环：One-by-One Step</strong>
              <button type="button" className="btn btn--sm" onClick={() => copyText(ONE_BY_ONE_STEP_SNIPPET, 'One-by-One Step 协议')}>
                <Copy size={13} /> 复制
              </button>
            </div>
            <pre className="code-block">{ONE_BY_ONE_STEP_SNIPPET}</pre>
          </div>
          <div className="stack" style={{ gap: 8 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong className="mono">2. 在线 30Hz：UDP servo_delta</strong>
              <button type="button" className="btn btn--sm" onClick={() => copyText(UDP_SERVO_STREAM_SNIPPET, 'UDP servo_delta 协议')}>
                <Copy size={13} /> 复制
              </button>
            </div>
            <pre className="code-block">{UDP_SERVO_STREAM_SNIPPET}</pre>
          </div>
          <div className="stack" style={{ gap: 8 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong className="mono">3. 离线训练：RLDS JSONL</strong>
              <button type="button" className="btn btn--sm" onClick={() => copyText(RLDS_EPISODE_SNIPPET, 'RLDS 离线样本格式')}>
                <Copy size={13} /> 复制
              </button>
            </div>
            <pre className="code-block">{RLDS_EPISODE_SNIPPET}</pre>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card__header">
          <span className="card__title">⑥ 高通手机 1280×720 真机实拍视觉模型选型证据表（S2 0.5Hz 异步语义 + S1 30Hz VitTrack）</span>
          <span className="badge badge--gold">VitTrack 698 KB · 遮挡零误报</span>
        </div>
        <div className="table-wrap">
          <table className="studio-table">
            <thead>
              <tr>
                <th>候选视觉方案</th>
                <th>权重体积</th>
                <th>预训练数据集</th>
                <th>包装盒紧致度 IoU</th>
                <th>全遮挡误报率</th>
                <th>真机 720p 单帧耗时</th>
                <th>盲测工程结论</th>
              </tr>
            </thead>
            <tbody>
              {EDGE_MODEL_BENCHMARKS.map((row) => (
                <tr key={row.model}>
                  <td><strong>{row.model}</strong></td>
                  <td className="mono">{row.weights}</td>
                  <td>{row.dataset}</td>
                  <td className="mono">{row.boxIou}</td>
                  <td className="mono">{row.occlusionFp}</td>
                  <td className="mono">{row.live720pLatency}</td>
                  <td>{row.blindVerdict}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Local Sealed Blind-Test Box Registry */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">
            <Lock size={17} />
            验收样本台账（公开联调盒 vs 本地保密盲测盒）
          </span>
          <span className="badge badge--warn">仅存于本机浏览器 localStorage，不进公开仓库</span>
        </div>
        <div className="table-wrap">
          <table className="studio-table">
            <thead>
              <tr>
                <th>样本编号</th>
                <th>隔离级别</th>
                <th>外观/尺寸描述</th>
                <th>正面商标核验点</th>
                <th>右侧纹理核验点</th>
                <th>封存状态</th>
              </tr>
            </thead>
            <tbody>
              {boxes.map((b) => (
                <tr key={b.id}>
                  <td className="mono"><strong>{b.id}</strong></td>
                  <td>
                    <span className={`badge ${b.tier === 'blind_sealed' ? 'badge--err' : 'badge--ok'}`}>
                      {b.tier === 'blind_sealed' ? '未公开盲测盒' : '公开联调样本'}
                    </span>
                  </td>
                  <td>{b.shapeSpec}</td>
                  <td>{b.frontCue}</td>
                  <td>{b.sideCue}</td>
                  <td>
                    <span className={`badge ${b.sealed ? 'badge--gold' : ''}`}>
                      <ShieldCheck size={12} /> {b.sealed ? '已封存保密' : '已开放联调'}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, marginTop: 14 }}>
          <input
            className="input mono"
            style={{ maxWidth: 220 }}
            value={newId}
            onChange={(e) => setNewId(e.target.value)}
            placeholder="如 BLIND-SEALED-003"
          />
          <select
            className="select"
            style={{ maxWidth: 180 }}
            value={newTier}
            onChange={(e) => setNewTier(e.target.value as 'public' | 'blind_sealed')}
          >
            <option value="blind_sealed">未公开盲测盒</option>
            <option value="public">公开联调样本</option>
          </select>
          <input
            className="input"
            style={{ flex: 1, minWidth: 220 }}
            value={newShape}
            onChange={(e) => setNewShape(e.target.value)}
            placeholder="尺寸/材质备注（勿写具体保密品牌名）"
          />
          <button type="button" className="btn btn--primary" onClick={addBox}>
            <Plus size={15} /> 登记样本
          </button>
        </div>
      </div>
    </div>
  );
}
