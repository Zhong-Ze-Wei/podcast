export const PHONE_LAYOUT = '(max-width: 767px), (pointer: coarse) and (orientation: landscape) and (max-height: 500px)';

export function phoneLanding(path, phone, installed) {
  return path === '/' && (phone || installed);
}

export function dayContext(selected, owner, scroll, readingDate) {
  return {
    owner, periodType: 'day', periodStart: selected || null, readingDate,
    mode: 'core', readingSource: null, reportScrollTop: 0, scroll,
  };
}

export function digestSections({ items = [], arrivals = [] }) {
  const late = !items.length && Boolean(arrivals.length);
  return {
    cover: items[0] || arrivals[0], late,
    items: items.slice(1), arrivals: late ? arrivals.slice(1) : arrivals,
  };
}

export function timeInZone(iso) {
  if (!iso) return '';
  return new Intl.DateTimeFormat('en-GB', {
    hourCycle: 'h23', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Hong_Kong',
  }).format(new Date(iso));
}

export function briefDate(day, language, weekday = false) {
  if (!day) return '';
  return new Intl.DateTimeFormat(language, {
    timeZone: 'UTC', month: 'short', day: 'numeric', ...(weekday && { weekday: 'short' }),
  }).format(new Date(day.slice(0, 10) + 'T00:00:00Z'));
}
