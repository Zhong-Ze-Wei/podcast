import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  ArrowUpRight, BookOpen, ChevronRight, Headphones, MessageCircle, Newspaper,
  Play, RefreshCw, WifiOff,
} from 'lucide-react';
import { dailyReportsApi } from '../../services/api';
import useReadingScroll from '../../hooks/useReadingScroll';
import useBriefRefresh from '../../hooks/useBriefRefresh';
import { briefDate, digestSections, timeInZone } from '../../utils/mobileBrief';
import { captureReadingPosition, restoreReadingPosition } from '../../utils/readingContext';
import { appPath } from '../../utils/publicPath';

function Source({ item, showDay }) {
  const { t, i18n } = useTranslation();
  return <div className="brief-source">
    <strong>{item.feed || t('ui.podcast')}</strong>
    <time dateTime={item.published}>{showDay ? briefDate(item.published, i18n.resolvedLanguage) : item.time}</time>
    {item.duration > 0 && <span>{t('mobile.minutes', { value: Math.ceil(item.duration / 60) })}</span>}
  </div>;
}

function Excerpt({ item }) {
  const { t } = useTranslation();
  if (!item.excerpt) return null;
  return <p className="brief-excerpt">
    {item.kind === 'transcript' && <span>{t('mobile.excerpt')}</span>}
    {item.kind === 'summary' && <span>{t('mobile.summary')}</span>}
    {item.excerpt}
  </p>;
}

export function DigestList({ items, title, onEpisode, onListen, showDay = false, onRecent }) {
  const { t } = useTranslation();
  if (!items?.length) return null;
  return <section className="digest-list">
    <header><h2>{title}</h2>
      {onRecent && <button type="button" className="text-link" onClick={onRecent}>{t('mobile.all')}<ChevronRight size={16} /></button>}
    </header>
    {items.map(item => <article key={item.episode_id} data-item-id={item.episode_id}>
      <Source item={item} showDay={showDay} />
      <h3><button type="button" onClick={() => onEpisode(item.episode_id)}>{item.title || item.feed}</button></h3>
      <Excerpt item={item} />
      <button type="button" className="listen-circle" aria-label={t('mobile.playNamed', { title: item.title })}
        onClick={() => onListen(item)}><Play size={17} fill="currentColor" /></button>
    </article>)}
  </section>;
}

export function DeliveryNote({ delivery }) {
  const { t } = useTranslation();
  if (!delivery || delivery.state === 'ready') return null;
  return <p className="daily-delivery" role="status">
    {t(`mobile.delivery.${delivery.state}`, { time: timeInZone(delivery.retry_at) })}
  </p>;
}

function Cover({ item, late, previous, onEpisode, onListen, onAsk, onDaily, onRecent }) {
  const { t } = useTranslation();
  const hasPrevious = previous?.archived;
  return <article className="brief-cover" data-item-id={item?.episode_id || 'empty'}>
    <div className="brief-art" aria-hidden="true" />
    <div className="cover-tag">
      <span className="cover-waves" aria-hidden><i /><i /><i /><i /><i /></span>
      {t(item ? (late ? 'mobile.late' : 'mobile.latest') : 'mobile.today')}
    </div>
    <div className="cover-body">
      {item ? <>
        <Source item={item} showDay={late} />
        <h2><button type="button" onClick={() => onEpisode(item.episode_id)}>{item.title || item.feed}</button></h2>
        <Excerpt item={item} />
        <div className="cover-actions">
          <button type="button" className="cover-play" onClick={() => onListen(item)}>
            <Play size={16} fill="currentColor" />{t('mobile.play')}
          </button>
          <button type="button" onClick={() => onAsk({ episodeId: item.episode_id, label: item.title })}>
            <MessageCircle size={17} />{t('mobile.ask')}
          </button>
        </div>
      </> : <>
        <h2>{t('mobile.quiet')}</h2>
        <p className="brief-excerpt">{t('mobile.quietNote')}</p>
        <div className="cover-actions">
          <button type="button" className="cover-play" onClick={() => hasPrevious ? onDaily(previous.date) : onRecent()}>
            {hasPrevious ? <BookOpen size={18} /> : <Headphones size={18} />}
            {t(hasPrevious ? 'mobile.readYesterday' : 'mobile.all')}
          </button>
        </div>
      </>}
    </div>
  </article>;
}

