export function readResearchScope(search) {
  const q = new URLSearchParams(search);
  const episodeId = q.get('episode');
  if (/^[a-zA-Z0-9_-]{1,80}$/.test(episodeId || '')) return { episodeId };
  const scope = q.get('scope');
  if (!['daily', 'briefing'].includes(scope)) return {};
  const start = q.get('date');
  const valid = /^\d{4}-\d{2}-\d{2}$/.test(start || '') && Number.isFinite(Date.parse(start)) && new Date(start).toISOString().slice(0, 10) === start;
  const type = scope === 'daily' ? 'day' : q.get('period');
  return valid && ['day', 'week', 'month'].includes(type) && (scope !== 'briefing' || type !== 'day')
    ? { scope, issue: { start, type } }
    : { scope };
}

export function researchPath({ scope, episodeId, date, periodType, periodStart, issue } = {}) {
  const params = new URLSearchParams();
  if (episodeId) params.set('episode', episodeId);
  else if (scope) {
    params.set('scope', scope);
    if (date || periodStart || issue?.start) params.set('date', date || periodStart || issue.start);
    if (periodType || issue?.type) params.set('period', periodType || issue.type);
  }
  const query = params.toString();
  return '/qa' + (query ? '?' + query : '');
}
