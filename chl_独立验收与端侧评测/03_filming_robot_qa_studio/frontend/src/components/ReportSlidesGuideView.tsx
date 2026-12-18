import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  BarChart3,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  Copy,
  Database,
  HelpCircle,
  Image as ImageIcon,
  Layers,
  Maximize2,
  MessageSquareQuote,
  Presentation,
  Search,
  ShieldCheck,
  Sparkles,
  X,
} from 'lucide-react';
import {
  ALL_SLIDE_QAS,
  DATA_PROVENANCE_TABLE,
  GLOSSARY_TERMS,
  REPORT_SLIDES,
  type ProvenanceLevel,
  type SlideQAItem,
} from '../data/reportReferenceData';

interface Props {
  onToast: (msg: string) => void;
}

type GuideMode = 'slides' | 'glossary' | 'audit_qa';
type GlossaryCategory = 'all' | 'strategy_hw' | 'vision_metrics' | 'protocol_qa';
type ProvenanceFilter = 'all' | ProvenanceLevel;
type QaTagFilter = 'all' | SlideQAItem['tag'];

const PROVENANCE_BADGE_CLASS: Record<ProvenanceLevel, string> = {
  hardware: 'badge--ok',
  code_eval: 'badge--info',
  mixed: 'badge--gold',
  estimate: 'badge--warn',
};

const GLOSSARY_CAT_LABELS: Record<GlossaryCategory, string> = {
  all: '全部词条',
  strategy_hw: '项目策略与硬件',
  vision_metrics: '视觉模型与指标',
  protocol_qa: '协议控制与验收',
};

const QA_TAG_OPTIONS: Array<{ id: QaTagFilter; label: string }> = [
  { id: 'all', label: '全部类型' },
  { id: '高频必考', label: '高频必考' },
  { id: '数据出处', label: '数据出处' },
  { id: '算法原理', label: '算法原理' },
  { id: '工程落地', label: '工程落地' },
  { id: '概念拆解', label: '概念拆解' },
];

