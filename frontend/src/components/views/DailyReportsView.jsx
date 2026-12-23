import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowDown, ArrowRight, ArrowUpRight, CalendarDays, ChevronDown, ChevronLeft, ChevronRight, Download, Headphones, Menu, RefreshCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { dailyReportsApi } from '../../services/api';
import { briefingPath, captureReadingPosition, restoreReadingPosition } from '../../utils/readingContext';
import { appPath } from '../../utils/publicPath';
import BriefingPeriodTabs from './BriefingPeriodTabs';
import { dayContext } from '../../utils/mobileBrief';
import useReadingScroll from '../../hooks/useReadingScroll';
import useBriefRefresh from '../../hooks/useBriefRefresh';
import { DeliveryNote, DigestList } from './TodayView';
import './research-studio.css';

function editionDate(date, locale) {
  if (!date) return '';
  return new Intl.DateTimeFormat(locale, { month: 'long', day: 'numeric', weekday: 'long', timeZone: 'UTC' })
    .format(new Date(date + 'T00:00:00Z'));
}

function Finding({ item, index, onOpenEpisode, onListen, onAsk }) {
  const { t } = useTranslation();
  const source = item.source;
  return <article id={`finding-${index + 1}`} data-item-id={`finding-${index + 1}`} className="daily-finding">
    <span className="daily-finding-index">{String(index + 1).padStart(2, '0')}</span>
    <div className="daily-finding-body">
      {source?.feed && <p className="studio-kicker">{source.feed}</p>}
      <h3>{item.title}</h3>
      {item.finding && <p className="daily-finding-lead">{item.finding}</p>}
      {item.why_it_matters && <p className="daily-finding-context"><strong>{t('dailyReader.why')}</strong>{item.why_it_matters}</p>}
      {item.evidence && item.evidence_verified === true && (
        <details className="daily-evidence">
          <summary>{t(item.evidence_kind === 'transcript' ? 'dailyReader.transcriptExcerpt' : item.evidence_kind === 'show_notes' ? 'dailyReader.showNotesExcerpt' : 'dailyReader.verifiedExcerpt')} <ChevronDown size={15} /></summary>
          <blockquote lang={item.evidence_language || undefined}>{item.evidence}</blockquote>
        </details>
      )}
      {source?.episode_id && <footer className="daily-finding-footer">
        <button type="button" className="daily-source-link" onClick={() => onOpenEpisode(source.episode_id)} title={source.title}>{source.title}<ArrowUpRight size={14} /></button>
        <button type="button" className="studio-control" onClick={() => onListen(source)}><Headphones size={15} />{t('dailyReader.listen')}</button>
        <button type="button" className="studio-control" onClick={() => onAsk({ episodeId: source.episode_id, label: source.title, prompt: t('dailyReader.findingPrompt', { title: item.title }) })}>{t('dailyReader.askFinding')}<ArrowRight size={14} /></button>
      </footer>}
    </div>
  </article>;
}

