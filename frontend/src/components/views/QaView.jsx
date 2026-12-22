import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowUpRight, AudioLines, BookOpen, CalendarDays, ChevronDown, FileText, Layers3, Plus, Search } from 'lucide-react';
import { episodesApi, searchApi } from '../../services/api';
import { formatPeriodLabel } from '../../utils/localization';
import AiChat from '../ai/AiChat';
import './research-studio.css';

const scopeOptions = [
  { id: 'all', icon: Layers3 },
  { id: 'daily', icon: CalendarDays },
  { id: 'briefing', icon: FileText },
];
const presets = {
  all: ['qa.qWeekly', 'qa.qCrossShow', 'qa.qAISafety'],
  daily: ['research.dailyDigest', 'research.dailyCompare', 'research.dailyListen'],
  issue: ['research.issueDigest', 'research.issueCompare', 'research.issueListen'],
  briefing: ['research.reportDigest', 'research.reportCompare', 'qa.qPeople'],
  episode: ['qa.qCoreArgs', 'qa.qNumbers', 'qa.qGuestView'],
};

function readSlot(key) {
  try { return sessionStorage.getItem(key) === '1' ? '1' : '0'; }
  catch { return '0'; }
}

function EpisodeContext({ episodeId }) {
  const { t } = useTranslation();
  const dialog = useRef(null);
  const opener = useRef(null);
  const [data, setData] = useState(null);
  const [state, setState] = useState('idle');

  async function open(event) {
    opener.current = event.currentTarget;
    dialog.current?.showModal();
    if (state === 'loading' || data) return;
    setState('loading');
    try {
      const response = await searchApi.episodeContext(episodeId);
      setData(response?.data || null);
      setState('ready');
    } catch {
      setState('error');
    }
  }

  return <>
    <button type="button" className="studio-control" onClick={open}>{t('research.episodeContext')}</button>
    <dialog ref={dialog} className="studio-dialog" onClose={() => opener.current?.focus()}>
      <header><h2>{t('research.episodeContext')}</h2><button type="button" className="studio-control" onClick={() => dialog.current.close()}>{t('dailyReader.close')}</button></header>
      <div className="research-source-content">
        {state === 'loading' && <p role="status">{t('dailyReader.loading')}</p>}
        {state === 'error' && <p role="alert">{t('research.contextError')}</p>}
        {data?.people?.length > 0 && <ul className="research-people">
          {data.people.map((person, index) => <li key={index}><strong>{person.name}</strong>{person.role && <small>{person.role}</small>}</li>)}
        </ul>}
        {data?.digest && <div className="research-reply-prose"><p>{data.digest}</p></div>}
        {state === 'ready' && !data?.people?.length && !data?.digest && <p>{t('research.noContext')}</p>}
      </div>
    </dialog>
  </>;
}

