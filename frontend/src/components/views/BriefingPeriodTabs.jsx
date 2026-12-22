import React from 'react';
import { useTranslation } from 'react-i18next';

const PERIODS = [['day', 'daily'], ['week', 'weekly'], ['month', 'monthly']];

export default function BriefingPeriodTabs({ periodType, onPeriodType, className = 'studio-periods' }) {
  const { t } = useTranslation();
  return <nav className={className} aria-label={t('ui.reportPeriod')}>
    {PERIODS.map(([type, label]) => <button type="button" key={type} className={type === periodType ? 'is-active' : ''} aria-current={type === periodType ? 'page' : undefined} onClick={() => type !== periodType && onPeriodType(type)}>{t(`ui.${label}`)}</button>)}
  </nav>;
}
