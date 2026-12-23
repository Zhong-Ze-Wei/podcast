import { useCallback, useEffect, useState } from 'react';

// Library revisions alone don't change at midnight or when a report lease expires.
// A visible reader revalidates without writing or triggering the AI editor.
export default function useBriefRefresh() {
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick(value => value + 1), []);
  useEffect(() => {
    let timer;
    const resume = () => {
      clearTimeout(timer);
      if (!document.hidden) {
        refresh();
        timer = setTimeout(resume, 60_000);
      }
    };
    if (!document.hidden) timer = setTimeout(resume, 60_000);
    document.addEventListener('visibilitychange', resume);
    window.addEventListener('online', resume);
    window.addEventListener('pageshow', resume);
    return () => {
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', resume);
      window.removeEventListener('online', resume);
      window.removeEventListener('pageshow', resume);
    };
  }, [refresh]);
  return [tick, refresh];
}
