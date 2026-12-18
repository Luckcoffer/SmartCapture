import { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  BarChart3,
  CheckCircle2,
  ClipboardCheck,
  FileCode2,
  GitFork,
  Moon,
  Presentation,
  ShieldAlert,
  ShieldCheck,
  Sun,
} from 'lucide-react';
import { checkBackendHealth, DEFAULT_BACKEND_URL, loadStudioDataset } from './api/client';
import { BlindTestView } from './components/BlindTestView';
import { ComparisonView } from './components/ComparisonView';
import { EvaluatorView } from './components/EvaluatorView';
import { FaultSuiteView } from './components/FaultSuiteView';
import { OverviewView } from './components/OverviewView';
import { PlannerForksView } from './components/PlannerForksView';
import { ReportSlidesGuideView } from './components/ReportSlidesGuideView';
import { SpecContractView } from './components/SpecContractView';
import type { StudioDataset, ThemeMode, WorkspaceView } from './types';

const THEME_KEY = 'filming-qa-studio-theme-v1';

const NAV_ITEMS: Array<{
  id: WorkspaceView;
  label: string;
  shortLabel: string;
  icon: typeof ClipboardCheck;
}> = [
  { id: 'overview', label: '总览与底线', shortLabel: '总览', icon: ClipboardCheck },
  { id: 'slides', label: '汇报PPT精讲', shortLabel: 'PPT', icon: Presentation },
  { id: 'spec', label: 'W1 规范契约', shortLabel: '规范', icon: FileCode2 },
  { id: 'evaluator', label: 'W2 自动评测', shortLabel: '评测', icon: CheckCircle2 },
  { id: 'faults', label: 'W2 故障审计', shortLabel: '故障', icon: ShieldAlert },
  { id: 'compare', label: 'W3 多维对照', shortLabel: '对照', icon: BarChart3 },
  { id: 'planner', label: 'W3 规划改造', shortLabel: '规划', icon: GitFork },
  { id: 'blindtest', label: 'W4 换盒盲测', shortLabel: '盲测', icon: ShieldCheck },
];

function readInitialView(): WorkspaceView {
  const raw = new URLSearchParams(window.location.search).get('view');
  if (
    raw === 'overview' ||
    raw === 'slides' ||
    raw === 'spec' ||
    raw === 'evaluator' ||
    raw === 'faults' ||
    raw === 'compare' ||
    raw === 'planner' ||
    raw === 'blindtest'
  ) {
    return raw;
  }
  return 'overview';
}

function readInitialTheme(): ThemeMode {
  try {
    const s = localStorage.getItem(THEME_KEY);
    if (s === 'light' || s === 'dark') return s;
  } catch {
    // ignore
  }
  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

export default function App() {
  const [activeView, setActiveView] = useState<WorkspaceView>(() => readInitialView());
  const [theme, setTheme] = useState<ThemeMode>(() => readInitialTheme());
  const [backendUrl, setBackendUrl] = useState<string>(DEFAULT_BACKEND_URL);
  const [backendLive, setBackendLive] = useState<boolean>(false);
  const [dataSource, setDataSource] = useState<'live-api' | 'static-demo'>('static-demo');
  const [dataset, setDataset] = useState<StudioDataset | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const flashToast = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast(null), 2800);
  }, []);

  const navigate = useCallback((view: WorkspaceView) => {
    setActiveView(view);
    const url = new URL(window.location.href);
    url.searchParams.set('view', view);
    window.history.replaceState({}, '', url.toString());
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, []);

  const refreshAll = useCallback(async () => {
    const alive = await checkBackendHealth(backendUrl);
    setBackendLive(alive);
    try {
      const res = await loadStudioDataset(backendUrl, alive);
      setDataset(res.dataset);
      setDataSource(res.source);
    } catch (e) {
      flashToast(`加载评测数据失败：${e instanceof Error ? e.message : String(e)}`);
    }
  }, [backendUrl, flashToast]);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch {
      // ignore
    }
  }, [theme]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar__inner">
          <a
            href="?view=overview"
            className="brand"
            onClick={(e) => {
              e.preventDefault();
              navigate('overview');
            }}
          >
            <span className="brand__mark" aria-hidden="true">
              <Activity size={18} />
            </span>
            <span className="brand__name">Filming Robot QA Studio</span>
            <span className="brand__tag">V1.1</span>
          </a>

          <nav className="primary-tabs" aria-label="主工作台视图">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.id}
                  type="button"
                  className="primary-tab"
                  aria-selected={activeView === item.id}
                  onClick={() => navigate(item.id)}
                >
                  <Icon size={15} />
                  <span>{item.label}</span>
                </button>
              );
            })}
          </nav>

          <div className="topbar__actions">
            <button
              type="button"
              className={`status-pill ${backendLive ? 'status-pill--live' : 'status-pill--standalone'}`}
              onClick={() => {
                void refreshAll();
                flashToast(backendLive ? '已重新校验本地后端连接' : '当前为纯浏览器静态模式（启动本地 Python 服务可自动升级为 Live API）');
              }}
              title="点击重新探测本地 Python 评测后端"
            >
              <span className="status-dot" />
              <span>{backendLive ? 'Live API' : 'Static IO'}</span>
            </button>

            <button
              type="button"
              className="icon-btn"
              onClick={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
              title={theme === 'light' ? '切换深色档案模式' : '切换暖纸浅色模式'}
              aria-label="切换主题"
            >
              {theme === 'light' ? <Moon size={16} /> : <Sun size={16} />}
            </button>
          </div>
        </div>
      </header>

      <main className="workspace">
        {activeView === 'overview' && (
          <OverviewView
            dataset={dataset}
            backendLive={backendLive}
            dataSource={dataSource}
            backendUrl={backendUrl}
            onChangeBackendUrl={setBackendUrl}
            onRefresh={() => {
              void refreshAll();
              flashToast('已刷新前后端状态与评测数据');
            }}
            onNavigate={navigate}
          />
        )}
        {activeView === 'slides' && <ReportSlidesGuideView onToast={flashToast} />}
        {activeView === 'spec' && <SpecContractView onToast={flashToast} />}
        {activeView === 'evaluator' && (
          <EvaluatorView
            dataset={dataset}
            backendLive={backendLive}
            backendUrl={backendUrl}
            onToast={flashToast}
          />
        )}
        {activeView === 'faults' && (
          <FaultSuiteView
            backendLive={backendLive}
            backendUrl={backendUrl}
            onToast={flashToast}
          />
        )}
        {activeView === 'compare' && <ComparisonView dataset={dataset} />}
        {activeView === 'planner' && <PlannerForksView onToast={flashToast} />}
        {activeView === 'blindtest' && (
          <BlindTestView dataset={dataset} onToast={flashToast} />
        )}
      </main>

      <footer className="footer">
        <div className="footer__inner">
          <span>Filming Robot QA Studio · Embodied Filming Robot Independent Acceptance &amp; Benchmark Suite</span>
          <span className="mono">Specimen Warm-Paper Edition · Python Backend + React/TS Frontend</span>
        </div>
      </footer>

      <nav className="mobile-bottom-nav" aria-label="移动端视图切换">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          return (
            <button
              key={item.id}
              type="button"
              aria-selected={activeView === item.id}
              onClick={() => navigate(item.id)}
            >
              <Icon size={16} />
              <span>{item.shortLabel}</span>
            </button>
          );
        })}
      </nav>

      {toast && (
        <div className="toast" role="status" aria-live="polite">
          {toast}
        </div>
      )}
    </div>
  );
}
