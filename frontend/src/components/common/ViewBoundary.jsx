import React, { Suspense } from 'react';
import { useTranslation } from 'react-i18next';

export function LoadMessage({ retry, overlay }) {
  const { t } = useTranslation();
  return <div className={`load-message${overlay ? ' overlay' : ''}`} role={retry ? 'alert' : 'status'}>
    <p>{t(retry ? 'mobile.unavailable' : 'common.loading')}</p>
    {retry && <button type="button" onClick={retry}>{t('ui.retry')}</button>}
  </div>;
}

// Dynamic imports may fail on a weak connection or during a version switch.
// React caches a rejected import. A deliberate reload reopens this exact URL.
export default class ViewBoundary extends React.Component {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    const { children, overlay } = this.props;
    if (this.state.failed) return <LoadMessage overlay={overlay} retry={() => window.location.reload()} />;
    return <Suspense fallback={<LoadMessage overlay={overlay} />}>{children}</Suspense>;
  }
}
