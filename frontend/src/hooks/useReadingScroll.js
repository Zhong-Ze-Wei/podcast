import { useCallback, useEffect, useRef } from 'react';

// Safari rate-limits history changes. Flush before a link opens so Back lands on
// the item being read, while long swipes only update history a few times a second.
export default function useReadingScroll(save) {
  const callback = useRef(save);
  callback.current = save;
  const timer = useRef(null);
  const flush = useCallback(() => {
    if (timer.current === null) return;
    clearTimeout(timer.current);
    timer.current = null;
    callback.current();
  }, []);
  useEffect(() => {
    document.addEventListener('click', flush, true);
    window.addEventListener('pagehide', flush);
    return () => {
      document.removeEventListener('click', flush, true);
      window.removeEventListener('pagehide', flush);
      clearTimeout(timer.current);
      timer.current = null;
    };
  }, [flush]);
  return useCallback(() => {
    if (timer.current === null) timer.current = setTimeout(flush, 250);
  }, [flush]);
}
