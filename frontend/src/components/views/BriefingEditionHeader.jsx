import React, { useRef } from 'react';
import { ArrowDown, ArrowRight, ArrowUpRight, CalendarDays, ChevronLeft, ChevronRight, Headphones, MessageSquare, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { formatPeriodLabel } from '../../utils/localization';
import BriefingPeriodTabs from './BriefingPeriodTabs';

const itemsFor = report => (report?.sections || []).flatMap(section => section.items || []);
export const editionTabId = mode => `briefing-section-tab-${mode}`;
export const EDITION_PANEL_ID = 'briefing-edition-panel';

function dateLabel(period, language) {
  return formatPeriodLabel(period, language).replace(/\s+(?:· (?:Monthly|Weekly) report|(?:Monthly|Weekly) report|[周月]报)$/, '');
}

export function BriefingEditionHeader({ type, period, periods, reports, loading, onPeriodType, onPeriod, onAsk, onMaterials, onItem }) {
  const { t, i18n } = useTranslation();
  const archive = useRef(null);
  const monthly = type === 'month';
  const published = periods.filter(edition => edition.published_modes?.length);
  const pending = periods.filter(edition => !edition.published_modes?.length);
  const current = periods.find(edition => edition.is_current);
  const older = published.find(edition => edition.start < period?.start);
  const newer = [...published].reverse().find(edition => edition.start > period?.start);
  const publishedCount = Object.values(reports).filter(Boolean).length;
  const preferredModes = monthly ? ['connections', 'core', 'concepts', 'resources'] : ['core', 'connections', 'concepts', 'resources'];
  const leadMode = preferredModes.find(mode => itemsFor(reports[mode]).some(item => item.title && item.text));
  const [lead, ...index] = itemsFor(reports[leadMode]).filter(item => item.title && item.text && item.id).slice(0, 4);
  const select = edition => { archive.current?.close(); onPeriod(edition.start); };
  const rows = editions => editions.map(edition => <button type="button" key={edition.start} aria-current={edition.start === period?.start ? 'date' : undefined} onClick={() => select(edition)}>
    <span>{dateLabel(edition, i18n.resolvedLanguage)}</span>
    <small>{edition.published_modes?.length ? t('periodReader.sectionCount', { count: edition.published_modes.length }) : edition.is_current ? t('periodReader.current') : t('periodReader.unpublished')}</small>
    <ChevronRight aria-hidden="true" size={16} />
  </button>);

  return <>
    <header className="studio-topbar period-topbar">
      <span className="studio-view-label">{t('ui.aIBriefing')}</span>
      <BriefingPeriodTabs periodType={type} onPeriodType={onPeriodType} />
      <button type="button" className="studio-control" onClick={() => archive.current?.showModal()} disabled={loading || !periods.length}><CalendarDays size={16} />{t('dailyReader.archive')}</button>
    </header>

    <header className="daily-masthead period-masthead">
      <div>
        <p className="studio-kicker"><span className="studio-index-dot" /> {t('periodReader.eyebrow')}</p>
        <h1>{t(monthly ? 'periodReader.monthly' : 'periodReader.weekly')}</h1>
      </div>
      {period && <div className="daily-edition-date period-edition-date">
        <span>{dateLabel(period, i18n.resolvedLanguage)}</span>
        <div className="daily-date-controls">
          <button type="button" className="studio-control studio-icon" aria-label={t('periodReader.older')} disabled={!older || loading} onClick={() => select(older)}><ChevronLeft size={17} /></button>
          <span className="period-date-status">{period.is_current ? t('periodReader.current') : publishedCount ? t('periodReader.published') : t('periodReader.unpublished')}</span>
          <button type="button" className="studio-control studio-icon" aria-label={t('periodReader.newer')} disabled={!newer || loading} onClick={() => select(newer)}><ChevronRight size={17} /></button>
        </div>
      </div>}
    </header>

    {period && <section className="daily-lead period-lead" aria-label={t('periodReader.overview')}>
      <div className="daily-lead-copy">
        <p className="studio-kicker">{t(monthly && leadMode === 'connections' ? 'periodReader.monthSynthesis' : monthly ? 'periodReader.monthFocus' : 'periodReader.weekFocus')}</p>
        <h2>{lead?.title || t(publishedCount ? 'periodReader.browseSections' : 'periodReader.noEdition')}</h2>
        {lead?.text && <p className="period-lead-text">{lead.text}</p>}
        {!publishedCount && <p>{t('periodReader.noEditionDetail')}</p>}
        <div className="daily-lead-actions">
          {lead && <button type="button" className="studio-primary" onClick={() => onItem(leadMode, lead.id)}>{t('periodReader.readLead')}<ArrowDown size={15} /></button>}
          <button type="button" className="studio-control" disabled={!publishedCount} onClick={onAsk}><MessageSquare size={15} />{t('dailyReader.askIssue')}<ArrowUpRight size={13} /></button>
        </div>
      </div>
      <aside className="period-overview">
        {index.length > 0 && <>
          <h3 className="studio-kicker">{t('periodReader.alsoInside')}</h3>
          <ol className="period-index">{index.map((item, i) => <li key={item.id}><button type="button" onClick={() => onItem(leadMode, item.id)}><span>{String(i + 2).padStart(2, '0')}</span><strong>{item.title}</strong><ArrowRight size={15} /></button></li>)}</ol>
        </>}
        <div className="period-overview-tools">
          <button type="button" className="studio-control" onClick={onMaterials}><Headphones size={15} />{t('periodReader.materials')}</button>
          {current && current.start !== period.start && <button type="button" className="studio-control" onClick={() => select(current)}>{t(monthly ? 'periodReader.goCurrentMonth' : 'periodReader.goCurrentWeek')}</button>}
        </div>
      </aside>
    </section>}

    <dialog ref={archive} className="studio-dialog period-archive" aria-labelledby="period-archive-title">
      <header><h2 id="period-archive-title">{t(monthly ? 'periodReader.monthArchive' : 'periodReader.weekArchive')}</h2><button type="button" className="studio-control studio-icon" aria-label={t('periodReader.closeArchive')} onClick={() => archive.current?.close()}><X size={16} /></button></header>
      <div className="period-archive-group"><h3 className="studio-kicker">{t('periodReader.publishedIssues')}</h3>{published.length ? rows(published) : <p>{t('periodReader.noPublished')}</p>}</div>
      {pending.length > 0 && <details className="period-archive-group"><summary className="studio-kicker">{t('periodReader.otherPeriods')} <ChevronRight aria-hidden="true" size={15} /></summary>{rows(pending)}</details>}
    </dialog>
  </>;
}

export function BriefingEditionTabs({ modes, reports, active, onMode }) {
  const { t } = useTranslation();
  const move = (event, index) => {
    const destination = { ArrowRight: (index + 1) % modes.length, ArrowLeft: (index + modes.length - 1) % modes.length, Home: 0, End: modes.length - 1 }[event.key];
    if (destination == null) return;
    event.preventDefault();
    onMode(modes[destination].id);
    event.currentTarget.parentElement.children[destination]?.focus();
  };
  return <div className="period-section-tabs" role="tablist" aria-label={t('ui.fiveContentSections')}>
    {modes.map((mode, index) => <button type="button" key={mode.id} id={editionTabId(mode.id)} role="tab" aria-controls={EDITION_PANEL_ID} aria-selected={active === mode.id} tabIndex={active === mode.id ? 0 : -1}
      onClick={() => onMode(mode.id)} onKeyDown={event => move(event, index)}>
      {mode.name}{reports[mode.id] && <span aria-label={t('periodReader.itemCount', { count: itemsFor(reports[mode.id]).length })}>{itemsFor(reports[mode.id]).length}</span>}
    </button>)}
  </div>;
}
