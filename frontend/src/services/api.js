// -*- coding: utf-8 -*-
/**
 * API Service
 *
 * 与后端通信的服务层
 */
import axios from 'axios';
import { publicPath, resolveMediaPaths } from '../utils/publicPath';

const API_BASE = publicPath('/api');

const api = axios.create({
  baseURL: API_BASE,
  headers: {
    'Content-Type': 'application/json'
  }
});

export const TOKEN_KEY = 'podcast_auth_token';

export const getAuthToken = () => localStorage.getItem(TOKEN_KEY);

export const setAuthToken = (token) => {
  if (token) {
    localStorage.setItem(TOKEN_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_KEY);
  }
};

api.interceptors.request.use(config => {
  const token = getAuthToken();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

// 响应拦截器
api.interceptors.response.use(
  response => response.config.responseType === 'blob' ? response.data : resolveMediaPaths(response.data),
  error => {
    const status = error.response?.status;
    const data = error.response?.data || {};
    const url = error.config?.url || '';

    // 404是预期情况（资源尚未创建），使用普通日志
    if (status === 404) {
      // 根据URL判断是什么资源
      let resourceType = 'Resource';
      if (url.includes('/transcripts/')) {
        resourceType = 'Transcript';
      } else if (url.includes('/summaries/')) {
        resourceType = 'Summary';
      }
      console.info(`${resourceType} not yet available (will be created when generated)`);
    } else if (status === 401) {
      // A late request from an earlier session must never sign out a newer one.
      const current = getAuthToken();
      const sent = error.config?.headers?.Authorization;
      if (current ? sent === `Bearer ${current}` : !sent) {
        setAuthToken(null);
        if (!url.startsWith('/auth/')) window.dispatchEvent(new Event('podcast:session-expired'));
      }
      return Promise.reject({ ...data, httpStatus: status });
    } else {
      console.error('API Error:', data.message || data);
    }
    return Promise.reject(data);
  }
);

// Feeds API
export const feedsApi = {
  list: (params = {}) => api.get('/feeds', { params }),
  get: (id) => api.get(`/feeds/${id}`),
  create: (data) => api.post('/feeds', data),
  update: (id, data) => api.put(`/feeds/${id}`, data),
  delete: (id) => api.delete(`/feeds/${id}`),
  refresh: (id) => api.post(`/feeds/${id}/refresh`),
  favorite: (id, favorite) => api.post(`/feeds/${id}/favorite`, { favorite }),
  getEpisodes: (id, params = {}) => api.get(`/feeds/${id}/episodes`, { params }),
  recordView: (id, latestEpisodeId) => api.post(`/feeds/${id}/view`, { latest_episode_id: latestEpisodeId })
};

// Auth API
export const briefingLabApi = {
  snapshot: () => api.get('/briefing-lab'),
  run: (options) => api.post('/briefing-lab/run', options),
  task: (id) => api.get(`/briefing-lab/tasks/${id}`),
  source: (id) => api.get(`/briefing-lab/sources/${id}`)
};

export const briefingReportsApi = {
  modes: (params = {}) => api.get('/briefing-reports/modes', { params }),
  generateModes: (options) => api.post('/briefing-reports/modes/generate', options),
  preferences: () => api.get('/briefing-reports/preferences'),
  savePreferences: (options) => api.put('/briefing-reports/preferences', options),
  favorites: (params = {}) => api.get('/briefing-reports/favorites', { params }),
  favorite: (itemId, reportId) => api.put(`/briefing-reports/favorites/${encodeURIComponent(itemId)}`, { report_id: reportId }),
  unfavorite: (itemId) => api.delete(`/briefing-reports/favorites/${encodeURIComponent(itemId)}`),
  importFavorites: (ids) => api.post('/briefing-reports/favorites/import', { ids }),
  source: (sourceId) => api.get(`/briefing-reports/sources/${sourceId}`),
  edition: () => api.get('/briefing-reports/edition'),
  generateEdition: (options) => api.post('/briefing-reports/edition/generate', options),
  reading: (sourceId) => api.get(`/briefing-reports/reading/${sourceId}`),
  generateReading: (sourceId, options) => api.post(`/briefing-reports/reading/${sourceId}/generate`, options),
  // 原文依据（逐字英文引文）按需中译，后端按引文哈希缓存
  translateEvidence: (sourceId, quotes) => api.post(`/briefing-reports/reading/${sourceId}/translate-evidence`, { quotes }),
  transcriptQueue: () => api.get('/briefing-reports/transcript-queue'),
  setTranscriptQueueInterval: (minutes) => api.put('/briefing-reports/transcript-queue', { interval_minutes: minutes }),
  clearTranscriptQueue: () => api.delete('/briefing-reports/transcript-queue'),
  snapshot: () => api.get('/briefing-reports'),
  generate: (options) => api.post('/briefing-reports/generate', options),
  task: (id) => api.get(`/briefing-reports/tasks/${id}`),
  html: (id, pages = 'all', style = 'legacy', density = 'comfortable') => api.get(`/briefing-reports/reports/${id}/html`, {
    params: { pages, style, density }, responseType: 'text'
  }),
  pdf: (id, pages = 'all', style = 'legacy', density = 'comfortable') => api.get(`/briefing-reports/reports/${id}/pdf`, {
    params: { pages, style, density }, responseType: 'blob'
  })
};

export const authApi = {
  register: (data) => api.post('/auth/register', data),
  login: (data) => api.post('/auth/login', data),
  me: signal => api.get('/auth/me', { signal, timeout: 12000 })
};

// Admin API
export const adminApi = {
  users: () => api.get('/admin/users'),
  updateUser: (id, data) => api.patch(`/admin/users/${id}`, data),
  tasks: () => api.get('/admin/tasks'),
  health: () => api.get('/admin/health')
};

// Episodes API
export const episodesApi = {
  libraryRevision: (signal) => api.get('/episodes/library-revision', { signal }),
  list: (params = {}) => api.get('/episodes', { params }),
  get: (id, config) => api.get(`/episodes/${id}`, config),
  update: (id, data) => api.put(`/episodes/${id}`, data),
  star: (id, starred) => api.post(`/episodes/${id}/star`, { starred }),
  read: (id, isRead) => api.post(`/episodes/${id}/read`, { is_read: isRead }),
  download: (id) => api.post(`/episodes/${id}/download`),
  // <audio> 标签带不了 Authorization 头，流地址经 query 参数携带令牌
  getStreamUrl: (id) => `${API_BASE}/episodes/${id}/stream?token=${getAuthToken()}`
};

// Transcripts API
export const transcriptsApi = {
  transcribeVideo: (episodeId) => api.post(`/transcripts/${episodeId}/fetch-video-audio`),
  get: (episodeId) => api.get(`/transcripts/${episodeId}`),
  create: (episodeId, options = {}) => api.post(`/transcripts/${episodeId}`, options),
  delete: (episodeId) => api.delete(`/transcripts/${episodeId}`),
  fetch: (episodeId) => api.post(`/transcripts/${episodeId}/fetch`),
  checkExternal: (episodeId) => api.get(`/transcripts/${episodeId}/check-external`),
  // 批量补齐文稿：默认整库挑缺稿且可下载的单集；传 episode_ids 则只处理指定范围（周报本期）
  batch: (options = {}) => api.post('/transcripts/batch', options),
  batchStatus: (episodeIds = []) => api.get('/transcripts/batch/status', {
    params: { episode_ids: episodeIds.join(',') }
  })
};

// Summaries API
export const summariesApi = {
  get: (episodeId, params = {}) => api.get(`/summaries/${episodeId}`, { params }),
  create: (episodeId, options = {}) => api.post(`/summaries/${episodeId}`, options)
};

// Prompt Templates API
export const promptTemplatesApi = {
  list: (includeSystem = true) =>
    api.get('/prompt-templates', { params: { include_system: includeSystem } }),
  get: (idOrName) => api.get(`/prompt-templates/${idOrName}`),
  update: (id, data) => api.put(`/prompt-templates/${id}`, data),
  duplicate: (id, newName, newDisplayName) =>
    api.post(`/prompt-templates/${id}/duplicate`, { name: newName, display_name: newDisplayName }),
  delete: (id) => api.delete(`/prompt-templates/${id}`),
  init: () => api.post('/prompt-templates/init')
};

// Tasks API
export const tasksApi = {
  list: (params = {}) => api.get('/tasks', { params }),
  get: (id) => api.get(`/tasks/${id}`),
  cancel: (id) => api.post(`/tasks/${id}/cancel`)
};

// Settings API
export const settingsApi = {
  getAsrWorker: () => api.get('/asr-worker/status'),
  getLlmConfigs: () => api.get('/settings/llm'),
  saveLlmConfigs: (data) => api.put('/settings/llm', data),
  testLlmConnection: (config) => api.post('/settings/llm/test', config),
  fetchProviderModels: (providerId) => api.post('/settings/llm/fetch-models', { provider_id: providerId }),
  // 探测本机 magpie 网关，可用时返回接入参数与模型列表
  detectMagpie: () => api.get('/settings/llm/magpie'),
  getAiAnalysis: () => api.get('/settings/ai-analysis'),
  // 订阅更新节奏：所有间隔统一在这里调节，保存后后端即时生效
  getRefreshSettings: () => api.get('/settings/refresh'),
  saveRefreshSettings: (data) => api.put('/settings/refresh', data),
  getBilibiliStatus: () => api.get('/settings/bilibili-status'),
  // 在线更新 B站登录态：立即生效并持久化 .env，返回实时验证结果
  updateBilibiliSessdata: (sessdata) => api.put('/settings/bilibili-sessdata', { sessdata }),
  setAiAnalysis: (enabled) => api.put('/settings/ai-analysis', { enabled }),
  // 说话人真名解析：local_spk 转录后自动把 [SpeakerN] 换成真名
  getSpeakerResolution: () => api.get('/settings/speaker-resolution'),
  saveSpeakerResolution: (data) => api.put('/settings/speaker-resolution', data),
  testSpeakerResolution: () => api.post('/settings/speaker-resolution/test'),
  // 音频缓存：占用统计 / 上限设置 / 立即清理
  getAudioCache: () => api.get('/settings/audio-cache'),
  saveAudioCache: (data) => api.put('/settings/audio-cache', data),
  enforceAudioCache: () => api.post('/settings/audio-cache/enforce'),
  // 批量转录：挑无转录且可下载的单集提交本地 ASR
  batchTranscribe: (data) => api.post('/transcripts/batch', data),
};

// Insights API (AI Briefing) —— strategy: summary | transcript | metadata；days: 时间窗口(1-30)
export const insightsApi = {
  getBriefing: (strategy, days) => api.get('/insights/briefing', {
    params: { ...(strategy && { strategy }), ...(days && { days }) },
  }),
  regenerateBriefing: (strategy, days) => api.post('/insights/briefing', null, {
    params: { ...(strategy && { strategy }), ...(days && { days }) },
  }),
  windowCount: (days) => api.get('/insights/briefing/count', { params: { days } }),
  exportPdf: async (strategy, days) => {
    // 经 axios 携带登录令牌取 PDF blob 再触发保存（<a> 直链不带 Authorization 会被 401 拒绝）
    const resp = await api.get('/insights/briefing/export', {
      responseType: 'blob',
      params: { ...(strategy && { strategy }), ...(days && { days }) },
    });
    const blob = resp instanceof Blob ? resp : new Blob([resp], { type: 'application/pdf' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    const tags = [strategy && strategy !== 'summary' ? strategy : '', days && Number(days) !== 7 ? `${days}d` : ''].filter(Boolean);
    link.href = url;
    link.download = `podcast-briefing${tags.length ? '-' + tags.join('-') : ''}.pdf`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  }
};

export const dailyReportsApi = {
  live: signal => api.get('/daily-reports/live', { signal, timeout: 20_000 }),
  get: (date, force = false, signal) => force
    ? api.post('/daily-reports/generate', { date }, { signal, timeout: 180000 })
    : api.get('/daily-reports', { params: { digest: 1, ...(date && { date }) }, signal, timeout: 20_000 }),
  archive: signal => api.get('/daily-reports/archive', { params: { digest: 1 }, signal, timeout: 20_000 }),
  pdf: (date, lang, signal) => api.get('/daily-reports/pdf', { params: { date, lang }, responseType: 'blob', timeout: 60_000, signal }),
};

// 录音文稿检索 / 问答
export const searchApi = {
  status: () => api.get('/search/status'),
  transcripts: (q, limit = 20) => api.get('/search/transcripts', { params: { q, limit } }),
  ask: (question, limit = 8, history = [], scope = {}, signal) => api.post('/search/ask', {
    question, limit, history,
    ...(scope.episodeId ? { episode_id: scope.episodeId } : {}),
    ...(scope.scope ? { scope: scope.scope } : {}),
    ...(scope.issue ? { issue: scope.issue } : {}),
  }, { signal }),
  // 单集问答上下文：主人翁人物卡 + 要点摘要（后端带缓存）
  episodeContext: (episodeId, refresh = false) => api.get(`/search/episode-context/${episodeId}`, { params: refresh ? { refresh: 1 } : {} }),
  // SSE 流式问答：onEvent(kind, data)，kind ∈ sources/delta/error/done；scope: { episodeId, scope: 'briefing' }
  askStream: async (question, { limit = 8, history = [], onEvent, signal, ...scope } = {}) => {
    const headers = { 'Content-Type': 'application/json' };
    const token = getAuthToken();
    if (token) headers.Authorization = `Bearer ${token}`;
    const response = await fetch(`${API_BASE}/search/ask/stream`, {
      method: 'POST', headers, signal,
      body: JSON.stringify({
        question, limit, history,
        ...(scope.episodeId ? { episode_id: scope.episodeId } : {}),
        ...(scope.scope ? { scope: scope.scope } : {}),
        ...(scope.issue ? { issue: scope.issue } : {}),
      }),
    });
    if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let completed = false;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let sep;
      while ((sep = buffer.indexOf('\n\n')) >= 0) {
        const block = buffer.slice(0, sep);
        buffer = buffer.slice(sep + 2);
        let kind = 'message';
        let data = '';
        for (const line of block.split('\n')) {
          if (line.startsWith('event: ')) kind = line.slice(7).trim();
          else if (line.startsWith('data: ')) data = line.slice(6);
        }
        if (kind === 'done') completed = true;
        try { onEvent(kind, data ? JSON.parse(data) : {}); } catch { /* 忽略坏块 */ }
      }
    }
    if (!completed) throw new Error('回答连接提前结束');
  },
};

export default api;
