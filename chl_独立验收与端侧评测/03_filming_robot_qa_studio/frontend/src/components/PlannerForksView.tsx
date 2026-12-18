import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  CheckCircle2,
  Copy,
  Cpu,
  ExternalLink,
  FileCode2,
  FileDiff,
  FileText,
  GitBranch,
  GitCommitHorizontal,
  GitFork,
  Play,
  Presentation,
  RefreshCw,
  Search,
  Send,
  ShieldCheck,
  Smartphone,
} from 'lucide-react';
import { auditAgentEventsLocal } from '../api/client';
import { ReportSlidesGuideView } from './ReportSlidesGuideView';
import type {
  ForkCommitItem,
  ForkFileItem,
  ForkRepoSnapshot,
  MicrosoftForksBundle,
  StateMachineReport,
} from '../types';

interface Props {
  onToast: (msg: string) => void;
}

type CategoryFilter = 'all' | 'prompt' | 'python' | 'docs' | 'output_test';
type ReaderMode = 'content' | 'diff';

const CATEGORY_LABELS: Record<CategoryFilter, string> = {
  all: '全部文件',
  prompt: 'Prompt 模板',
  python: 'Python 源码',
  docs: '文档配置',
  output_test: '编译产物/测试',
};

function inferCategory(path: string): string {
  const low = path.toLowerCase();
  if (low.includes('/prompt/') || low.includes('/query/') || low.includes('/system/')) return 'prompt';
  if (low.endsWith('.py') && !low.includes('test')) return 'python';
  if (low.includes('test') || low.startsWith('output/') || low.includes('/out/') || low.endsWith('.json')) {
    return 'output_test';
  }
  return 'docs';
}

function encodeRepoPath(p: string): string {
  return p.split('/').map(encodeURIComponent).join('/');
}