export default function QaView({ currentUser, location, onScope, onOpenEpisode, onOpenBriefing, onListen }) {
  const { t, i18n } = useTranslation();
  const [recent, setRecent] = useState(null);
  const [query, setQuery] = useState('');
  const [sourceError, setSourceError] = useState(false);
  const [loadedLabel, setLoadedLabel] = useState('');
  const [slotOverride, setSlotOverride] = useState(null);
  const scopeChooser = useRef(null);
  const opener = useRef(null);
  const scope = location.scope;
  const scopeKind = scope.episodeId ? 'episode' : scope.issue ? 'issue' : scope.scope || 'all';
  const activeScope = scope.episodeId || scope.issue ? null : scope.scope || 'all';
  const storageBase = `podmaster_research_v2:${currentUser.id}:${scope.episodeId || scope.scope || 'all'}:${scope.issue?.start || ''}:${scope.issue?.type || ''}`;
  const slot = slotOverride?.base === storageBase ? slotOverride.slot : readSlot(storageBase);
  const threadKey = `${storageBase}:${slot}`;
  const scopeLabel = scope.issue ? formatPeriodLabel(scope.issue, i18n.resolvedLanguage)
    : scope.episodeId ? location.label || loadedLabel || t('research.singleEpisode') : t(`research.scope.${activeScope}`);

  useEffect(() => {
    const controller = new AbortController();
    setLoadedLabel('');
    if (scope.episodeId && !location.label) {
      episodesApi.get(scope.episodeId, { signal: controller.signal })
        .then(response => { if (!controller.signal.aborted) setLoadedLabel(response.data?.title || ''); })
        .catch(() => {});
    }
    return () => controller.abort();
  }, [scope.episodeId, location.label]);

  async function openChooser(event) {
    opener.current = event.currentTarget;
    setQuery('');
    scopeChooser.current?.showModal();
    if (recent !== null) return;
    setSourceError(false);
    try {
      const response = await episodesApi.list({ per_page: 20, has_transcript: true, sort: 'published_desc' });
      const data = response.data;
      setRecent(Array.isArray(data) ? data : data?.episodes || []);
    } catch { setSourceError(true); }
  }

  function newThread() {
    const next = slot === '0' ? '1' : '0';
    try {
      sessionStorage.removeItem(`${storageBase}:${next}`);
      sessionStorage.setItem(storageBase, next);
    } catch { /* no storage */ }
    setSlotOverride({ base: storageBase, slot: next });
  }

  function openCitation(citation) {
    if (citation.doc_type === 'daily' && citation.published) onOpenBriefing({ type: 'day', start: citation.published });
    else if (citation.doc_type === 'briefing') onOpenBriefing({ type: citation.period_type, start: citation.period_start, mode: citation.doc_mode });
    else if (citation.episode_id && citation.start != null) onListen(citation);
    else if (citation.episode_id) onOpenEpisode(citation.episode_id);
  }

  const options = scopeOptions.map(({ id, icon: Icon }) => (
    <button key={id} type="button" className="research-scope-tab" aria-pressed={activeScope === id} onClick={() => {
      if (activeScope !== id) onScope(id === 'all' ? {} : { scope: id });
    }}><Icon size={15} />{t(`research.scope.${id}`)}</button>
  ));

  return <main className="studio-page research-page">
    <header className="studio-topbar research-topbar">
      <div className="studio-view-label research-view-label"><span className="research-mark"><AudioLines size={18} /></span><h1>{t('research.title')}</h1></div>
      <button type="button" className="studio-control research-new" onClick={newThread}><Plus size={17} />{t('qa.newThread')}</button>
    </header>
    <div className="research-source-bar">
      <nav aria-label={t('research.scopeLabel')}>{options}</nav>
      <button type="button" className="studio-control research-source-chooser" onClick={openChooser}><BookOpen size={15} />{t('research.chooseEpisode')}<ChevronDown size={14} /></button>
    </div>
    {activeScope === null && <div className="research-focus-bar">
      <span><span className="studio-index-dot" />{scopeLabel}</span>
      {scope.issue && <button type="button" className="studio-control" onClick={() => onOpenBriefing(scope.issue)}>{t('research.openIssue')}<ArrowUpRight size={14} /></button>}
      {scope.episodeId && <div className="research-focus-actions">
        <EpisodeContext key={scope.episodeId} episodeId={scope.episodeId} />
        <button type="button" className="studio-control" onClick={() => onOpenEpisode(scope.episodeId)}>{t('research.openEpisode')}<ArrowUpRight size={14} /></button>
      </div>}
    </div>}
    <AiChat key={threadKey} workbench storageKey={threadKey} initialPrompt={location.prompt}
      scope={scope} scopeLabel={scopeLabel}
      emptyTitle={t(`research.heading.${scopeKind}`)} emptyHint={t(`research.hint.${scopeKind}`)}
      quickQuestions={presets[scopeKind].map(key => t(key))}
      onCitation={openCitation} onOpenSource={citation => onOpenEpisode(citation.episode_id)}
    />
    <dialog className="studio-dialog research-episode-chooser" ref={scopeChooser} onClose={() => opener.current?.focus()}>
      <header><h2>{t('research.chooseEpisode')}</h2><button type="button" className="studio-control" onClick={() => scopeChooser.current.close()}>{t('dailyReader.close')}</button></header>
      <label className="research-episode-search"><Search size={17} /><input aria-label={t('research.filterEpisodes')} placeholder={t('research.filterEpisodes')} value={query} onChange={e => setQuery(e.target.value)} /></label>
      <p className="research-chooser-hint">{t('research.recentIndexed')}</p>
      <div className="daily-archive-list">
        {recent?.filter(episode => [episode.title, episode.feed_title].some(value => value?.toLowerCase().includes(query.toLowerCase().trim()))).map(episode => (
          <button key={episode.id} type="button" onClick={() => {
            scopeChooser.current.close(); onScope({ episodeId: episode.id, label: episode.title });
          }}><span>{episode.title}<small>{episode.feed_title}</small></span><ArrowUpRight size={15} /></button>
        ))}
        {recent && !recent.some(episode => [episode.title, episode.feed_title].some(value => value?.toLowerCase().includes(query.toLowerCase().trim()))) && <p className="daily-archive-empty">{t('research.noEpisodes')}</p>}
        {!recent && <p className="daily-archive-empty" role="status">{t(sourceError ? 'research.episodesError' : 'dailyReader.loading')}</p>}
      </div>
    </dialog>
  </main>;
}
