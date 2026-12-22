const base = (import.meta.env?.BASE_URL || '/').replace(/\/$/, '');

export function publicPath(path, prefix = base) {
  if (!path?.startsWith('/') || path.startsWith('//') || !prefix) return path;
  if (path === prefix || path.startsWith(`${prefix}/`) || path.startsWith(`${prefix}?`)) return path;
  return `${prefix}${path}`;
}

export function appPath(path, prefix = base) {
  return prefix && (path === prefix || path.startsWith(`${prefix}/`)) ? path.slice(prefix.length) || '/' : path;
}

export function resolveMediaPaths(value) {
  if (typeof value === 'string') return value.startsWith('/api/') ? publicPath(value) : value;
  if (Array.isArray(value)) return value.map(resolveMediaPaths);
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, resolveMediaPaths(item)]));
  return value;
}
