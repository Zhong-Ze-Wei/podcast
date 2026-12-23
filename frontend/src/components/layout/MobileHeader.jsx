import React from 'react';
import { useTranslation } from 'react-i18next';
import { Activity, ArrowLeft, AudioLines, Headphones, Library, Menu, MessagesSquare, Newspaper, Radio } from 'lucide-react';
import { useTasks } from '../tasks/TasksContext';
import InstallApp from './InstallApp';

export function Brand() {
  return <span className="pod-brand"><AudioLines size={26} strokeWidth={2.6} aria-hidden />PodMaster</span>;
}

export default function MobileHeader({ back, onOpenMenu, onOpenTasks }) {
  const { t } = useTranslation();
  const { activeTasks } = useTasks();
  return <header className="mobile-app-header md:hidden">
    {back && <button type="button" aria-label={t('mobile.back')} onClick={back}><ArrowLeft size={21} /></button>}
    <Brand />
    {!back && <InstallApp />}
    <button type="button" aria-label={t('ui.openTasks')} onClick={onOpenTasks}><Activity size={20} />{activeTasks.length > 0 && <small>{activeTasks.length}</small>}</button>
    <button type="button" aria-label={t('ui.openMainMenu')} onClick={onOpenMenu}><Menu size={22} /></button>
  </header>;
}

const destinations = [
  ['today', Radio], ['briefing', Newspaper], ['recent', Headphones], ['list', Library], ['qa', MessagesSquare],
];

export function MobileDock({ view, onNavigate }) {
  const { t } = useTranslation();
  return <nav className="phone-dock" aria-label={t('mobile.navigation')}>
    {destinations.map(([key, Icon]) => {
      const selected = view === key || (key === 'list' && view === 'feedDetail') ||
        (key === 'briefing' && view.startsWith('briefing'));
      return <button type="button" key={key} aria-current={selected ? 'page' : undefined} onClick={() => onNavigate(key)}>
        <Icon aria-hidden size={22} strokeWidth={selected ? 2.25 : 1.8} />
        <span>{t(`mobile.tabs.${key}`)}</span>
      </button>;
    })}
  </nav>;
}