export default function DailyReportsView({ date, revision, userId, canGenerate, restoration, onContext, onDate, onPeriodType, onOpenAsk, onOpenMenu, onOpenEpisode, onListen, onToday }) {
  const { t, i18n } = useTranslation();
  const [report, setReport] = useState(null);
  const [archive, setArchive] = useState([]);
  const [archiveError, setArchiveError] = useState(false);
  const [archiveLoading, setArchiveLoading] = useState(true);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState(false);
  const [error, setError] = useState('');
  const [attempt, refresh] = useBriefRefresh();
  const [generationError, setGenerationError] = useState(false);
  const [contentsOpen, setContentsOpen] = useState(() => window.matchMedia('(min-width: 768px)').matches);
  const reportRef = useRef(null);
  const scroll = useRef(null);
  const archiveDialog = useRef(null);
  const generation = useRef(null);
  const exportRequest = useRef(null);
  const restore = useRef(restoration);
  const archiveOpener = useRef(null);
  const edition = report?.editions?.beta1;
  const issueDate = report?.date || date || '';
  const items = edition?.items || [];
  const ready = edition?.status === 'ready' && items.length > 0;
  const currentIndex = archive.findIndex(issue => issue.date === issueDate);
  const older = archive.find(issue => issue.date < issueDate);
  const newer = archive.slice().reverse().find(issue => issue.date > issueDate);
  const latest = currentIndex === 0 && !archiveError;
  const digest = report?.digest;
  const archivedItems = <><DigestList items={digest?.items} title={t('mobile.archiveSources')}
    onEpisode={onOpenEpisode} onListen={onListen} />
    {digest?.episode_count > digest?.items?.length && <p className="daily-timing">{t('mobile.limited', { count: digest.items.length })}</p>}</>;

  useEffect(() => {
    const controller = new AbortController();
    setArchiveError(false);
    dailyReportsApi.archive(controller.signal)
      .then(response => { if (!controller.signal.aborted) setArchive(response.data?.issues || []); })
      .catch(() => { if (!controller.signal.aborted) setArchiveError(true); })
      .finally(() => { if (!controller.signal.aborted) setArchiveLoading(false); });
    return () => controller.abort();
  }, [revision, attempt]);

  useEffect(() => {
    const controller = new AbortController();
    if (!reportRef.current) setLoading(true);
    dailyReportsApi.get(date, false, controller.signal)
      .then(response => {
        if (controller.signal.aborted) return;
        setError('');
        reportRef.current = response.data;
        setReport(response.data);
      })
      .catch(() => { if (!controller.signal.aborted) setError(t('dailyReader.loadError')); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [date, revision, attempt, t]);

  useEffect(() => () => { generation.current?.abort(); generation.current = null; }, []);
  useEffect(() => () => { exportRequest.current?.abort(); exportRequest.current = null; }, []);
  useLayoutEffect(() => {
    if (loading || !report) return;
    const position = restore.current;
    restore.current = null;
    if (position?.scroll && (!position.day || position.day === issueDate)) restoreReadingPosition(scroll.current, position.scroll);
    else scroll.current?.scrollTo({ top: 0 });
  }, [issueDate, loading]);

  function publishContext() {
    const context = dayContext(date, userId, captureReadingPosition(scroll.current), issueDate);
    onContext?.(context);
    if (report && appPath(window.location.pathname) === '/briefing') {
      window.history.replaceState({ ...window.history.state, briefingContext: context }, '', briefingPath('reports', context));
    }
  }
  const onScroll = useReadingScroll(publishContext);
  useEffect(publishContext, [report, issueDate, userId, date]);

  async function generate() {
    if (generation.current) return;
    const controller = new AbortController();
    generation.current = controller;
    setGenerating(true); setGenerationError(false);
    try {
      const response = await dailyReportsApi.get(issueDate, true, controller.signal);
      if (!controller.signal.aborted) {
        if (response.data?.preserved_previous || response.data?.editions?.beta1?.status !== 'ready') setGenerationError(true);
        refresh();
      }
    } catch {
      if (!controller.signal.aborted) setGenerationError(true);
    } finally {
      if (!controller.signal.aborted) { generation.current = null; setGenerating(false); }
    }
  }

  async function exportPdf() {
    if (!issueDate || exportRequest.current) return;
    const controller = new AbortController();
    exportRequest.current = controller;
    setExporting(true);
    setExportError(false);
    try {
      const pdf = await dailyReportsApi.pdf(issueDate, i18n.resolvedLanguage, controller.signal);
      if (controller.signal.aborted) return;
      if (!(pdf instanceof Blob) || pdf.type !== 'application/pdf' || !pdf.size) throw new Error('Invalid PDF response');
      const url = URL.createObjectURL(pdf);
      const link = document.createElement('a');
      link.href = url;
      link.download = `PodMaster-Daily-${issueDate}.pdf`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30_000);
    } catch {
      if (!controller.signal.aborted) setExportError(true);
    } finally {
      if (!controller.signal.aborted) { exportRequest.current = null; setExporting(false); }
    }
  }

  function selectDate(target) {
    if (!target || generating) return;
    archiveDialog.current?.close();
    if (target !== issueDate || !date) onDate(target);
  }

  return <div className="studio-page daily-reader custom-scrollbar" ref={scroll} onScroll={onScroll}>
    <div className="studio-frame">
      <header className="studio-topbar">
        <div className="studio-view-label">
          <button type="button" className="studio-control studio-menu" aria-label={t('ui.openMenu')} onClick={onOpenMenu}><Menu size={19} /></button>
          <span>{t('ui.aIBriefing')}</span>
        </div>
        <BriefingPeriodTabs periodType="day" onPeriodType={onPeriodType} />
        <button type="button" ref={archiveOpener} className="studio-control" onClick={() => archiveDialog.current?.showModal()}><CalendarDays size={16} />{t('dailyReader.archive')}</button>
      </header>

      <main>
        <header className="daily-masthead">
          <div>
            <p className="studio-kicker"><span className="studio-index-dot" /> {t('dailyReader.eyebrow')}</p>
            <h1>{t('dailyReader.title')}</h1>
          </div>
          <div className="daily-edition-date">
            <div>{editionDate(issueDate, i18n.resolvedLanguage)}</div>
            <div className="daily-date-controls">
              <button type="button" className="studio-control studio-icon" aria-label={t('dailyReader.older')} disabled={!older || loading || generating} onClick={() => selectDate(older.date)}><ChevronLeft size={17} /></button>
              {issueDate && <time dateTime={issueDate}>{issueDate}</time>}
              <button type="button" className="studio-control studio-icon" aria-label={t('dailyReader.newer')} disabled={!newer || loading || generating} onClick={() => selectDate(newer.date)}><ChevronRight size={17} /></button>
            </div>
          </div>
        </header>
        <div className="daily-journey">
          <button type="button" className="text-link" onClick={onToday}>{t('mobile.today')}<ArrowUpRight size={15} /></button>
          {date && <button type="button" className="text-link" disabled={generating} onClick={() => onDate(null)}>
            {t('mobile.follow')}<ArrowRight size={15} />
          </button>}
        </div>
        {generationError && <p className="studio-error" role="alert">{t('dailyReader.generationError')}</p>}
        {error && <p className="studio-error" role="alert">{error} <button className="studio-control" onClick={refresh}>{t('ui.reload2')}</button></p>}
        {loading ? <div className="daily-state" role="status">{t('dailyReader.loading')}</div> : ready ? <>
          <section className="daily-lead" aria-labelledby="daily-headline">
            <div className="daily-lead-copy">
              <p className="studio-kicker">{latest ? t('dailyReader.latest') : t('dailyReader.issue')}</p>
              <h2 id="daily-headline">{edition.headline || t('dailyReader.overview')}</h2>
              {edition.summary && <p>{edition.summary}</p>}
              <div className="daily-lead-actions">
                <button type="button" className="studio-primary" onClick={() => scroll.current?.querySelector('#daily-findings')?.scrollIntoView({ block: 'start' })}>{t('dailyReader.read', { count: items.length })}<ArrowDown size={16} /></button>
                <button type="button" className="studio-control" onClick={() => onOpenAsk({ scope: 'daily', date: issueDate, label: t('dailyReader.askIssueLabel', { date: issueDate }) })}>{t('dailyReader.askIssue')}<ArrowUpRight size={15} /></button>
                <button type="button" className="studio-control" disabled={exporting || generating} onClick={exportPdf}><Download size={15} />{t(exporting ? 'dailyReader.exportingPdf' : 'dailyReader.exportPdf')}</button>
              </div>
              {exportError && <div className="studio-error" role="alert">{t('dailyReader.exportError')}</div>}
            </div>
            <aside className="daily-index" aria-label={t('dailyReader.contents')}>
              <button type="button" aria-expanded={contentsOpen} aria-controls="daily-contents-list" className="daily-index-toggle studio-kicker" onClick={() => setContentsOpen(value => !value)}>
                {t('dailyReader.contents')}<ChevronDown size={15} />
              </button>
              <div id="daily-contents-list" hidden={!contentsOpen}>
              {items.map((item, index) => <button key={index} type="button" onClick={() => {
                const target = scroll.current?.querySelector(`#finding-${index + 1}`);
                target?.querySelector('h3')?.setAttribute('tabindex', '-1');
                target?.querySelector('h3')?.focus({ preventScroll: true });
                target?.scrollIntoView({ block: 'start' });
              }}>
                <span>{String(index + 1).padStart(2, '0')}</span><strong>{item.title}</strong><ArrowUpRight size={14} />
              </button>)}
              </div>
            </aside>
          </section>
          <section className="daily-findings" id="daily-findings" aria-labelledby="daily-findings-title">
            <header><h2 id="daily-findings-title">{t('dailyReader.findings')}</h2><span>{t('dailyReader.sourceCount', { count: report.episode_count || 0 })}</span></header>
            {items.map((item, index) => <Finding key={index} item={item} index={index} onOpenEpisode={onOpenEpisode} onListen={onListen} onAsk={onOpenAsk} />)}
          </section>
          {digest?.items?.length > 0 && <details className="daily-sources">
            <summary>{t('mobile.archiveCount', { value: digest.episode_count })}<ChevronDown size={18} /></summary>
            {archivedItems}
          </details>}
        </> : report?.delivery ? <>
          <DeliveryNote delivery={report.delivery} />
          {archivedItems}
          {!digest?.items?.length && <div className="daily-state">
            <CalendarDays size={26} />
            <h2>{t('mobile.noIssue')}</h2>
            {archive.find(row => !row.digest_only && row.date !== issueDate) && <button className="studio-control" disabled={generating}
              onClick={() => selectDate(archive.find(row => !row.digest_only && row.date !== issueDate).date)}>{t('dailyReader.readLatest')} <ArrowRight size={16} /></button>}
          </div>}
        </> : !error && <section className="daily-state">
          <CalendarDays size={26} />
          <h2>{t(edition?.status === 'degraded' ? 'dailyReader.unfinished' : edition?.status === 'empty' ? 'dailyReader.noMaterials' : 'dailyReader.unpublished')}</h2>
          <p>{t('dailyReader.chooseAnother')}</p>
          {archive[0] && archive[0].date !== issueDate && <button className="studio-control" disabled={generating} onClick={() => selectDate(archive[0].date)}>{t('dailyReader.readLatest')} <ArrowRight size={16} /></button>}
        </section>}
        {canGenerate && !loading && report && !['open', 'paused', 'generating', 'no_episodes', 'no_text'].includes(report.delivery?.state) && <footer className="daily-maintenance">
          <button type="button" className="studio-control" onClick={generate} disabled={generating || !issueDate}><RefreshCw size={15} className={generating ? 'br-spinning' : ''} />{t(generating ? 'dailyReader.generating' : 'dailyReader.regenerate')}</button>
        </footer>}
      </main>
    </div>
    <dialog ref={archiveDialog} className="studio-dialog" onClose={() => archiveOpener.current?.focus()}>
      <header><h2>{t('dailyReader.archive')}</h2><button type="button" className="studio-control" onClick={() => archiveDialog.current.close()}>{t('dailyReader.close')}</button></header>
      <label className="daily-date-input">{t('dailyReader.specificDate')}<input type="date" value={issueDate} disabled={generating} onChange={event => selectDate(event.target.value)} /></label>
      {archiveError ? <p className="studio-error">{t('dailyReader.archiveError')} <button className="studio-control" onClick={refresh}>{t('ui.reload2')}</button></p> : archiveLoading ? <p className="daily-archive-empty" role="status">{t('dailyReader.loading')}</p> : !archive.length && <p className="daily-archive-empty">{t('dailyReader.noIssues')}</p>}
      <div className="daily-archive-list">
        {archive.map(issue => <button type="button" key={issue.date} disabled={generating} aria-current={issueDate === issue.date ? 'date' : undefined} onClick={() => selectDate(issue.date)}>
          <time dateTime={issue.date}>{issue.date}</time><span>{issue.headline || (issue.digest_only ? t('mobile.digestCount', { value: issue.episode_count }) : t('dailyReader.title'))}</span><ArrowUpRight size={15} />
        </button>)}
      </div>
    </dialog>
  </div>;
}