export function ReportSlidesGuideView({ onToast }: Props) {
  const [mode, setMode] = useState<GuideMode>('slides');
  const [slideIdx, setSlideIdx] = useState<number>(0);
  const [lightboxOpen, setLightboxOpen] = useState<boolean>(false);
  const [openQaIds, setOpenQaIds] = useState<Record<string, boolean>>({});

  // Glossary filter state
  const [glossQuery, setGlossQuery] = useState<string>('');
  const [glossCat, setGlossCat] = useState<GlossaryCategory>('all');

  // Audit table & global Q&A filter state
  const [provFilter, setProvFilter] = useState<ProvenanceFilter>('all');
  const [qaQuery, setQaQuery] = useState<string>('');
  const [qaTag, setQaTag] = useState<QaTagFilter>('all');
  const [qaSlideFilter, setQaSlideFilter] = useState<number>(0);

  const activeSlide = REPORT_SLIDES[slideIdx] ?? REPORT_SLIDES[0];
  const totalSec = useMemo(
    () => REPORT_SLIDES.reduce((acc, item) => acc + item.durationSec, 0),
    [],
  );

  // Keyboard navigation in slides mode + Esc for lightbox
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (lightboxOpen) {
        if (e.key === 'Escape') setLightboxOpen(false);
        if (e.key === 'ArrowLeft') setSlideIdx((i) => Math.max(0, i - 1));
        if (e.key === 'ArrowRight') setSlideIdx((i) => Math.min(REPORT_SLIDES.length - 1, i + 1));
        return;
      }
      if (mode !== 'slides') return;
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA')) return;
      if (e.key === 'ArrowLeft') setSlideIdx((i) => Math.max(0, i - 1));
      if (e.key === 'ArrowRight') setSlideIdx((i) => Math.min(REPORT_SLIDES.length - 1, i + 1));
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [lightboxOpen, mode]);

  const jumpToSlide = (num: number) => {
    const idx = Math.max(0, Math.min(REPORT_SLIDES.length - 1, num - 1));
    setSlideIdx(idx);
    setMode('slides');
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const toggleQa = (id: string) => {
    setOpenQaIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const expandAllCurrentQas = (expand: boolean) => {
    const patch: Record<string, boolean> = {};
    activeSlide.qas.forEach((q) => {
      patch[q.id] = expand;
    });
    setOpenQaIds((prev) => ({ ...prev, ...patch }));
  };

  const copyText = (text: string, label: string) => {
    navigator.clipboard
      ?.writeText(text)
      .then(() => onToast(`已复制${label}`))
      .catch(() => onToast('复制失败，请手动选中复制'));
  };

  const filteredGlossary = useMemo(() => {
    const q = glossQuery.trim().toLowerCase();
    return GLOSSARY_TERMS.filter((item) => {
      if (glossCat !== 'all' && item.category !== glossCat) return false;
      if (!q) return true;
      return (
        item.term.toLowerCase().includes(q) ||
        item.fullName.toLowerCase().includes(q) ||
        item.plainMeaning.toLowerCase().includes(q) ||
        item.projectRole.toLowerCase().includes(q)
      );
    });
  }, [glossCat, glossQuery]);

  const filteredProvenance = useMemo(() => {
    if (provFilter === 'all') return DATA_PROVENANCE_TABLE;
    return DATA_PROVENANCE_TABLE.filter((row) => row.level === provFilter);
  }, [provFilter]);

  const filteredAllQas = useMemo(() => {
    const q = qaQuery.trim().toLowerCase();
    return ALL_SLIDE_QAS.filter((item) => {
      if (qaTag !== 'all' && item.tag !== qaTag) return false;
      if (qaSlideFilter !== 0 && item.slideNum !== qaSlideFilter) return false;
      if (!q) return true;
      return (
        item.question.toLowerCase().includes(q) ||
        item.answer.toLowerCase().includes(q) ||
        item.tag.toLowerCase().includes(q)
      );
    });
  }, [qaQuery, qaSlideFilter, qaTag]);

  return (
    <div className="stack">
      {/* Header Banner */}
      <div className="page-header">
        <div className="page-header__main">
          <span className="page-header__eyebrow">
            WEEK 1 TEAM PRESENTATION HANDBOOK · 10 SLIDES FULL DECODER &amp; DEFENSE Q&amp;A
          </span>
          <h1>第一周汇报 PPT 全 10 页逐图精讲与答辩手册</h1>
          <p className="page-header__sub">
            完整同步方向二小组《具身智能拍片机器人 · 第一周项目进展汇报》（全 10 页）每一页高清幻灯片、卡片白话翻译、右上示意图与右下 R 科学图逐项读数、30 秒脱稿口播稿、{GLOSSARY_TERMS.length} 条黑话词典，以及全部数据真伪口径核查与 {ALL_SLIDE_QAS.length} 道评委高频追问答法。
          </p>
        </div>
        <div className="page-header__meta">
          <span className="badge badge--ok mono">
            <Presentation size={12} /> 10 页全收录
          </span>
          <span className="badge badge--gold mono">
            <Clock size={12} /> 建议总时长 {Math.floor(totalSec / 60)} 分 {totalSec % 60} 秒
          </span>
        </div>
      </div>

      {/* 3-Mode Inner Switcher */}
      <div className="ppt-mode-bar">
        <button
          type="button"
          className={`ppt-mode-btn ${mode === 'slides' ? 'ppt-mode-btn--active' : ''}`}
          onClick={() => setMode('slides')}
        >
          <Presentation size={16} />
          <span>逐页精讲（01–10 页全图解）</span>
        </button>
        <button
          type="button"
          className={`ppt-mode-btn ${mode === 'glossary' ? 'ppt-mode-btn--active' : ''}`}
          onClick={() => setMode('glossary')}
        >
          <BookOpen size={16} />
          <span>术语与模型白话词典（{GLOSSARY_TERMS.length} 条）</span>
        </button>
        <button
          type="button"
          className={`ppt-mode-btn ${mode === 'audit_qa' ? 'ppt-mode-btn--active' : ''}`}
          onClick={() => setMode('audit_qa')}
        >
          <ShieldCheck size={16} />
          <span>数据出处核查表 &amp; {ALL_SLIDE_QAS.length} 题答辩库</span>
        </button>
      </div>

      {/* ==================================================================== */}
      {/* MODE 1: SLIDE-BY-SLIDE FULL DECODER                                  */}
      {/* ==================================================================== */}
      {mode === 'slides' && (
        <div className="stack">
          {/* 10-Slide Filmstrip Selector */}
          <div className="card" style={{ padding: '14px 16px' }}>
            <div className="ppt-filmstrip-head">
              <span className="mono" style={{ fontSize: 12.5, color: 'var(--color-text-2)' }}>
                点击缩略卡或按键盘 ← / → 快速切页（当前第 {String(activeSlide.slideNum).padStart(2, '0')} / 10 页）
              </span>
              <div style={{ display: 'flex', gap: 8 }}>
                <button
                  type="button"
                  className="btn btn--sm"
                  disabled={slideIdx === 0}
                  onClick={() => setSlideIdx((i) => Math.max(0, i - 1))}
                >
                  <ChevronLeft size={14} /> 上一页
                </button>
                <button
                  type="button"
                  className="btn btn--sm btn--primary"
                  disabled={slideIdx === REPORT_SLIDES.length - 1}
                  onClick={() => setSlideIdx((i) => Math.min(REPORT_SLIDES.length - 1, i + 1))}
                >
                  下一页 <ChevronRight size={14} />
                </button>
              </div>
            </div>

            <div className="ppt-filmstrip" role="tablist" aria-label="PPT 页码切换">
              {REPORT_SLIDES.map((s, idx) => {
                const isAct = idx === slideIdx;
                return (
                  <button
                    key={s.slideNum}
                    type="button"
                    role="tab"
                    aria-selected={isAct}
                    className={`ppt-thumb ${isAct ? 'ppt-thumb--active' : ''}`}
                    onClick={() => setSlideIdx(idx)}
                  >
                    <div className="ppt-thumb__imgwrap">
                      <img src={s.imagePath} alt={`第 ${s.slideNum} 页预览`} loading="lazy" />
                      <span className="ppt-thumb__num mono">{String(s.slideNum).padStart(2, '0')}</span>
                    </div>
                    <span className="ppt-thumb__title">{s.title}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Active Slide Main Stage: HD Image + Core Summary + Oral Script */}
          <div className="ppt-stage-grid">
            <div className="card ppt-preview-card">
              <div className="card__header" style={{ marginBottom: 10 }}>
                <span className="card__title">
                  <ImageIcon size={17} />
                  {activeSlide.pageLabel} · {activeSlide.section}
                </span>
                <button
                  type="button"
                  className="btn btn--sm"
                  onClick={() => setLightboxOpen(true)}
                  title="点击全屏高清查看本页 PPT"
                >
                  <Maximize2 size={13} /> 高清全屏放大
                </button>
              </div>

              <div
                className="ppt-slide-frame"
                onClick={() => setLightboxOpen(true)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') setLightboxOpen(true);
                }}
                title="点击放大查看全页细节"
              >
                <img
                  src={activeSlide.imagePath}
                  alt={`${activeSlide.pageLabel} ${activeSlide.title}`}
                />
                <span className="ppt-slide-frame__hint">
                  <Maximize2 size={12} /> 点击放大看清每个图表数字
                </span>
              </div>

              <div className="ppt-meta-strip">
                <div>
                  <strong style={{ fontSize: 16 }}>{activeSlide.title}</strong>
                  <p style={{ fontSize: 13.5, color: 'var(--color-text-2)', marginTop: 4 }}>
                    {activeSlide.subtitle}
                  </p>
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}>
                  <span className="badge mono">负责：{activeSlide.owners}</span>
                  <span className="badge badge--gold mono">
                    <Clock size={12} /> 建议讲 {activeSlide.durationSec} 秒
                  </span>
                </div>
              </div>
            </div>

            <div className="stack" style={{ gap: 14 }}>
              {/* Core Takeaway */}
              <div className="card ppt-callout-card">
                <div className="card__header" style={{ marginBottom: 8 }}>
                  <span className="card__title">
                    <Sparkles size={17} /> 这页的核心定调（评委最该记住的一句话）
                  </span>
                </div>
                <p style={{ fontSize: 14.5, lineHeight: 1.75, color: 'var(--color-text)' }}>
                  {activeSlide.coreMessage}
                </p>
              </div>

              {/* 30-sec Oral Script */}
              <div className="card">
                <div className="card__header" style={{ marginBottom: 8 }}>
                  <span className="card__title">
                    <MessageSquareQuote size={17} /> 可直接照讲的 {activeSlide.durationSec} 秒口播稿
                  </span>
                  <button
                    type="button"
                    className="btn btn--sm"
                    onClick={() => copyText(activeSlide.oralScript, `${activeSlide.pageLabel}口播稿`)}
                  >
                    <Copy size={13} /> 复制口播稿
                  </button>
                </div>
                <div className="ppt-script-box">{activeSlide.oralScript}</div>
              </div>
            </div>
          </div>

          {/* Dual Figures Deep Decoder (Top Visual + Bottom R Scientific Plot) */}
          <div className="card">
            <div className="card__header">
              <span className="card__title">
                <BarChart3 size={18} /> 本页两幅核心配图逐项精讲（坐标系符号、每条数值、真实来源与防问倒答法）
              </span>
              <span className="badge mono">共 {activeSlide.figures.length} 幅图</span>
            </div>

            <div className="grid grid--2" style={{ alignItems: 'start' }}>
              {activeSlide.figures.map((fig) => (
                <div key={fig.slot} className="ppt-figure-card">
                  <div className="ppt-figure-card__head">
                    <span className="badge mono">{fig.slotLabel}</span>
                    <span className={`badge ${PROVENANCE_BADGE_CLASS[fig.provenance]}`}>
                      {fig.provenance === 'hardware' ? (
                        <CheckCircle2 size={12} />
                      ) : fig.provenance === 'estimate' ? (
                        <AlertTriangle size={12} />
                      ) : (
                        <Database size={12} />
                      )}
                      {fig.provenanceBadge}
                    </span>
                  </div>

                  <h3 style={{ fontSize: 15.5, margin: '8px 0 6px' }}>{fig.title}</h3>
                  <p style={{ fontSize: 13.5, color: 'var(--color-text-2)', lineHeight: 1.65 }}>
                    {fig.overview}
                  </p>

                  {/* Symbols / Axes */}
                  {fig.axesAndSymbols.length > 0 && (
                    <div className="ppt-subblock">
                      <div className="ppt-subblock__title">坐标轴 / 符号 / 图元含义</div>
                      <div className="ppt-kv-list">
                        {fig.axesAndSymbols.map((ax) => (
                          <div key={ax.symbol} className="ppt-kv-item">
                            <code className="ppt-sym-chip">{ax.symbol}</code>
                            <span>{ax.meaning}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Line-by-line Readings */}
                  <div className="ppt-subblock">
                    <div className="ppt-subblock__title">逐点 / 逐柱精确读数与解读</div>
                    <div className="ppt-reading-list">
                      {fig.readings.map((rd) => (
                        <div key={rd.label} className="ppt-reading-row">
                          <div className="ppt-reading-row__top">
                            <strong>{rd.label}</strong>
                            <span className="mono ppt-reading-val">{rd.value}</span>
                          </div>
                          <p>{rd.note}</p>
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Provenance & Honest Answer */}
                  <div className="ppt-provenance-box">
                    <div>
                      <strong>数据来源与求法：</strong>
                      <span>{fig.howObtained}</span>
                    </div>
                    <div className="ppt-honest-tip">
                      <strong>评委追问标准话术：</strong>
                      <span>{fig.honestAnswerTip}</span>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Left Cards Plain-Language Breakdown */}
          <div className="card">
            <div className="card__header">
              <span className="card__title">
                <Layers size={18} /> 本页文字卡片逐条白话拆解（把每句专业黑话讲透）
              </span>
              <span className="badge mono">{activeSlide.cards.length} 块正文内容</span>
            </div>

            <div className="grid grid--2">
              {activeSlide.cards.map((c) => (
                <div key={c.label} className="ppt-decoder-card">
                  <div className="ppt-decoder-card__head">
                    <strong>{c.label}</strong>
                    <span className="badge badge--gold mono">{c.metricBadge}</span>
                  </div>
                  <blockquote className="ppt-orig-quote">「{c.originalText}」</blockquote>
                  <p className="ppt-plain-body">
                    <strong>通俗解读：</strong>
                    {c.plainExplain}
                  </p>
                  <div className="ppt-takeaway">
                    <strong>汇报强调点：</strong>
                    {c.keyTakeaway}
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Per-Slide High-Probability Judge Q&A */}
          <div className="card">
            <div className="card__header">
              <span className="card__title">
                <HelpCircle size={18} /> {activeSlide.pageLabel} 评委 / 学长最可能追问的 {activeSlide.qas.length} 个问题
              </span>
              <div style={{ display: 'flex', gap: 8 }}>
                <button
                  type="button"
                  className="btn btn--sm"
                  onClick={() => expandAllCurrentQas(true)}
                >
                  全部展开
                </button>
                <button
                  type="button"
                  className="btn btn--sm"
                  onClick={() => expandAllCurrentQas(false)}
                >
                  全部收起
                </button>
              </div>
            </div>

            <div className="stack" style={{ gap: 10 }}>
              {activeSlide.qas.map((qa, qIdx) => {
                const isOpen = openQaIds[qa.id] ?? qIdx === 0;
                return (
                  <div key={qa.id} className={`ppt-qa-item ${isOpen ? 'ppt-qa-item--open' : ''}`}>
                    <button
                      type="button"
                      className="ppt-qa-trigger"
                      onClick={() => toggleQa(qa.id)}
                      aria-expanded={isOpen}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, textAlign: 'left' }}>
                        <span className="badge badge--gold mono">{qa.tag}</span>
                        <span style={{ fontWeight: 600, fontSize: 14.5 }}>
                          Q{qIdx + 1}：{qa.question}
                        </span>
                      </div>
                      {isOpen ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                    </button>
                    {isOpen && (
                      <div className="ppt-qa-answer">
                        <p>{qa.answer}</p>
                        <div style={{ marginTop: 8, display: 'flex', justifyContent: 'flex-end' }}>
                          <button
                            type="button"
                            className="btn btn--sm"
                            onClick={() => copyText(`问：${qa.question}\n答：${qa.answer}`, '该条问答')}
                          >
                            <Copy size={12} /> 复制答法
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          {/* Bottom Prev/Next Footer */}
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
            <button
              type="button"
              className="btn"
              disabled={slideIdx === 0}
              onClick={() => {
                setSlideIdx((i) => Math.max(0, i - 1));
                window.scrollTo({ top: 0, behavior: 'smooth' });
              }}
            >
              <ChevronLeft size={15} />
              {slideIdx > 0 ? `上一页：${REPORT_SLIDES[slideIdx - 1].pageLabel}` : '已是第 01 页'}
            </button>
            <span className="mono" style={{ fontSize: 13, color: 'var(--color-text-3)' }}>
              {activeSlide.pageLabel} / 共 10 页
            </span>
            <button
              type="button"
              className="btn btn--primary"
              disabled={slideIdx === REPORT_SLIDES.length - 1}
              onClick={() => {
                setSlideIdx((i) => Math.min(REPORT_SLIDES.length - 1, i + 1));
                window.scrollTo({ top: 0, behavior: 'smooth' });
              }}
            >
              {slideIdx < REPORT_SLIDES.length - 1
                ? `下一页：${REPORT_SLIDES[slideIdx + 1].pageLabel}`
                : '已是第 10 页'}
              <ChevronRight size={15} />
            </button>
          </div>
        </div>
      )}

      {/* ==================================================================== */}
      {/* MODE 2: GLOSSARY & MODEL FULL-NAME DICTIONARY                        */}
      {/* ==================================================================== */}
      {mode === 'glossary' && (
        <div className="card">
          <div className="card__header">
            <span className="card__title">
              <BookOpen size={18} /> 汇报 PPT 专业术语、英文全称与模型白话速查词典（{filteredGlossary.length} / {GLOSSARY_TERMS.length}）
            </span>
          </div>

          <div className="ppt-filter-bar">
            <div style={{ position: 'relative', flex: '1 1 260px' }}>
              <Search
                size={14}
                style={{ position: 'absolute', left: 10, top: 11, color: 'var(--color-text-3)' }}
              />
              <input
                className="input"
                style={{ paddingLeft: 32 }}
                value={glossQuery}
                onChange={(e) => setGlossQuery(e.target.value)}
                placeholder="搜任意卡壳词：如 购一借余、IoU、SM7635、预测头、SmolVLA、云台流、RLDS…"
              />
            </div>

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {(Object.keys(GLOSSARY_CAT_LABELS) as GlossaryCategory[]).map((cat) => (
                <button
                  key={cat}
                  type="button"
                  className={`btn btn--sm ${glossCat === cat ? 'btn--primary' : ''}`}
                  onClick={() => setGlossCat(cat)}
                >
                  {GLOSSARY_CAT_LABELS[cat]}
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid--2" style={{ marginTop: 14 }}>
            {filteredGlossary.map((g) => (
              <div key={g.term} className="ppt-glossary-card">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                  <div>
                    <strong style={{ fontSize: 15 }}>{g.term}</strong>
                    <div className="mono" style={{ fontSize: 12, color: 'var(--color-text-3)', marginTop: 2 }}>
                      {g.fullName}
                    </div>
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, justifyContent: 'flex-end' }}>
                    {g.slideRefs.map((n) => (
                      <button
                        key={n}
                        type="button"
                        className="badge mono ppt-jump-pill"
                        onClick={() => jumpToSlide(n)}
                        title={`跳转到第 ${n} 页精讲`}
                      >
                        P{String(n).padStart(2, '0')}
                      </button>
                    ))}
                  </div>
                </div>
                <p style={{ fontSize: 13.5, lineHeight: 1.68, marginTop: 8, color: 'var(--color-text)' }}>
                  <strong>白话解释：</strong>
                  {g.plainMeaning}
                </p>
                <p style={{ fontSize: 13, lineHeight: 1.6, marginTop: 6, color: 'var(--color-text-2)' }}>
                  <strong>在咱项目里的作用：</strong>
                  {g.projectRole}
                </p>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ==================================================================== */}
      {/* MODE 3: HONEST DATA PROVENANCE AUDIT TABLE + GLOBAL 41-Q&A BANK      */}
      {/* ==================================================================== */}
      {mode === 'audit_qa' && (
        <div className="stack">
          {/* Transparent Data Provenance Table */}
          <div className="card">
            <div className="card__header">
              <span className="card__title">
                <Database size={18} /> 全册 10 页数据出处透明核查总表（哪些是真机硬测、哪些是代码实跑、哪些是参考示意）
              </span>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {(
                  [
                    ['all', '全部'],
                    ['hardware', '真机/实拍硬数据'],
                    ['code_eval', '评测代码实跑'],
                    ['mixed', '实测边界+可视化'],
                    ['estimate', '参考/示意估值'],
                  ] as Array<[ProvenanceFilter, string]>
                ).map(([k, lbl]) => (
                  <button
                    key={k}
                    type="button"
                    className={`btn btn--sm ${provFilter === k ? 'btn--primary' : ''}`}
                    onClick={() => setProvFilter(k)}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            </div>

            <div className="ppt-honest-banner">
              <AlertTriangle size={16} />
              <span>
                <strong>答辩铁律（防踩坑）：</strong>
                第 1、6、7、9、10 页的核心耗时、IoU、29.0 ℃ 温升、126.38 秒压测延迟与内存上限全部是<strong>实打实的硬件与压测硬数据</strong>；第 2 页的三路线评分（0.92/0.85）与周里程碑（25%/55%/82%）以及第 3 页的借用估值（180/2600 → 82.2%）与四线进度（100%/95%/88%/78%）属于<strong>定性转定量示意与参考估算</strong>。评委一问就大方说清口径，既严谨又不怕追问！
              </span>
            </div>

            <div className="table-wrap" style={{ marginTop: 12 }}>
              <table className="studio-table">
                <thead>
                  <tr>
                    <th style={{ width: 64 }}>页码</th>
                    <th style={{ width: 210 }}>图表与关键数值</th>
                    <th style={{ width: 150 }}>数据性质</th>
                    <th>真实计算方式与来源</th>
                    <th>评委追问安全答法</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredProvenance.map((row, idx) => (
                    <tr key={`${row.slideNum}-${idx}`}>
                      <td>
                        <button
                          type="button"
                          className="badge mono ppt-jump-pill"
                          onClick={() => jumpToSlide(row.slideNum)}
                        >
                          P{String(row.slideNum).padStart(2, '0')}
                        </button>
                      </td>
                      <td>
                        <div style={{ fontWeight: 600, fontSize: 13.5 }}>{row.item}</div>
                        <div className="mono" style={{ fontSize: 12, color: 'var(--color-text-3)', marginTop: 3 }}>
                          {row.values}
                        </div>
                      </td>
                      <td>
                        <span className={`badge ${PROVENANCE_BADGE_CLASS[row.level]}`}>
                          {row.levelLabel}
                        </span>
                      </td>
                      <td style={{ fontSize: 13, lineHeight: 1.6 }}>{row.exactSource}</td>
                      <td style={{ fontSize: 13, lineHeight: 1.6, color: 'var(--color-text-2)' }}>
                        {row.judgeSafeWording}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* Full 41-Question Searchable Defense Bank */}
          <div className="card">
            <div className="card__header">
              <span className="card__title">
                <HelpCircle size={18} /> 全册答辩追问检索库（匹配 {filteredAllQas.length} / {ALL_SLIDE_QAS.length} 题）
              </span>
            </div>

            <div className="ppt-filter-bar">
              <div style={{ position: 'relative', flex: '1 1 260px' }}>
                <Search
                  size={14}
                  style={{ position: 'absolute', left: 10, top: 11, color: 'var(--color-text-3)' }}
                />
                <input
                  className="input"
                  style={{ paddingLeft: 32 }}
                  value={qaQuery}
                  onChange={(e) => setQaQuery(e.target.value)}
                  placeholder="搜评委可能问的任何关键词：如 遮挡、51.00、82.2%、机械臂、RLDS、温度、原语…"
                />
              </div>

              <select
                className="input"
                style={{ width: 'auto', minWidth: 130 }}
                value={qaSlideFilter}
                onChange={(e) => setQaSlideFilter(Number(e.target.value))}
                aria-label="按页码筛选"
              >
                <option value={0}>全部 10 页</option>
                {REPORT_SLIDES.map((s) => (
                  <option key={s.slideNum} value={s.slideNum}>
                    {s.pageLabel}
                  </option>
                ))}
              </select>

              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {QA_TAG_OPTIONS.map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    className={`btn btn--sm ${qaTag === t.id ? 'btn--primary' : ''}`}
                    onClick={() => setQaTag(t.id)}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="stack" style={{ gap: 10, marginTop: 14 }}>
              {filteredAllQas.map((qa) => (
                <div key={qa.id} className="ppt-qa-item ppt-qa-item--open">
                  <div className="ppt-qa-static-head">
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <button
                        type="button"
                        className="badge mono ppt-jump-pill"
                        onClick={() => jumpToSlide(qa.slideNum)}
                      >
                        第 {String(qa.slideNum).padStart(2, '0')} 页
                      </button>
                      <span className="badge badge--gold mono">{qa.tag}</span>
                      <strong style={{ fontSize: 14.5 }}>{qa.question}</strong>
                    </div>
                  </div>
                  <div className="ppt-qa-answer">
                    <p>{qa.answer}</p>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Fullscreen HD Lightbox */}
      {lightboxOpen && (
        <div
          className="ppt-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label={`${activeSlide.pageLabel} 高清预览`}
          onClick={() => setLightboxOpen(false)}
        >
          <div className="ppt-lightbox__inner" onClick={(e) => e.stopPropagation()}>
            <div className="ppt-lightbox__bar">
              <strong className="mono">
                {activeSlide.pageLabel} · {activeSlide.title}
              </strong>
              <div style={{ display: 'flex', gap: 8 }}>
                <button
                  type="button"
                  className="btn btn--sm"
                  disabled={slideIdx === 0}
                  onClick={() => setSlideIdx((i) => Math.max(0, i - 1))}
                >
                  <ChevronLeft size={14} /> 上一页
                </button>
                <button
                  type="button"
                  className="btn btn--sm"
                  disabled={slideIdx === REPORT_SLIDES.length - 1}
                  onClick={() => setSlideIdx((i) => Math.min(REPORT_SLIDES.length - 1, i + 1))}
                >
                  下一页 <ChevronRight size={14} />
                </button>
                <button
                  type="button"
                  className="btn btn--sm btn--primary"
                  onClick={() => setLightboxOpen(false)}
                >
                  <X size={14} /> 关闭 (Esc)
                </button>
              </div>
            </div>
            <img
              className="ppt-lightbox__img"
              src={activeSlide.imagePath}
              alt={`${activeSlide.pageLabel} 高清大图`}
            />
          </div>
        </div>
      )}
    </div>
  );
}