function Yesterday({ previous, onDaily }) {
  const { t } = useTranslation();
  if (!previous) return null;
  return <button className="yesterday-link" type="button" onClick={() => onDaily(previous.date)}>
    <span className="paper-icon"><Newspaper size={21} /></span>
    <span><strong>{t('mobile.yesterday')}<time dateTime={previous.date}>{previous.date.slice(5).replace('-', '/')}</time></strong>
      <span>{previous.headline || t(`mobile.delivery.${previous.state}`, { time: timeInZone(previous.retry_at) })}</span>
    </span>
    <ChevronRight size={18} />
  </button>;
}

export default function TodayView({ owner, revision, onListen, onEpisode, onDaily, onRecent, onAsk }) {
  const { t, i18n } = useTranslation();
  const [tick, refresh] = useBriefRefresh();
  const [live, setLive] = useState(null);
  const [failed, setFailed] = useState(false);
  const [loading, setLoading] = useState(true);
  const scroll = useRef(null);
  const restore = useRef(window.history.state?.today);
  const pendingPosition = useRef(null);
  const currentDay = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    dailyReportsApi.live(controller.signal).then(({ data }) => {
      if (controller.signal.aborted) return;
      const container = scroll.current;
      pendingPosition.current = currentDay.current !== data.date
        ? { top: 0 }
        : container?.scrollTop > 40 ? captureReadingPosition(container) : null;
      currentDay.current = data.date;
      setLive(data);
      setFailed(false);
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [revision, tick]);

  useLayoutEffect(() => {
    if (!live) return;
    const saved = restore.current;
    restore.current = null;
    if (saved?.owner === owner && saved.date === live.date) restoreReadingPosition(scroll.current, saved.position);
    else if (pendingPosition.current) restoreReadingPosition(scroll.current, pendingPosition.current);
    pendingPosition.current = null;
  }, [live, owner]);

  function remember() {
    if (!live || appPath(location.pathname) !== '/today') return;
    const today = { owner, date: live.date, position: captureReadingPosition(scroll.current) };
    window.history.replaceState({ ...window.history.state, today }, '', location.href);
  }

  const onScroll = useReadingScroll(remember);
  const { cover, items, late, arrivals } = digestSections(live || {});
  return <main className="today-page custom-scrollbar" ref={scroll} data-page-scroll onScroll={onScroll}>
    <div className="today-frame">
      <header className="today-title">
        <div>
          <h1>{t('mobile.today')}</h1>
          {live && <p><time dateTime={live.date}>{briefDate(live.date, i18n.resolvedLanguage, true)}</time>
            <span>{t('mobile.count', { value: live.episode_count })}</span></p>}
        </div>
        <button type="button" className="refresh-brief" aria-label={t('mobile.reload')} disabled={loading} onClick={refresh}>
          {live && <span>{failed ? t('mobile.stale') : t('mobile.synced', { time: timeInZone(live.as_of) })}</span>}
          <RefreshCw size={16} className={loading ? 'br-spinning' : ''} />
        </button>
      </header>
      {failed && <div className="brief-error" role="alert">
        <WifiOff size={20} /><p>{t(live ? 'mobile.offline' : 'mobile.unavailable')}</p>
        <button type="button" onClick={refresh}>{t('ui.retry')}</button>
      </div>}
      {!live && !failed && <div className="brief-loading" role="status">{t('dailyReader.loading')}</div>}
      {live && <>
        {!live.refresh_enabled && <p className="daily-delivery">{t('mobile.refreshOff')}</p>}
        <div className="today-layout">
          <div className="today-focus">
            <Cover item={cover} late={late} previous={live.previous} onListen={onListen} onEpisode={onEpisode}
              onDaily={onDaily} onRecent={onRecent} onAsk={onAsk} />
            <Yesterday previous={live.previous} onDaily={onDaily} />
            <p className="daily-timing">{t('mobile.timing')}</p>
          </div>
          <div className="today-stream">
            <DigestList items={items} title={t('mobile.also')} onEpisode={onEpisode} onListen={onListen} onRecent={onRecent} />
            {live.episode_count > live.items.length && <p className="daily-timing">{t('mobile.limited', { count: live.items.length })}</p>}
            <DigestList items={arrivals} title={t('mobile.arrivals')} onEpisode={onEpisode} onListen={onListen} showDay />
            {!items.length && <button type="button" className="text-link recent-link" onClick={onRecent}>{t('mobile.all')}<ArrowUpRight size={16} /></button>}
          </div>
        </div>
      </>}
    </div>
  </main>;
}