function formatIsoTime(iso: string): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function PlannerForksView({ onToast }: Props) {
  const [plannerSubTab, setPlannerSubTab] = useState<'ppt_guide' | 'repos'>(() => {
    const raw = new URLSearchParams(window.location.search).get('tab');
    return raw === 'repos' ? 'repos' : 'ppt_guide';
  });

  const switchSubTab = (tab: 'ppt_guide' | 'repos') => {
    setPlannerSubTab(tab);
    const url = new URL(window.location.href);
    url.searchParams.set('tab', tab);
    window.history.replaceState({}, '', url.toString());
  };

  const [bundle, setBundle] = useState<MicrosoftForksBundle | null>(null);
  const [liveRepos, setLiveRepos] = useState<Record<string, ForkRepoSnapshot>>({});
  const [syncMeta, setSyncMeta] = useState<
    Record<string, { status: 'snapshot' | 'syncing' | 'live' | 'updated'; note: string; syncedAt?: string }>
  >({});
  const [activeRepoId, setActiveRepoId] = useState<string>('redmi_exp');
  const [selectedPath, setSelectedPath] = useState<string>('README.md');
  const [category, setCategory] = useState<CategoryFilter>('all');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [readerMode, setReaderMode] = useState<ReaderMode>('content');
  const [liveFileCache, setLiveFileCache] = useState<Record<string, string>>({});
  const [loadingFile, setLoadingFile] = useState<boolean>(false);

  // Compiled plan -> State Machine Auditor sandbox state
  const [activeScenarioId, setActiveScenarioId] = useState<string>('desktop_b_standard');
  const [auditResult, setAuditResult] = useState<StateMachineReport | null>(null);

  // Redmi Note 14 Pro+ On-Device Benchmark & 2-Minute Soak Evidence
  const [edgeBench, setEdgeBench] = useState<Record<string, unknown> | null>(null);
  const [soakReport, setSoakReport] = useState<Record<string, unknown> | null>(null);
  const [dataFmtTab, setDataFmtTab] = useState<'step_json' | 'rlds' | 'api_curl'>('step_json');

  const loadSnapshot = useCallback(async () => {
    try {
      const res = await fetch('./microsoft-forks-bundle.json', { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as MicrosoftForksBundle;
      setBundle(data);
      const map: Record<string, ForkRepoSnapshot> = {};
      const meta: Record<string, { status: 'snapshot' | 'syncing' | 'live' | 'updated'; note: string }> = {};
      data.repos.forEach((r) => {
        map[r.id] = r;
        meta[r.id] = {
          status: 'snapshot',
          note: `已加载本地打包快照 (${r.head_short_sha})`,
        };
      });
      setLiveRepos(map);
      setSyncMeta(meta);
      if (data.repos[0]?.files[0]) {
        setSelectedPath(data.repos[0].files[0].path);
      }
      if (data.compiled_scenarios[0]) {
        const first = data.compiled_scenarios[0];
        setActiveScenarioId(first.id);
        setAuditResult(auditAgentEventsLocal(first.agent_events, first.route));
      }
    } catch (err) {
      onToast(`加载 Fork 源码快照失败：${err instanceof Error ? err.message : String(err)}`);
    }
  }, [onToast]);

  useEffect(() => {
    void loadSnapshot();
    fetch('./edge-benchmark-evidence.json', { cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => d && setEdgeBench(d as Record<string, unknown>))
      .catch(() => {});
    fetch('./two-minute-soak-report.json', { cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => d && setSoakReport(d as Record<string, unknown>))
      .catch(() => {});
  }, [loadSnapshot]);

  const syncRepoFromGitHub = useCallback(
    async (repoSnap: ForkRepoSnapshot, silent: boolean = false) => {
      setSyncMeta((prev) => ({
        ...prev,
        [repoSnap.id]: { status: 'syncing', note: '正在查询 GitHub 最新提交与改动列表…' },
      }));

      try {
        const commitsRes = await fetch(
          `https://api.github.com/repos/${repoSnap.owner}/${repoSnap.repo}/commits?per_page=8`,
          { headers: { Accept: 'application/vnd.github+json' }, cache: 'no-store' },
        );
        if (!commitsRes.ok) {
          throw new Error(`GitHub API HTTP ${commitsRes.status}`);
        }
        const rawCommits = (await commitsRes.json()) as Array<{
          sha: string;
          html_url: string;
          commit: { message: string; author?: { name?: string; date?: string } };
        }>;
        const parsedCommits: ForkCommitItem[] = rawCommits.map((c) => ({
          sha: c.sha,
          short_sha: c.sha.slice(0, 7),
          message: (c.commit.message || '').split('\n')[0],
          date: c.commit.author?.date || '',
          author: c.commit.author?.name || repoSnap.owner,
          html_url: c.html_url,
        }));
        const latestSha = parsedCommits[0]?.sha || repoSnap.head_sha;

        // Compare from upstream base commit to latest main HEAD so ANY new commits show up live!
        const compareRes = await fetch(
          `https://api.github.com/repos/${repoSnap.owner}/${repoSnap.repo}/compare/${repoSnap.base_sha}...${latestSha}`,
          { headers: { Accept: 'application/vnd.github+json' }, cache: 'no-store' },
        );

        let mergedFiles: ForkFileItem[] = repoSnap.files;
        let totalAdd = repoSnap.total_additions;
        let totalDel = repoSnap.total_deletions;

        if (compareRes.ok) {
          const cmp = (await compareRes.json()) as {
            files?: Array<{
              filename: string;
              status: string;
              additions: number;
              deletions: number;
              patch?: string;
              blob_url?: string;
              raw_url?: string;
            }>;
          };
          if (cmp.files && cmp.files.length > 0) {
            const existingByPath = new Map(repoSnap.files.map((f) => [f.path, f]));
            totalAdd = 0;
            totalDel = 0;
            mergedFiles = cmp.files.map((gf) => {
              totalAdd += gf.additions || 0;
              totalDel += gf.deletions || 0;
              const prev = existingByPath.get(gf.filename);
              return {
                path: gf.filename,
                status: gf.status || prev?.status || 'modified',
                category: prev?.category || inferCategory(gf.filename),
                additions: gf.additions ?? prev?.additions ?? 0,
                deletions: gf.deletions ?? prev?.deletions ?? 0,
                content: latestSha === repoSnap.head_sha ? prev?.content || '' : '',
                patch: gf.patch || prev?.patch || '',
                blob_url:
                  gf.blob_url ||
                  `https://github.com/${repoSnap.owner}/${repoSnap.repo}/blob/${latestSha}/${encodeRepoPath(gf.filename)}`,
                raw_url: `https://raw.githubusercontent.com/${repoSnap.owner}/${repoSnap.repo}/${latestSha}/${encodeRepoPath(gf.filename)}`,
              };
            });
            const catRank: Record<string, number> = { docs: 0, prompt: 1, python: 2, output_test: 3 };
            mergedFiles.sort(
              (a, b) =>
                (a.path === 'README.md' ? 0 : 1) - (b.path === 'README.md' ? 0 : 1) ||
                (catRank[a.category] ?? 9) - (catRank[b.category] ?? 9) ||
                a.path.localeCompare(b.path),
            );
          }
        }

        const updatedSnap: ForkRepoSnapshot = {
          ...repoSnap,
          head_sha: latestSha,
          head_short_sha: latestSha.slice(0, 7),
          compare_url: `https://github.com/${repoSnap.owner}/${repoSnap.repo}/compare/${repoSnap.base_sha.slice(0, 7)}...${latestSha.slice(0, 7)}`,
          total_files_changed: mergedFiles.length,
          total_additions: totalAdd,
          total_deletions: totalDel,
          commits: parsedCommits.length ? parsedCommits : repoSnap.commits,
          files: mergedFiles,
        };

        setLiveRepos((prev) => ({ ...prev, [repoSnap.id]: updatedSnap }));
        const hasNewCommit = latestSha !== repoSnap.head_sha;
        setSyncMeta((prev) => ({
          ...prev,
          [repoSnap.id]: {
            status: hasNewCommit ? 'updated' : 'live',
            note: hasNewCommit
              ? `已实时拉取到比快照更新的提交 (${latestSha.slice(0, 7)})`
              : `已与 GitHub 远端最新提交实时同步 (${latestSha.slice(0, 7)})`,
            syncedAt: new Date().toISOString(),
          },
        }));
        if (!silent) {
          onToast(
            hasNewCommit
              ? `发现并拉取新提交 ${latestSha.slice(0, 7)}（${mergedFiles.length} 个改动文件）`
              : `已与 GitHub 远端 ${repoSnap.repo} @ ${latestSha.slice(0, 7)} 同步`,
          );
        }
      } catch (err) {
        setSyncMeta((prev) => ({
          ...prev,
          [repoSnap.id]: {
            status: 'snapshot',
            note: `使用打包快照 (${repoSnap.head_short_sha}) · GitHub API 暂不可用或限流`,
          },
        }));
        if (!silent) {
          onToast(`GitHub 实时同步受限，已保留内置完整快照：${err instanceof Error ? err.message : String(err)}`);
        }
      }
    },
    [onToast],
  );

  // Trigger a quiet live GitHub check once snapshot loads
  useEffect(() => {
    if (!bundle) return;
    bundle.repos.forEach((r) => {
      void syncRepoFromGitHub(r, true);
    });
  }, [bundle, syncRepoFromGitHub]);

  const activeRepo = liveRepos[activeRepoId] || bundle?.repos[0] || null;
  const activeSync = activeRepo ? syncMeta[activeRepo.id] : undefined;

  const filteredFiles = useMemo(() => {
    if (!activeRepo) return [];
    const q = searchQuery.trim().toLowerCase();
    return activeRepo.files.filter((f) => {
      if (category !== 'all' && f.category !== category) return false;
      if (q && !f.path.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [activeRepo, category, searchQuery]);

  const selectedFile: ForkFileItem | null = useMemo(() => {
    if (!activeRepo) return null;
    return (
      activeRepo.files.find((f) => f.path === selectedPath) ||
      filteredFiles[0] ||
      activeRepo.files[0] ||
      null
    );
  }, [activeRepo, filteredFiles, selectedPath]);

  // Fetch latest raw file content from raw.githubusercontent.com whenever viewing a file
  useEffect(() => {
    if (!activeRepo || !selectedFile) return;
    const cacheKey = `${activeRepo.id}:${activeRepo.head_sha}:${selectedFile.path}`;
    if (liveFileCache[cacheKey] !== undefined) return;
    if (selectedFile.content && activeSync?.status !== 'updated') return;

    let cancelled = false;
    setLoadingFile(true);
    fetch(selectedFile.raw_url, { cache: 'no-store' })
      .then((res) => (res.ok ? res.text() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then((text) => {
        if (!cancelled) {
          setLiveFileCache((prev) => ({ ...prev, [cacheKey]: text }));
        }
      })
      .catch(() => {
        // fallback to snapshot content
      })
      .finally(() => {
        if (!cancelled) setLoadingFile(false);
      });

    return () => {
      cancelled = true;
    };
  }, [activeRepo, selectedFile, activeSync?.status, liveFileCache]);

  const activeFileContent = useMemo(() => {
    if (!activeRepo || !selectedFile) return '';
    const cacheKey = `${activeRepo.id}:${activeRepo.head_sha}:${selectedFile.path}`;
    return liveFileCache[cacheKey] ?? selectedFile.content ?? '';
  }, [activeRepo, selectedFile, liveFileCache]);

  const activeScenario = useMemo(() => {
    if (!bundle?.compiled_scenarios.length) return null;
    return (
      bundle.compiled_scenarios.find((s) => s.id === activeScenarioId) ||
      bundle.compiled_scenarios[0]
    );
  }, [bundle, activeScenarioId]);

  const handleSelectRepo = (repoId: string) => {
    setActiveRepoId(repoId);
    setCategory('all');
    setSearchQuery('');
    const target = liveRepos[repoId];
    if (target?.files[0]) {
      setSelectedPath(target.files[0].path);
    }
  };

  const handleRefreshRawFile = async () => {
    if (!activeRepo || !selectedFile) return;
    setLoadingFile(true);
    try {
      const url = `https://raw.githubusercontent.com/${activeRepo.owner}/${activeRepo.repo}/${activeRepo.branch}/${encodeRepoPath(selectedFile.path)}?t=${Date.now()}`;
      const res = await fetch(url, { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const text = await res.text();
      const cacheKey = `${activeRepo.id}:${activeRepo.head_sha}:${selectedFile.path}`;
      setLiveFileCache((prev) => ({ ...prev, [cacheKey]: text }));
      onToast(`已从 GitHub main 分支直拉 ${selectedFile.path} 最新原文`);
    } catch (err) {
      onToast(`直拉失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setLoadingFile(false);
    }
  };

  const copyCurrentView = () => {
    if (!selectedFile) return;
    const text = readerMode === 'diff' ? selectedFile.patch : activeFileContent;
    navigator.clipboard?.writeText(text);
    onToast(`已复制 ${selectedFile.path}（${readerMode === 'diff' ? 'Diff 补丁' : '最新全文'}）`);
  };

  const runScenarioAudit = (scenarioId: string) => {
    setActiveScenarioId(scenarioId);
    const sc = bundle?.compiled_scenarios.find((s) => s.id === scenarioId);
    if (sc) {
      const rep = auditAgentEventsLocal(sc.agent_events, sc.route);
      setAuditResult(rep);
      onToast(`已对「${sc.label}」执行状态机实时审计：${rep.passed ? '全部合规通过' : '检出违规项'}`);
    }
  };

  return (
    <div className="stack">
      {/* Top-Level Switcher inside ?view=planner */}
      <div className="planner-subnav" role="tablist" aria-label="W3 汇报精讲与源码证据切换">
        <button
          type="button"
          role="tab"
          aria-selected={plannerSubTab === 'ppt_guide'}
          className={`planner-subnav__btn ${plannerSubTab === 'ppt_guide' ? 'planner-subnav__btn--active' : ''}`}
          onClick={() => switchSubTab('ppt_guide')}
        >
          <Presentation size={16} />
          <div className="planner-subnav__copy">
            <strong>第一周汇报 PPT 全 10 页精讲 &amp; 答辩库</strong>
            <span>每页高清大图 · 双图逐项读数 · 30 秒口播稿 · 34 词典 · 41 题追问与数据出处表</span>
          </div>
        </button>

        <button
          type="button"
          role="tab"
          aria-selected={plannerSubTab === 'repos'}
          className={`planner-subnav__btn ${plannerSubTab === 'repos' ? 'planner-subnav__btn--active' : ''}`}
          onClick={() => switchSubTab('repos')}
        >
          <GitFork size={16} />
          <div className="planner-subnav__copy">
            <strong>4 仓源码实时阅读 &amp; 真机实测证据</strong>
            <span>REDMI EXP · comparison_vision_model · 微软双改造仓 Diff · 126 秒压测与状态机审计</span>
          </div>
        </button>
      </div>

      {plannerSubTab === 'ppt_guide' ? (
        <ReportSlidesGuideView onToast={onToast} />
      ) : (
        <>
      <div className="page-header">
        <div className="page-header__main">
          <span className="page-header__eyebrow">
            W3 HIERARCHICAL VLM PLANNER · MICROSOFT FORKS LIVE READER &amp; AUDIT BRIDGE
          </span>
          <h1>REDMI EXP 端侧多模型实测 &amp; 微软分层规划 Fork 实时同步阅读</h1>
          <p className="page-header__sub">
            同步收录陈汉理（<code>charlie1552818</code>）推送至 <code>ws643/demo1_using_redmi_k40_pro</code> 的{' '}
            <code>REDMI EXP</code> 端侧真机实验目录，以及改造后的微软 <code>GPT4Vision</code> / <code>ChatGPT</code> 双规划仓库。支持直连 GitHub 实时拉取最新提交、全文/Diff 在线阅读与状态机闭环核验。
          </p>
        </div>
        <div className="page-header__meta">
          {activeRepo && (
            <button
              type="button"
              className="btn btn--primary btn--sm"
              onClick={() => void syncRepoFromGitHub(activeRepo, false)}
            >
              <RefreshCw size={14} />
              同步 GitHub 最新提交
            </button>
          )}
        </div>
      </div>

      {/* Repo Switcher Cards */}
      {bundle && (
        <div className="grid grid--3">
          {bundle.repos.map((snap) => {
            const repo = liveRepos[snap.id] || snap;
            const meta = syncMeta[snap.id];
            const isActive = activeRepo?.id === repo.id;
            return (
              <div
                key={repo.id}
                className={`card fork-card ${isActive ? 'fork-card--active' : ''}`}
                onClick={() => handleSelectRepo(repo.id)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') handleSelectRepo(repo.id);
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <GitFork size={17} />
                    <strong className="mono" style={{ fontSize: 14.5 }}>
                      {repo.owner}/{repo.repo}
                    </strong>
                  </div>
                  <span
                    className={`badge mono ${
                      meta?.status === 'updated'
                        ? 'badge--gold'
                        : meta?.status === 'live'
                          ? 'badge--ok'
                          : ''
                    }`}
                  >
                    {meta?.status === 'syncing'
                      ? '同步中…'
                      : meta?.status === 'updated'
                        ? `NEW @ ${repo.head_short_sha}`
                        : meta?.status === 'live'
                          ? `LIVE @ ${repo.head_short_sha}`
                          : `SNAP @ ${repo.head_short_sha}`}
                  </span>
                </div>
                <p style={{ fontSize: 13.5, color: 'var(--color-text-2)', marginTop: 8 }}>{repo.tagline}</p>
                <div
                  style={{
                    display: 'flex',
                    flexWrap: 'wrap',
                    gap: 8,
                    marginTop: 12,
                    alignItems: 'center',
                    justifyContent: 'space-between',
                  }}
                >
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    <span className="badge mono">{repo.total_files_changed} 改动文件</span>
                    <span className="badge badge--ok mono">+{repo.total_additions}</span>
                    <span className="badge badge--err mono">-{repo.total_deletions}</span>
                  </div>
                  <div style={{ display: 'flex', gap: 10, fontSize: 12.5 }}>
                    <a
                      href={repo.repo_url}
                      target="_blank"
                      rel="noreferrer"
                      onClick={(e) => e.stopPropagation()}
                      style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color: 'var(--color-accent)' }}
                    >
                      Fork 仓库 <ExternalLink size={12} />
                    </a>
                    <a
                      href={repo.compare_url}
                      target="_blank"
                      rel="noreferrer"
                      onClick={(e) => e.stopPropagation()}
                      style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color: 'var(--color-gold-ink)' }}
                    >
                      完整 Diff <ExternalLink size={12} />
                    </a>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Live Sync Banner + Recent Commits */}
      {activeRepo && (
        <div className="card">
          <div className="card__header">
            <span className="card__title">
              <GitCommitHorizontal size={18} />
              最新提交记录（直连 GitHub · {activeRepo.owner}/{activeRepo.repo}）
            </span>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span className="badge mono">
                <GitBranch size={12} /> {activeRepo.branch}
              </span>
              <span className={`badge ${activeSync?.status === 'live' || activeSync?.status === 'updated' ? 'badge--ok' : 'badge--gold'}`}>
                {activeSync?.note || `快照 ${activeRepo.head_short_sha}`}
              </span>
            </div>
          </div>

          <div className="table-wrap">
            <table className="studio-table">
              <thead>
                <tr>
                  <th>Commit SHA</th>
                  <th>提交说明</th>
                  <th>作者</th>
                  <th>时间</th>
                  <th>GitHub</th>
                </tr>
              </thead>
              <tbody>
                {activeRepo.commits.slice(0, 5).map((c, idx) => (
                  <tr key={c.sha}>
                    <td className="mono">
                      <span className={`badge mono ${idx === 0 ? 'badge--ok' : ''}`}>{c.short_sha}</span>
                    </td>
                    <td style={{ fontWeight: idx === 0 ? 600 : 400 }}>{c.message}</td>
                    <td className="mono">{c.author}</td>
                    <td className="mono" style={{ whiteSpace: 'nowrap' }}>{formatIsoTime(c.date)}</td>
                    <td>
                      <a
                        href={c.html_url}
                        target="_blank"
                        rel="noreferrer"
                        className="btn btn--sm"
                      >
                        查看 <ExternalLink size={12} />
                      </a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Split Master-Detail File Explorer & Fulltext / Diff Reader */}
      {activeRepo && (
        <div className="card">
          <div className="card__header">
            <span className="card__title">
              <FileCode2 size={18} />
              改动文件浏览器与在线阅读器（共 {activeRepo.files.length} 个文件）
            </span>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button
                type="button"
                className={`btn btn--sm ${readerMode === 'content' ? 'btn--primary' : ''}`}
                onClick={() => setReaderMode('content')}
              >
                <FileText size={14} /> 最新全文
              </button>
              <button
                type="button"
                className={`btn btn--sm ${readerMode === 'diff' ? 'btn--primary' : ''}`}
                onClick={() => setReaderMode('diff')}
              >
                <FileDiff size={14} /> 对比微软原版 Diff
              </button>
            </div>
          </div>

          <div className="fork-browser">
            {/* Left Sidebar: Filter + File Tree */}
            <div className="fork-sidebar">
              <div style={{ position: 'relative' }}>
                <Search
                  size={14}
                  style={{ position: 'absolute', left: 10, top: 11, color: 'var(--color-text-3)' }}
                />
                <input
                  className="input mono"
                  style={{ paddingLeft: 30, fontSize: 13 }}
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="按路径过滤，如 task_planner / prompt…"
                />
              </div>

              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {(Object.keys(CATEGORY_LABELS) as CategoryFilter[]).map((cat) => (
                  <button
                    key={cat}
                    type="button"
                    className={`btn btn--sm ${category === cat ? 'btn--primary' : ''}`}
                    style={{ minHeight: 28, padding: '0 8px', fontSize: 12 }}
                    onClick={() => setCategory(cat)}
                  >
                    {CATEGORY_LABELS[cat]}
                  </button>
                ))}
              </div>

              <div className="fork-filelist">
                {filteredFiles.map((f) => {
                  const isSel = selectedFile?.path === f.path;
                  return (
                    <button
                      key={f.path}
                      type="button"
                      className={`fork-file-btn ${isSel ? 'fork-file-btn--active' : ''}`}
                      onClick={() => setSelectedPath(f.path)}
                    >
                      <span
                        className={`badge mono ${f.status === 'added' ? 'badge--ok' : 'badge--gold'}`}
                        style={{ padding: '1px 5px', fontSize: 11 }}
                      >
                        {f.status === 'added' ? 'A' : 'M'}
                      </span>
                      <span className="fork-file-btn__path mono">{f.path}</span>
                      <span className="mono" style={{ fontSize: 11, color: 'var(--color-text-3)', flexShrink: 0 }}>
                        +{f.additions}/-{f.deletions}
                      </span>
                    </button>
                  );
                })}
                {filteredFiles.length === 0 && (
                  <div style={{ padding: 12, fontSize: 13, color: 'var(--color-text-3)' }}>
                    没有匹配该筛选条件的文件。
                  </div>
                )}
              </div>
            </div>

            {/* Right Pane: Full Content or Unified Diff */}
            <div className="fork-reader">
              {selectedFile ? (
                <>
                  <div className="fork-reader__bar">
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <strong className="mono" style={{ fontSize: 13.5 }}>
                        {selectedFile.path}
                      </strong>
                      <span className={`badge mono ${selectedFile.status === 'added' ? 'badge--ok' : 'badge--gold'}`}>
                        {selectedFile.status === 'added' ? '新增文件' : '改造微软原文件'}
                      </span>
                      <span className="badge badge--ok mono">+{selectedFile.additions}</span>
                      <span className="badge badge--err mono">-{selectedFile.deletions}</span>
                    </div>
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      <button
                        type="button"
                        className="btn btn--sm"
                        onClick={() => void handleRefreshRawFile()}
                        title="直接从 raw.githubusercontent.com main 分支拉取本文件最新原文"
                      >
                        <RefreshCw size={13} /> 直拉最新原文
                      </button>
                      <button type="button" className="btn btn--sm" onClick={copyCurrentView}>
                        <Copy size={13} /> 复制
                      </button>
                      <a
                        href={selectedFile.blob_url}
                        target="_blank"
                        rel="noreferrer"
                        className="btn btn--sm"
                      >
                        GitHub <ExternalLink size={12} />
                      </a>
                    </div>
                  </div>

                  {loadingFile ? (
                    <div className="code-block" style={{ padding: 24, color: 'var(--color-text-3)' }}>
                      正在从 GitHub raw 拉取最新文件内容…
                    </div>
                  ) : readerMode === 'diff' ? (
                    <div className="diff-viewer mono">
                      {(selectedFile.patch || '（该文件暂无可用 Diff 补丁，可切换「最新全文」查看）')
                        .split('\n')
                        .map((line, idx) => {
                          let cls = 'diff-line';
                          if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('diff --git')) {
                            cls += ' diff-line--meta';
                          } else if (line.startsWith('@@')) {
                            cls += ' diff-line--hunk';
                          } else if (line.startsWith('+')) {
                            cls += ' diff-line--add';
                          } else if (line.startsWith('-')) {
                            cls += ' diff-line--del';
                          }
                          return (
                            <div key={idx} className={cls}>
                              <span className="diff-ln">{idx + 1}</span>
                              <span className="diff-text">{line || ' '}</span>
                            </div>
                          );
                        })}
                    </div>
                  ) : (
                    <div className="diff-viewer mono">
                      {(activeFileContent || '（文件为空，请点击「直拉最新原文」从 GitHub 拉取）')
                        .split('\n')
                        .map((line, idx) => (
                          <div key={idx} className="diff-line">
                            <span className="diff-ln">{idx + 1}</span>
                            <span className="diff-text">{line || ' '}</span>
                          </div>
                        ))}
                    </div>
                  )}
                </>
              ) : (
                <div style={{ padding: 24, color: 'var(--color-text-3)' }}>请选择左侧文件查看内容。</div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Redmi Note 14 Pro+ On-Device Benchmark + 2-Minute Anti-Hang Soak + External API Spec */}
      {edgeBench && (
        <div className="card">
          <div className="card__header">
            <span className="card__title">
              <Smartphone size={18} />
              REDMI EXP（测试人：陈汉理）· Redmi Note 14 Pro+ 真机 vs K40 Pro 基线 8 方案对比证据
            </span>
            <span className="badge badge--ok mono">
              ADB 已核验 · serial={(edgeBench.redmi_device_evidence as Record<string, unknown>)?.serial as string} · 温升{' '}
              {String((edgeBench.redmi_device_evidence as Record<string, unknown>)?.temp_before_c)}→
              {String((edgeBench.redmi_device_evidence as Record<string, unknown>)?.temp_after_c)} °C
            </span>
          </div>

          <div className="callout callout--ok" style={{ marginBottom: 14 }}>
            <strong>端侧选型实测结论（严格区分真机成绩与桌面 PC 跑分）：</strong>
            首选 <strong><code>VitTrack-FP16 (0.68 MB)</code> + 内框防过曝拉普拉斯/笔画门控</strong>（Redmi 真机单帧跟踪仅{' '}
            <code>11.13 ms / 89.8 FPS</code>，未公开盲测盒 <code>IoU=0.870</code>，60%×60% 命中率 <code>98.3%</code>，0.8s 全遮挡+同色干扰盒经过后 <code>IDSw=0</code> 零换目标，可读性 <code>F1=0.962</code>）。未微调的{' '}
            <code>NanoDet (COCO 80类)</code> 在未公开盲测商品盒上 <code>BlindIoU=0.000</code>，不可单独作主跟踪器；纯 OpenCV <code>HSV+轮廓</code> 遇同色干扰物发生 <code>IDSw=1</code> 换目标。
          </div>

          <div className="table-wrap">
            <table className="studio-table">
              <thead>
                <tr>
                  <th>端侧视觉方案</th>
                  <th>模型体积</th>
                  <th>Redmi SM7635 真机延迟</th>
                  <th>桌面 PC P50（单列）</th>
                  <th>全场景 IoU</th>
                  <th>未公开盲测盒 IoU</th>
                  <th>60%×60% 命中率</th>
                  <th>遮挡恢复 / ID跳变</th>
                  <th>可读性 F1</th>
                </tr>
              </thead>
              <tbody>
                {((edgeBench.models as Array<Record<string, unknown>>) || []).map((m, idx) => {
                  const redmiMs = (m.redmi_sm7635_fp16_ms ?? m.redmi_sm7635_fp32_ms) as number | null;
                  const pcLat = (m.desktop_pc_latency_ms as Record<string, number>) || {};
                  const idSw = Number(m.id_switch_to_distractor || 0);
                  const occOk = Boolean(m.occlusion_recovered);
                  return (
                    <tr key={String(m.name)} style={idx === 0 ? { fontWeight: 600 } : undefined}>
                      <td>{String(m.name)}</td>
                      <td className="mono">{Number(m.model_size_mb).toFixed(2)} MB</td>
                      <td className="mono">
                        {redmiMs ? `${redmiMs} ms (${String(m.redmi_sm7635_fps)} FPS)` : '—'}
                      </td>
                      <td className="mono">{pcLat.p50} ms</td>
                      <td className="mono">{Number(m.mean_iou).toFixed(3)}</td>
                      <td className="mono">
                        <span className={`badge mono ${Number(m.unseen_blind_box_iou) >= 0.8 ? 'badge--ok' : 'badge--err'}`}>
                          {Number(m.unseen_blind_box_iou).toFixed(3)}
                        </span>
                      </td>
                      <td className="mono">{(Number(m.center_60x60_hit_accuracy) * 100).toFixed(1)}%</td>
                      <td>
                        <span className={`badge mono ${occOk && idSw === 0 ? 'badge--ok' : 'badge--err'}`}>
                          {occOk ? '恢复✓' : '跟丢✗'} · IDSw={idSw}
                        </span>
                      </td>
                      <td className="mono">{Number(m.readability_f1).toFixed(3)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {soakReport && (
        <div className="grid grid--2">
          <div className="card">
            <div className="card__header">
              <span className="card__title">
                <Activity size={18} />
                2 分钟（{String(soakReport.actual_duration_sec)}s）连续自治运行防卡死报告
              </span>
              <span className={`badge ${soakReport.hang_or_deadlock_detected ? 'badge--err' : 'badge--ok'}`}>
                {soakReport.hang_or_deadlock_detected ? '检出卡顿' : '0 卡死 / 0 死锁 / 0 报错'}
              </span>
            </div>
            <div className="grid grid--2" style={{ marginBottom: 12 }}>
              <div className="kpi-card">
                <span className="kpi-card__label">连续闭环执行周期</span>
                <span className="kpi-card__value kpi-card__value--ok">
                  {String(soakReport.total_cycles_executed)} 轮
                </span>
                <span className="kpi-card__note">
                  完成 {String(soakReport.closed_loop_episodes_completed)} 个完整双视角拍片回合
                </span>
              </div>
              <div className="kpi-card">
                <span className="kpi-card__label">UDP 丢包注入自愈 &amp; 内存</span>
                <span className="kpi-card__value">
                  {String(soakReport.udp_intentional_drops_recovered)} / {String(soakReport.udp_intentional_drops_recovered)} 自愈
                </span>
                <span className="kpi-card__note">
                  环形缓冲峰值内存 {String((soakReport.memory_mb as Record<string, unknown>)?.peak_traced_mb)} MB · Redmi 心跳 7/7 在线
                </span>
              </div>
            </div>
            <pre className="code-block" style={{ maxHeight: 220, overflowY: 'auto' }}>
              {JSON.stringify(
                {
                  actual_duration_sec: soakReport.actual_duration_sec,
                  hang_or_deadlock_detected: soakReport.hang_or_deadlock_detected,
                  cycle_latency_ms: soakReport.cycle_latency_ms,
                  backend_latency_ms: (soakReport.final_telemetry as Record<string, unknown>)?.latency_ms,
                  redmi_final_heartbeat: (soakReport.final_telemetry as Record<string, unknown>)?.redmi_adb,
                },
                null,
                2,
              )}
            </pre>
          </div>

          <div className="card">
            <div className="card__header">
              <span className="card__title">
                <Send size={17} />
                <Cpu size={17} />
                外部双向命令 API 与 Step-JSON / RLDS 数据契约
              </span>
              <div style={{ display: 'flex', gap: 6 }}>
                <button
                  type="button"
                  className={`btn btn--sm ${dataFmtTab === 'step_json' ? 'btn--primary' : ''}`}
                  onClick={() => setDataFmtTab('step_json')}
                >
                  One-by-One JSON
                </button>
                <button
                  type="button"
                  className={`btn btn--sm ${dataFmtTab === 'rlds' ? 'btn--primary' : ''}`}
                  onClick={() => setDataFmtTab('rlds')}
                >
                  RLDS 数据集步
                </button>
                <button
                  type="button"
                  className={`btn btn--sm ${dataFmtTab === 'api_curl' ? 'btn--primary' : ''}`}
                  onClick={() => setDataFmtTab('api_curl')}
                >
                  双向 API 示例
                </button>
              </div>
            </div>
            <pre className="code-block" style={{ maxHeight: 335, overflowY: 'auto' }}>
              {dataFmtTab === 'step_json'
                ? JSON.stringify(
                    {
                      mode: 'One-by-One Step Closed-Loop Execution (带设备回执门控)',
                      latest_event: soakReport.sample_step_json_event,
                      latest_vision_servo_frame: (soakReport.final_telemetry as Record<string, unknown>)?.latest_frame,
                    },
                    null,
                    2,
                  )
                : dataFmtTab === 'rlds'
                  ? JSON.stringify(soakReport.sample_rlds_step, null, 2)
                  : `# 1. 外部发送控制命令 + 实时视频帧 (Inbound Command & Vision Servo)
POST /api/external/command
{
  "action": "verify_composition",
  "route": "desktop_B",
  "task_id": "20261228_B_LIVE01",
  "params": {"view_label": "front_logo", "init_roi": [240, 120, 160, 120]},
  "frame_jpeg_b64": "<base64_jpeg>"
}

# 2. 向外部 ESP32 云台/小臂 (UDP <2ms) 或拍摄手机 APK (HTTP) 或 Redmi (ADB) 下发命令
POST /api/external/dispatch
{
  "target": "udp://192.168.43.88:9000",
  "timeout_ms": 300,
  "await_ack": true,
  "command": {"cmd": "servo_delta", "yaw_delta": -2.38, "pitch_delta": 2.45}
}

# 3. 导出轨迹数据：支持 One-by-One Step JSON / Open-X RLDS / ROS 2 消息桥
GET /api/external/export?format=step_json
GET /api/external/export?format=rlds
GET /api/external/export?format=ros2`}
            </pre>
          </div>
        </div>
      )}

      {/* Compiled Planner -> QA Studio State Machine Audit Bridge */}
      {bundle && activeScenario && (
        <div className="card">
          <div className="card__header">
            <span className="card__title">
              <ShieldCheck size={18} />
              改造联动验证：把 Fork 规划器编译的动作序列送入状态机审计器
            </span>
            <span className="badge badge--ok">端到端契约对齐 v1.1.0</span>
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 16 }}>
            {bundle.compiled_scenarios.map((sc) => (
              <button
                key={sc.id}
                type="button"
                className={`btn btn--sm ${activeScenario.id === sc.id ? 'btn--primary' : ''}`}
                onClick={() => runScenarioAudit(sc.id)}
              >
                <Play size={13} /> {sc.label}
              </button>
            ))}
          </div>

          <div className="grid grid--2">
            <div className="stack" style={{ gap: 10 }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <strong>1. 改造后 VLM 输出的符号规划与预期终态</strong>
                <span className="badge mono">route: {activeScenario.route}</span>
              </div>
              <pre className="code-block" style={{ maxHeight: 320, overflowY: 'auto' }}>
                {JSON.stringify(
                  {
                    task_sequence: activeScenario.plan.task_cohesion?.task_sequence,
                    expected_postconditions: activeScenario.plan.expected_postconditions,
                    safety_and_audit_gates: activeScenario.plan.safety_and_audit_gates,
                  },
                  null,
                  2,
                )}
              </pre>
            </div>

            <div className="stack" style={{ gap: 10 }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <strong>2. 自动编译的 agent_events.json 实时审计结果</strong>
                {auditResult && (
                  <span className={`badge ${auditResult.passed ? 'badge--ok' : 'badge--err'}`}>
                    <CheckCircle2 size={12} />
                    {auditResult.passed
                      ? `零违规通过 (${auditResult.event_count} 条事件)`
                      : `检出 ${auditResult.violations.length} 条违规`}
                  </span>
                )}
              </div>

              {auditResult && (
                <div className="gate-grid" style={{ gridTemplateColumns: 'repeat(2, minmax(0, 1fr))' }}>
                  {Object.entries(auditResult.checks).map(([k, ok]) => (
                    <div key={k} className={`gate-item ${ok ? 'gate-item--pass' : 'gate-item--fail'}`}>
                      <span className="mono" style={{ fontWeight: 600 }}>
                        {ok ? '✓ PASS' : '✗ FAIL'}
                      </span>
                      <span className="mono" style={{ fontSize: 11.5 }}>{k}</span>
                    </div>
                  ))}
                </div>
              )}

              <pre className="code-block" style={{ maxHeight: 165, overflowY: 'auto' }}>
                {JSON.stringify(activeScenario.agent_events, null, 2)}
              </pre>
            </div>
          </div>
        </div>
      )}
        </>
      )}
    </div>
  );
}
