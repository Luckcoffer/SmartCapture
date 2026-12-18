import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ClipboardCheck,
  Database,
  FileCode2,
  GitCompare,
  GitFork,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react';
import { FOUR_WEEK_MILESTONES } from '../data/studioData';
import type { StudioDataset, WorkspaceView } from '../types';

interface Props {
  dataset: StudioDataset | null;
  backendLive: boolean;
  dataSource: 'live-api' | 'static-demo';
  backendUrl: string;
  onChangeBackendUrl: (url: string) => void;
  onRefresh: () => void;
  onNavigate: (view: WorkspaceView) => void;
}

export function OverviewView({
  dataset,
  backendLive,
  dataSource,
  backendUrl,
  onChangeBackendUrl,
  onRefresh,
  onNavigate,
}: Props) {
  const blind = dataset?.blind_suite;
  const comp = dataset?.comparison;

  return (
    <div className="stack">
      <div className="page-header">
        <div className="page-header__main">
          <span className="page-header__eyebrow">EMBODIED FILMING ROBOT · INDEPENDENT QA &amp; BENCHMARK STUDIO V1.2</span>
          <h1>具身智能拍片机器人 · 独立验收与对照评测工作台</h1>
          <p className="page-header__sub">
            面向「正侧机位定义 → 自动化视频/构图/状态机评测 → 10 类故障注入审计 → 策略/传感器/实机仿真多维对照 → 5 轮换盒盲测与反重放审计」的一体化前后端工作台（已同步真机 1280×720 VitTrack 698KB 选型实测证据、One-by-One Step vs RLDS 协议边界与双向 HTTP/UDP 外部 API）。
          </p>
        </div>
        <div className="page-header__meta">
          <span className={`badge ${backendLive ? 'badge--ok' : 'badge--gold'}`}>
            {backendLive ? '本地 Python 后端已连接' : '纯静态交互模式 (GitHub Pages 就绪)'}
          </span>
          <span className="badge">数据源：{dataSource === 'live-api' ? 'Live REST API' : '实测编译快照'}</span>
        </div>
      </div>

      {/* Top KPI Row */}
      <div className="grid grid--4">
        <div className="kpi-card">
          <span className="kpi-card__label">单轮构图硬红线</span>
          <span className="kpi-card__value">≥ 80%</span>
          <span className="kpi-card__note">可见帧目标中心落入中央 60% × 60% 区域</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-card__label">正侧连续清晰时长</span>
          <span className="kpi-card__value">≥ 2.0s × 2</span>
          <span className="kpi-card__note">先正面商标、后右侧纹理；成片 10–20s 可解码</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-card__label">当前盲测样例结果</span>
          <span className={`kpi-card__value ${blind?.suite_passed ? 'kpi-card__value--ok' : 'kpi-card__value--err'}`}>
            {blind ? `${blind.pass_count} / ${blind.raw_denominator}` : '—'}
          </span>
          <span className="kpi-card__note">
            {blind
              ? `误报完成率 ${((blind.false_positive_rate ?? 0) * 100).toFixed(0)}% · P95 ${(
                  (blind.latency_ms?.p95 ?? 0) / 1000
                ).toFixed(2)}s · 反重放零冲突`
              : '原始分母不可删减；至少 4/5 独立通过'}
          </span>
        </div>
        <div className="kpi-card">
          <span className="kpi-card__label">W3 多维对照留档</span>
          <span className="kpi-card__value">
            {comp
              ? `${comp.real_runs_count ?? comp.total_runs_audited} 实机${
                  comp.simulation_runs_count ? ` + ${comp.simulation_runs_count} 仿真` : ''
                }`
              : '—'}
          </span>
          <span className="kpi-card__note">策略对照 + 手机 vs 工业摄像头 + 实机/仿真严格分栏</span>
        </div>
      </div>

      {/* Red-Line Banner */}
      <div className="callout callout--err">
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 10 }}>
          <AlertTriangle size={20} style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>独立验收铁律（一票否决项）：</strong>
            隐去失败次数整组成功率作废，按原始分母重算；仿真、电脑端视觉跑分、人工补拍、手剪、手扶相机、旧片补位或同片重复播放 5 遍均不计独立成功。
          </div>
        </div>
      </div>

      {/* Backend I/O Control Card */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">
            <Database size={18} />
            前后端 I/O 连接与本地一键启动
          </span>
          <button type="button" className="btn btn--sm btn--primary" onClick={onRefresh}>
            <Activity size={14} />
            重新探测后端并刷新数据
          </button>
        </div>
        <div className="grid grid--2">
          <div className="stack" style={{ gap: 10 }}>
            <label style={{ fontSize: 13, fontWeight: 600 }}>本地 Python 后端地址（支持真实 MP4 / ffprobe / 磁盘目录评测）</label>
            <div style={{ display: 'flex', gap: 8 }}>
              <input
                className="input mono"
                value={backendUrl}
                onChange={(e) => onChangeBackendUrl(e.target.value)}
                placeholder="http://127.0.0.1:8788"
              />
              <button type="button" className="btn" onClick={onRefresh}>
                连接
              </button>
            </div>
            <p style={{ fontSize: 13, color: 'var(--color-text-2)' }}>
              部署在 GitHub Pages 时无需启动后端即可在线体验所有视图、状态机审计、故障用例演练、三方案对照和 5 轮盲测反重放模拟；本地实机验收时启动 Python 服务即可直接评测磁盘上的真实 MP4 原片与成片目录。
            </p>
          </div>
          <div>
            <pre className="code-block">{`# 1. 运行自动化单元测试（含 VitTrack ONNX 与双向 HTTP/UDP API 联调）
python -m unittest discover -s tests -v

# 2. 启动零积压三线程端侧视觉 + 双向外部命令 API 服务
python phone_edge/realtime_edge_api_pipeline.py --source tcp://127.0.0.1:27183 --http-port 8790 --udp-cmd-port 9876

# 3. 启动本地 QA 评测全栈 REST API 服务（默认 8788 端口，8765 专供拍摄端 MiniCam）
python -m backend.cli serve --port 8788

# 4. 运行 W2 七类故障注入套件（SIM 仿真 / REAL 真机直连 MiniCam :8765 分表落盘）
python w2_fault_harness.py --mode sim`}</pre>
          </div>
        </div>
      </div>

      {/* 4-Week Milestone Grid */}
      <div className="card">
        <div className="card__header">
          <span className="card__title">
            <ClipboardCheck size={18} />
            四周个人责任书执行路线（设计对照 · 独立验收）
          </span>
          <span className="badge badge--gold">W1 → W4 全闭环</span>
        </div>
        <div className="grid grid--4">
          {FOUR_WEEK_MILESTONES.map((m) => (
            <div key={m.week} className="card--subtle" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span className="badge badge--gold mono">{m.week}</span>
                <strong style={{ fontSize: 15 }}>{m.title}</strong>
              </div>
              <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5, color: 'var(--color-text-2)', display: 'flex', flexDirection: 'column', gap: 6 }}>
                {m.deliverables.map((d, i) => (
                  <li key={i}>{d}</li>
                ))}
              </ul>
              <div style={{ marginTop: 'auto', paddingTop: 8, borderTop: '1px solid var(--color-border)', fontSize: 12.5, color: 'var(--color-text)' }}>
                <strong>验收关口：</strong>{m.gate}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Quick Module Launchers */}
      <div className="grid grid--3">
        <button type="button" className="card" style={{ textAlign: 'left', cursor: 'pointer' }} onClick={() => onNavigate('spec')}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span className="card__title"><FileCode2 size={17} /> W1 规范与数据契约</span>
            <ArrowRight size={16} />
          </div>
          <p style={{ fontSize: 13.5, color: 'var(--color-text-2)' }}>
            查看正侧机位几何示意、60%×60% 中心区数学边界、一键复制团队 JSON/CSV 协议，以及本地封存未公开盲测盒台账。
          </p>
        </button>

        <button type="button" className="card" style={{ textAlign: 'left', cursor: 'pointer' }} onClick={() => onNavigate('evaluator')}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span className="card__title"><CheckCircle2 size={17} /> W2 单轮自动评测</span>
            <ArrowRight size={16} />
          </div>
          <p style={{ fontSize: 13.5, color: 'var(--color-text-2)' }}>
            交互查看 16:9 构图轨迹画布、清晰度时间线、FFprobe 解码探针、SHA-256 指纹与剪辑清单原片溯源。
          </p>
        </button>

        <button type="button" className="card" style={{ textAlign: 'left', cursor: 'pointer' }} onClick={() => onNavigate('faults')}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span className="card__title"><ShieldAlert size={17} /> W2 故障注入与状态机审计</span>
            <ArrowRight size={16} />
          </div>
          <p style={{ fontSize: 13.5, color: 'var(--color-text-2)' }}>
            10 类故障用例矩阵（含规划/验证分离误报完成与 ESP32/串口超时）+ 在线交互状态机审计器。
          </p>
        </button>

        <button type="button" className="card" style={{ textAlign: 'left', cursor: 'pointer' }} onClick={() => onNavigate('compare')}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span className="card__title"><GitCompare size={17} /> W3 多维对照实验（策略 / 传感器 / 实机仿真）</span>
            <ArrowRight size={16} />
          </div>
          <p style={{ fontSize: 13.5, color: 'var(--color-text-2)' }}>
            同口径对比策略方案、手机摄影 vs 工业摄像头画质与时延、实机与仿真严格隔离，并量化误报完成率、恢复率与 P50/P95/P99 时延。
          </p>
        </button>

        <button type="button" className="card" style={{ textAlign: 'left', cursor: 'pointer' }} onClick={() => onNavigate('planner')}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span className="card__title"><GitFork size={17} /> REDMI EXP 多模型实测 &amp; 微软 Fork 同步</span>
            <ArrowRight size={16} />
          </div>
          <p style={{ fontSize: 13.5, color: 'var(--color-text-2)' }}>
            在线阅读推送至 ws643/demo1_using_redmi_k40_pro 的 REDMI EXP 实验报告（陈汉理真机 8 方案对比 + 126s 防卡死证据 + 双向 API）及微软双 Fork 最新提交。
          </p>
        </button>

        <button type="button" className="card" style={{ textAlign: 'left', cursor: 'pointer' }} onClick={() => onNavigate('blindtest')}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span className="card__title"><ShieldCheck size={17} /> W4 换盒盲测控制台 &amp; 5x 防重放演练</span>
            <ArrowRight size={16} />
          </div>
          <p style={{ fontSize: 13.5, color: 'var(--color-text-2)' }}>
            内置 5 轮独立新目录台账、现场追问「同片播 5 遍能否算 5 次成功」一键反作弊演练、新增实测轮次登记与一键导出 Markdown 验收报告 / 补交核查单。
          </p>
        </button>
      </div>
    </div>
  );
}
