import { localizeUiMessage } from './utils/localization';
// -*- coding: utf-8 -*-
import React, { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { Plus, RefreshCw } from 'lucide-react';
import { authApi, feedsApi, episodesApi, tasksApi, setAuthToken, getAuthToken, TOKEN_KEY } from './services/api';
import {
  AUTO_REFRESH_KEY,
  TASK_POLL_KEY,
  TASK_HISTORY_WINDOW_KEY,
  TASK_PANEL_DEFAULT_OPEN_KEY
} from './components/views/settings/AppSettingsPanel';
// Layout components
import Sidebar from './components/layout/Sidebar';
import MobileHeader, { MobileDock } from './components/layout/MobileHeader';
import TodayView from './components/views/TodayView';
import { PHONE_LAYOUT, phoneLanding } from './utils/mobileBrief';
import ViewBoundary, { LoadMessage } from './components/common/ViewBoundary';
import RecentUpdatesView from './components/views/RecentUpdatesView';
import { getEmbeddedPlaybackUrl, getExternalPlaybackUrl, getPlaybackPosition } from './utils/briefingPlayback';
import { readResearchScope, researchPath } from "./utils/researchRoute";
import { parseAppPath } from './utils/appRoutes';
import { publicPath, appPath } from './utils/publicPath';
import { readBriefingRoute, briefingPath, settingsReturnContext, mergeBriefingNavigation } from './utils/readingContext';
import { createFeedRefreshAction } from './utils/taskActions';
import AuthView from './components/views/AuthView';
// Card components
import AddFeedDialog from './components/layout/AddFeedDialog';
import FeedCard from './components/cards/FeedCard';
// Common components
import LanguageSwitcher from './components/common/LanguageSwitcher';
import ViewToolbar from './components/common/ViewToolbar';
import { ListPagination } from './components/common/ListControls';
import usePaginatedList from './hooks/usePaginatedList';
// Player components
import PlayerBar from './components/player/PlayerBar';
// Task components
import TaskPanel from './components/tasks/TaskPanel';
import { TasksProvider } from './components/tasks/TasksContext';

const EpisodeDetailView = React.lazy(() => import('./components/views/EpisodeDetailView'));
const BriefingReportsView = React.lazy(() => import('./components/views/BriefingReportsView'));
const SettingsView = React.lazy(() => import('./components/views/SettingsView'));
const QaView = React.lazy(() => import('./components/views/QaView'));
const FeedDetailView = React.lazy(() => import('./components/views/FeedDetailView'));
const WorkspaceView = React.lazy(() => import('./components/views/WorkspaceView'));
const FavoritesView = React.lazy(() => import('./components/views/FavoritesView'));

// 旧的 section 名兼容：设置标签重排后链接与书签仍然可用
const SETTINGS_SECTION_ALIASES = {
  app: 'general',
  llm: 'ai',
  templates: 'ai',
  users: 'account',
};

function normalizeSettingsSection(section) {
  if (!section) return 'general';
  return SETTINGS_SECTION_ALIASES[section] || section;
}

const SIMPLE_VIEW_PATHS = {
  today: '/today',
  list: '/episodes',
  workspace: '/workspace',
  favorites: '/favorites',
  recent: '/recent',
  settings: '/settings',
  briefing: '/briefing',
  qa: '/qa',
  daily: '/daily',
  briefingSaved: '/briefing/saved',
  briefingSettings: '/briefing/settings'
};


function episodePath(id) {
  return `/episodes/${id}`;
}

function feedPath(id) {
  return `/feeds/${id}`;
}

export default function App() {
  // Remount all readers and the player at an account boundary. Old requests
  // can only settle against the unmounted session, never the next account.
  const [session, setSession] = useState({ id: 0, signedOut: false });
  useEffect(() => {
    const reset = () => {
      const signedOut = !getAuthToken();
      window.history.replaceState({ appRoute: true }, '', publicPath('/'));
      setSession(old => ({ id: old.id + 1, signedOut }));
    };
    const storage = event => {
      if (event.storageArea !== localStorage || (event.key !== TOKEN_KEY && event.key !== null)) return;
      reset();
    };
    window.addEventListener('storage', storage);
    window.addEventListener('podcast:session-expired', reset);
    return () => {
      window.removeEventListener('storage', storage);
      window.removeEventListener('podcast:session-expired', reset);
    };
  }, []);
  return <AppSession key={session.id} signedOut={session.signedOut} />;
}

function AppSession({ signedOut }) {
  const { t } = useTranslation();
  const [view, setView] = useState('workspace'); // list | feedDetail | detail | workspace
  const [previousView, setPreviousView] = useState('workspace'); // 记录进入详情页之前的视图，用于返回
  const [viewMode, setViewMode] = useState('traditional');
  const [briefingNavigation, setBriefingNavigation] = useState(null);
  const [researchLocation, setResearchLocation] = useState(() => ({ scope: readResearchScope(window.location.search) }));
  const briefingContextRef = useRef({ periodType: 'week', periodStart: null, mode: 'core', selectedTag: '', showAll: false, readingSource: null, scroll: { top: 0 } });
  const [returnContext, setReturnContext] = useState(null);
  const [settingsTab, setSettingsTab] = useState('general');
  const [briefingState, setBriefingState] = useState({ periodType: 'week', mode: 'core' });
  const [addOpen, setAddOpen] = useState(false);
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false); // 'traditional' | 'ai-briefing'
  const [activeFeed, setActiveFeed] = useState(null);
  const [selectedFeed, setSelectedFeed] = useState(null); // 用于FeedDetailView
  const [selectedEpisode, setSelectedEpisode] = useState(null);
  const [episodeTab, setEpisodeTab] = useState('transcript');
  const [episodeOpenVersion, setEpisodeOpenVersion] = useState(0);
  const [currentPlaying, setCurrentPlaying] = useState(null);
  const [embeddedPlayback, setEmbeddedPlayback] = useState(null);
  const audioRequest = useRef(null);
  const pendingListen = useRef(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [authLoading, setAuthLoading] = useState(!signedOut);
  const [currentUser, setCurrentUser] = useState(null);
  const [episodeViewMode, setEpisodeViewMode] = useState(() => window.matchMedia(PHONE_LAYOUT).matches ? 'list' : 'grid');
  const audioRef = useRef(null);
  const pendingPlaybackRef = useRef(null);
  const reportPlaybackRef = useRef(null);
  const [playbackNotice, setPlaybackNotice] = useState(null);
  const [actionNotice, setActionNotice] = useState(null);
  const [queuedTask, setQueuedTask] = useState(null);
  const [taskOpenRequest, setTaskOpenRequest] = useState(0);
  const currentUserIdRef = useRef(currentUser?.id);
  currentUserIdRef.current = currentUser?.id;
  // YouTube 视频剧集没有直链音频，走后端在线流代理；其余优先本地文件、其次原始地址
  const getPlayableAudioUrl = (episode) => {
    if (episode?.local_audio_url) return episode.local_audio_url;
    if (episode?.audio_type?.startsWith('video/youtube')) {
      return episodesApi.getStreamUrl(episode.id);
    }
    if (episode?.audio_type?.startsWith('video/bilibili')) return '';
    return episode?.audio_url || '';
  };
  const lastSavedPositionRef = useRef(0); // 上次保存的位置，避免频繁保存
  const hasInAppNavigationRef = useRef(false);
  const latestViewRef = useRef(view);

  useEffect(() => {
    latestViewRef.current = view;
  }, [view]);

  // 保存播放位置到后端
  const savePlayPosition = async (episodeId, position) => {
    if (!episodeId || position === undefined) return;
    // 只在位置变化超过5秒时保存
    if (Math.abs(position - lastSavedPositionRef.current) < 5) return;
    try {
      await episodesApi.update(episodeId, { play_position: Math.floor(position) });
      lastSavedPositionRef.current = position;
    } catch (err) {
      console.error('Failed to save play position:', err);
    }
  };

  // 定期保存播放位置 (每30秒)
  useEffect(() => {
    if (!currentPlaying || !isPlaying) return;
    const interval = setInterval(() => {
      if (audioRef.current && currentPlaying) {
        savePlayPosition(currentPlaying.id, audioRef.current.currentTime);
      }
    }, 30000);
    return () => clearInterval(interval);
  }, [currentPlaying, isPlaying]);

  const feedList = usePaginatedList(feedsApi.list, { enabled: !authLoading && Boolean(currentUser), scope: currentUser?.id });
  const feeds = feedList.data;
  const loading = feedList.loading;
  const loadData = useCallback(() => {
    feedList.reload();
    setRefreshVersion(version => version + 1);
  }, [feedList.reload]);

  const [dailyRevision, setDailyRevision] = useState('');
  const selectedContent = useRef({});
  selectedContent.current = { episodeId: selectedEpisode?.id, feedId: selectedFeed?.id };
  useEffect(() => {
    if (!currentUser?.id) return;
    const controller = new AbortController();
    let previous;
    let inFlight = false;
    async function check() {
      if (document.hidden || inFlight || controller.signal.aborted) return;
      inFlight = true;
      try {
        const { data } = await episodesApi.libraryRevision(controller.signal);
        if (controller.signal.aborted || !data) return;
        setDailyRevision(JSON.stringify(data.daily_reports));
        const revision = JSON.stringify([data.episodes, data.feeds, data.transcripts]);
        const changed = previous !== undefined && revision !== previous;
        previous = revision;
        if (!changed) return;
        loadData();
        const { episodeId, feedId } = selectedContent.current;
        const refresh = async (id, get, update) => {
          if (!id) return;
          const response = await get(id);
          if (!controller.signal.aborted) {
            update(current => current?.id === id ? response.data : current);
          }
        };
        await Promise.allSettled([
          refresh(episodeId, episodesApi.get, setSelectedEpisode),
          refresh(feedId, feedsApi.get, setSelectedFeed),
        ]);
      } catch {
        // Keep the current view available during a disconnect and retry on the next poll.
      } finally {
        inFlight = false;
      }
    }
    check();
    const timer = setInterval(check, 10000);
    document.addEventListener('visibilitychange', check);
    return () => {
      controller.abort();
      clearInterval(timer);
      document.removeEventListener('visibilitychange', check);
    };
  }, [currentUser?.id, loadData]);

  const handleTaskComplete = useCallback((tasks) => {
    if (tasks.some(task => ['refresh', 'fetch_transcripts', 'subscribe'].includes(task.type))) feedList.reload();
    setRefreshVersion(version => version + 1);
    if (selectedFeed && tasks.some(task => task.feed_id === selectedFeed.id)) {
      feedsApi.get(selectedFeed.id).then(response => setSelectedFeed(response.data)).catch(error => setActionNotice({ message: error.message, error: true }));
    }
    if (selectedEpisode && tasks.some(task => task.episode_id === selectedEpisode.id || (task.type === 'fetch_transcripts' && task.feed_id === selectedEpisode.feed_id))) {
      episodesApi.get(selectedEpisode.id).then(response => setSelectedEpisode(response.data)).catch(error => setActionNotice({ message: error.message, error: true }));
    }
  }, [feedList.reload, selectedFeed, selectedEpisode]);

  const handleTaskProgress = useCallback(tasks => {
    if (tasks.some(task => task.type === 'subscribe' && task.progress >= 70)) feedList.reload();
    if (selectedFeed && tasks.some(task => task.feed_id === selectedFeed.id)) setRefreshVersion(version => version + 1);
    if (selectedEpisode && tasks.some(task => task.feed_id === selectedEpisode.feed_id)) {
      episodesApi.get(selectedEpisode.id).then(response => setSelectedEpisode(response.data)).catch(error => setActionNotice({ message: error.message, error: true }));
    }
  }, [feedList.reload, selectedFeed, selectedEpisode]);

  useEffect(() => {
    if (!currentUser) return;
    const visible = () => { if (!document.hidden) loadData(); };
    document.addEventListener('visibilitychange', visible);
    return () => document.removeEventListener('visibilitychange', visible);
  }, [currentUser?.id, loadData]);

  const [sessionError, setSessionError] = useState(false);
  const [sessionAttempt, setSessionAttempt] = useState(0);
  const retrySession = useCallback(() => {
    setAuthLoading(true);
    setSessionError(false);
    setSessionAttempt(value => value + 1);
  }, []);
  useEffect(() => {
    if (signedOut) return;
    const controller = new AbortController();
    authApi.me(controller.signal)
      .then(response => {
        if (!controller.signal.aborted) setCurrentUser((response.data || response).user);
      })
      .catch(error => {
        if (controller.signal.aborted) return;
        if (error?.httpStatus === 401) setCurrentUser(null);
        else setSessionError(true);
      })
      .finally(() => {
        if (!controller.signal.aborted) setAuthLoading(false);
      });
    return () => controller.abort();
  }, [sessionAttempt, signedOut]);
  useEffect(() => {
    if (!sessionError) return;
    window.addEventListener('online', retrySession);
    return () => window.removeEventListener('online', retrySession);
  }, [sessionError, retrySession]);

  const handleAuthenticated = (user) => {
    setCurrentUser(user);
  };

  useEffect(() => () => {
    pendingListen.current?.abort();
    audioRequest.current = null;
    currentUserIdRef.current = null;
  }, []);

  const handleLogout = () => {
    sessionStorage.removeItem(`podmaster_settings_return:${currentUser.id}`);
    setAuthToken(null);
    window.dispatchEvent(new Event('podcast:session-expired'));
  };

  // 自动刷新间隔（分钟，来自 localStorage）
  const [autoRefreshMinutes, setAutoRefreshMinutes] = useState(
    () => parseInt(localStorage.getItem(AUTO_REFRESH_KEY) ?? '5', 10)
  );
  const [taskPollSeconds, setTaskPollSeconds] = useState(
    () => parseInt(localStorage.getItem(TASK_POLL_KEY) ?? '3', 10)
  );
  const [taskHistoryWindowMinutes, setTaskHistoryWindowMinutes] = useState(
    () => parseInt(localStorage.getItem(TASK_HISTORY_WINDOW_KEY) ?? '60', 10)
  );
  const [taskPanelDefaultOpen, setTaskPanelDefaultOpen] = useState(
    () => localStorage.getItem(TASK_PANEL_DEFAULT_OPEN_KEY) === 'true'
  );

  // 监听设置变更（同一窗口内通过 dispatchEvent 传递）
  useEffect(() => {
    const handleStorage = (e) => {
      if (e.key === AUTO_REFRESH_KEY) setAutoRefreshMinutes(parseInt(e.newValue ?? '5', 10));
      if (e.key === TASK_POLL_KEY)    setTaskPollSeconds(parseInt(e.newValue ?? '3', 10));
      if (e.key === TASK_HISTORY_WINDOW_KEY) setTaskHistoryWindowMinutes(parseInt(e.newValue ?? '60', 10));
      if (e.key === TASK_PANEL_DEFAULT_OPEN_KEY) setTaskPanelDefaultOpen(e.newValue === 'true');
    };
    window.addEventListener('storage', handleStorage);
    return () => window.removeEventListener('storage', handleStorage);
  }, []);

  // 定时读取已保存的数据（0 = 关闭），订阅源抓取由后端同步任务负责。
  useEffect(() => {
    if (!currentUser?.id || !autoRefreshMinutes) return;
    const timer = setInterval(() => {
      if (!document.hidden) loadData();
    }, autoRefreshMinutes * 60 * 1000);
    return () => clearInterval(timer);
  }, [autoRefreshMinutes, currentUser?.id, loadData]);

  const handleAddFeed = data => {
    if (data.task_id) setQueuedTask({ ...data, id: data.task_id });
    loadData();
  };

  const retrySubscription = async url => {
    try {
      const response = await feedsApi.create({ rss_url: url, asynchronous: true });
      handleAddFeed(response.data);
    } catch {
      setActionNotice({ message: t('common.fetchUnavailable'), error: true });
    }
  };

  const handleRefreshFeed = useMemo(() => {
    const owner = currentUser?.id;
    return createFeedRefreshAction({
      refresh: feedId => feedsApi.refresh(feedId),
      onQueued: (task, feedId) => {
        if (currentUserIdRef.current !== owner) return;
        setQueuedTask({ id: task.task_id, type: 'refresh', feed_id: feedId, status: 'pending', progress: 0 });
        setActionNotice({ message: t('feedDetail.syncStarted') });
      },
      onError: () => { if (currentUserIdRef.current === owner) setActionNotice({ message: t('common.fetchUnavailable'), error: true }); },
    });
  }, [currentUser?.id]);

  const handleDeleteFeed = () => {
    setActiveFeed(null);
    setSelectedFeed(null);
    loadData();
  };

  const updateBrowserPath = useCallback((path, { replace = false, state = {} } = {}) => {
    path = publicPath(path);
    if (!path || `${window.location.pathname}${window.location.search}` === path) return;
    if (!replace) hasInAppNavigationRef.current = true;
    const method = replace ? 'replaceState' : 'pushState';
    window.history[method]({ appRoute: true, ...state }, '', path);
  }, []);

  const handleBriefingStateChange = useCallback(context => {
    briefingContextRef.current = context;
    setBriefingState(previous => previous.periodType === context.periodType && previous.mode === context.mode ? previous : context);
  }, []);
  useEffect(() => {
    if (!currentUser || !appPath(window.location.pathname).startsWith('/settings')) return;
    const stored = sessionStorage.getItem(`podmaster_settings_return:${currentUser.id}`);
    const context = stored ? JSON.parse(stored) : null;
    setReturnContext(context);
    if (context) setViewMode(context.mode);
    const query = new URLSearchParams(window.location.search);
    setSettingsTab(normalizeSettingsSection(query.get('section')));
    if (query.get('app_mode') === 'ai-briefing') setViewMode('ai-briefing');
  }, [currentUser?.id]);
  const openSettings = useCallback(({ context, replace = false, section, mode } = {}) => {
    const originMode = mode || viewMode;
    let origin = returnContext;
    if (!replace && latestViewRef.current !== 'settings') {
      origin = settingsReturnContext(latestViewRef.current, originMode, context || briefingContextRef.current, `${window.location.pathname}${window.location.search}`);
      setReturnContext(origin);
      sessionStorage.setItem(`podmaster_settings_return:${currentUser.id}`, JSON.stringify(origin));
    }
    const tab = normalizeSettingsSection(section);
    setSettingsTab(tab); setView('settings'); setViewMode(originMode); setMobileSidebarOpen(false);
    updateBrowserPath(`/settings?section=${tab}&app_mode=${originMode}`, { replace, state: { view: 'settings', returnContext: origin } });
  }, [viewMode, returnContext, currentUser?.id, updateBrowserPath]);
  const navigateToView = useCallback((nextView, { replace = false, path, mode, state } = {}) => {
    if (nextView === 'settings' || nextView === 'briefingSettings') { openSettings({ replace, ...(nextView === 'briefingSettings' ? { section: 'briefing', mode: 'ai-briefing' } : {}) }); return; }
    setActiveFeed(null); setSelectedFeed(null); setSelectedEpisode(null);
    setView(nextView); setViewMode(mode || (nextView.startsWith('briefing') || nextView === 'qa' || nextView === 'daily' ? 'ai-briefing' : 'traditional'));
    const routePath = SIMPLE_VIEW_PATHS[nextView] || SIMPLE_VIEW_PATHS.workspace;
    const nextPath = path || (nextView.startsWith('briefing') && appPath(window.location.pathname).startsWith('/briefing') ? `${routePath}${window.location.search}` : routePath);
    updateBrowserPath(nextPath, { replace, state: { view: nextView, ...state } });
  }, [updateBrowserPath, openSettings]);
  function openResearch(options = {}) {
    const path = researchPath(options);
    const next = { scope: readResearchScope(path.split('?')[1]), label: options.label, prompt: options.prompt };
    setResearchLocation(next);
    navigateToView('qa', { path, state: { research: next } });
    setMobileSidebarOpen(false);
  }

  const returnFromSettings = () => {
    const context = returnContext;
    if (!context) { navigateToView(viewMode === 'ai-briefing' ? 'briefing' : 'workspace'); return; }
    if (context.briefing) setBriefingNavigation({ ...context.briefing, restore: true });
    updateBrowserPath(context.path, { state: { briefingContext: context.briefing } });
    applyCurrentPath(true);
  };

  // 简报是核心模式切换：切入时把界面带回首屏，避免停在详情/设置页时切换"无感"
  const handleViewModeChange = useCallback((mode) => {
    setViewMode(mode);
    if (mode === 'ai-briefing') {
      navigateToView('briefing');
    } else {
      navigateToView('list');
    }
    setMobileSidebarOpen(false);
  }, [navigateToView]);

  const handleBriefingNavigate = (section, options = {}) => {
    if (section === 'settings') { openSettings({ context: briefingContextRef.current, section: 'briefing' }); return; }
    const context = mergeBriefingNavigation(briefingContextRef.current, options);
    navigateToView(section === 'saved' ? 'briefingSaved' : 'briefing', { path: briefingPath(section, context) });
    setBriefingNavigation({ ...context });
    setMobileSidebarOpen(false);
  };

  const recordEpisodeView = useCallback(async episode => {
    if (episode.is_read) return;
    const owner = currentUserIdRef.current;
    try {
      await episodesApi.read(episode.id, true);
      if (currentUserIdRef.current !== owner) return;
      setSelectedEpisode(previous => previous?.id === episode.id ? { ...previous, is_read: true } : previous);
      setRefreshVersion(version => version + 1);
    } catch (error) {
      if (currentUserIdRef.current === owner) setActionNotice({ message: error.message || t('reading.saveFailed'), error: true });
    }
  }, [t]);

  const openEpisode = useCallback(async (episodeOrId, { replace = false, push = true, tab = 'transcript' } = {}) => {
    const episodeId = typeof episodeOrId === 'string' ? episodeOrId : episodeOrId?.id;
    if (!episodeId) return;

    if (push) {
      updateBrowserPath(`${episodePath(episodeId)}${tab === 'analysis' ? '?tab=analysis' : ''}`, {
        replace,
        state: { view: 'detail', episodeId }
      });
    }

    setPreviousView(latestViewRef.current === 'detail' ? previousView : latestViewRef.current);
    if (typeof episodeOrId !== 'string') {
      setSelectedEpisode(episodeOrId);
    }
    setView('detail');
    setViewMode('traditional');
    setEpisodeTab(tab);

    const owner = currentUserIdRef.current;
    try {
      const response = await episodesApi.get(episodeId);
      const episode = response.data || response;
      if (currentUserIdRef.current !== owner || appPath(window.location.pathname) !== episodePath(episodeId)) return;
      setSelectedEpisode(episode);
      setEpisodeOpenVersion(version => version + 1);
      if (episode?.feed_id) setActiveFeed(episode.feed_id);
      recordEpisodeView(episode);
      return episode;
    } catch (err) {
      console.error('Failed to open episode route:', err);
      navigateToView('workspace', { replace: true });
    }
  }, [navigateToView, previousView, updateBrowserPath, recordEpisodeView]);

  const openFeed = useCallback(async (feedOrId, { replace = false, push = true } = {}) => {
    const feedId = typeof feedOrId === 'string' ? feedOrId : feedOrId?.id;
    if (!feedId) return;

    if (push) {
      updateBrowserPath(feedPath(feedId), {
        replace,
        state: { view: 'feedDetail', feedId }
      });
    }

    setActiveFeed(feedId);
    setViewMode('traditional');
    setView('feedDetail');

    try {
      let feed = typeof feedOrId === 'string' ? feeds.find(item => item.id === feedId) : feedOrId;
      if (!feed) {
        const feedResponse = await feedsApi.get(feedId);
        feed = feedResponse.data || feedResponse;
      }
      setSelectedFeed(feed);

    } catch (err) {
      setActionNotice({ message: err.message || t("ui.couldNotLoadThisSubscription"), error: true });
      navigateToView('workspace', { replace: true });
    }
  }, [feeds, navigateToView, updateBrowserPath]);

  // 设置是叠加层：它打开时主内容区继续渲染进入设置前的视图，避免背景空白
  const pageView = view === 'settings' ? (returnContext?.view || 'workspace') : view;

  const applyCurrentPath = useCallback((replace = true) => {
    if (phoneLanding(appPath(window.location.pathname), window.matchMedia(PHONE_LAYOUT).matches,
      navigator.standalone || window.matchMedia('(display-mode: standalone)').matches)) {
      navigateToView('today', { replace: true });
      return;
    }
    const route = parseAppPath(window.location.pathname);
    if (route.type === 'episode') {
      const query = new URLSearchParams(window.location.search);
      const rawTime = query.get('t');
      const startSeconds = rawTime === null ? null : Number(rawTime);
      openEpisode(route.id, { replace, push: false, tab: query.get('tab') === 'analysis' ? 'analysis' : 'transcript' }).then(episode => {
        if (episode && Number.isFinite(startSeconds) && startSeconds >= 0) {
          reportPlaybackRef.current(episode, startSeconds);
        }
      });
      return;
    }
    if (route.type === 'feed') {
      openFeed(route.id, { replace, push: false });
      return;
    }
    if (route.view === 'settings') { const query = new URLSearchParams(window.location.search); openSettings({ replace, section: normalizeSettingsSection(route.section || query.get('section')), mode: route.mode || query.get('app_mode') || 'traditional' }); return; }
    if (route.view === 'daily') {
      const target = new URLSearchParams(window.location.search).get('date');
      const context = readBriefingRoute(`?period_type=day&period_start=${encodeURIComponent(target || '')}`);
      setBriefingNavigation(context);
      navigateToView('briefing', { replace: true, path: briefingPath('reports', context) });
      return;
    }
    if (route.view.startsWith('briefing')) { const context = window.history.state?.briefingContext; setBriefingNavigation(context && context.owner === currentUser?.id ? { ...context, restore: true } : { ...readBriefingRoute(window.location.search) }); }
    if (route.view === 'qa') {
      setResearchLocation({ ...window.history.state?.research, scope: readResearchScope(window.location.search) });
      navigateToView('qa', { replace, path: `/qa${window.location.search}` });
      return;
    }
    navigateToView(route.view, { replace });
  }, [navigateToView, openEpisode, openFeed, openSettings, currentUser?.id]);

  useEffect(() => {
    if (authLoading || !currentUser) return;
    window.history.replaceState(
      { ...(window.history.state || {}), appRoute: true },
      '',
      `${window.location.pathname}${window.location.search}${window.location.hash}`
    );
    applyCurrentPath(true);

    const handlePopState = () => {
      applyCurrentPath(true);
    };

    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authLoading, currentUser?.id]);

  // 点击订阅源卡片，进入详情页
  const handleFeedClick = async (feed) => {
    openFeed(feed);
  };

  const handleEpisodeClick = async (episode) => {
    openEpisode(episode);
  };

  const handleStar = async (episode) => {
    try {
      await episodesApi.star(episode.id, !episode.is_starred);
      setRefreshVersion(version => version + 1);
    } catch (error) {
      setActionNotice({ message: error.message || t("ui.couldNotSaveYourFavorite"), error: true });
    }
  };

  const handleFeedViewed = useCallback(async (feedId, latestEpisodeId) => {
    const owner = currentUserIdRef.current;
    try {
      const { data } = await feedsApi.recordView(feedId, latestEpisodeId);
      if (currentUserIdRef.current !== owner) return;
      feedList.update(feedId, { has_unseen_updates: data.has_unseen_updates });
      setSelectedFeed(previous => previous?.id === feedId ? { ...previous, has_unseen_updates: data.has_unseen_updates } : previous);
    } catch (error) {
      if (currentUserIdRef.current === owner) setActionNotice({ message: error.message || t('reading.saveFailed'), error: true });
    }
  }, [feedList.update, t]);

  // 订阅源收藏处理（乐观更新）
  const handleStarFeed = async (feed) => {
    const newFavorite = !feed.is_favorite;

    // 乐观更新：立即更新 feeds 状态
    feedList.update(feed.id, { is_favorite: newFavorite });

    // 更新 selectedFeed（如果当前选中的是这个feed）
    if (selectedFeed && selectedFeed.id === feed.id) {
      setSelectedFeed(prev => ({...prev, is_favorite: newFavorite}));
    }

    try {
      await feedsApi.favorite(feed.id, newFavorite);
    } catch (err) {
      console.error('Favorite failed:', err);
      // 失败时回滚
      feedList.update(feed.id, { is_favorite: !newFavorite });
      if (selectedFeed && selectedFeed.id === feed.id) {
        setSelectedFeed(prev => ({...prev, is_favorite: !newFavorite}));
      }
    }
  };

  const waitForMacAudio = async (episode, position) => {
    if (audioRequest.current?.episodeId === episode.id) return;
    const request = { episodeId: episode.id };
    audioRequest.current = request;
    setIsPlaying(false);
    setCurrentPlaying(null);
    setEmbeddedPlayback(null);
    setPlaybackNotice({ message: t('ui.macAudioPreparing') });
    try {
      const { data } = await episodesApi.download(episode.id);
      while (audioRequest.current === request) {
        const { data: latest } = await episodesApi.get(episode.id);
        if (audioRequest.current !== request) return;
        if (latest.local_audio_url) {
          audioRequest.current = null;
          handlePlay(latest, position);
          return;
        }
        const { data: task } = await tasksApi.get(data.task_id);
        if (['failed', 'cancelled'].includes(task.status)) break;
        await new Promise(resolve => setTimeout(resolve, 3000));
      }
    } catch {
      // Keep the platform player available when the worker or download is unavailable.
    }
    if (audioRequest.current !== request) return;
    audioRequest.current = null;
    if (!openEmbeddedPlayback(episode, position)) {
      setPlaybackNotice({ message: t('ui.audioIsUnavailableHereListenOnThe'), url: getExternalPlaybackUrl(episode, position) });
    }
  };

  // 播放控制函数
  const handlePlay = (episode, startSeconds) => {
    pendingListen.current?.abort();
    setPlaybackNotice(null);
    const position = getPlaybackPosition(episode, startSeconds);
    if (!getPlayableAudioUrl(episode) && episode.guid?.startsWith('bilibili:')) {
      waitForMacAudio(episode, position);
      return;
    }
    audioRequest.current = null;
    setEmbeddedPlayback(null);
    if (currentPlaying?.id === episode.id && currentPlaying.playable_audio_url === getPlayableAudioUrl(episode)) {
      if (Number.isFinite(startSeconds) && startSeconds >= 0) {
        pendingPlaybackRef.current = { episodeId: episode.id, position: startSeconds };
        setIsPlaying(true);
        if (audioRef.current?.readyState >= 1) {
          audioRef.current.currentTime = startSeconds;
          pendingPlaybackRef.current = null;
          audioRef.current.play().catch(handlePlaybackRejected);
        }
        return;
      }
      // 如果是同一个episode，切换播放/暂停
      handlePlayPause(!isPlaying);
    } else {
      // 切换episode前保存当前播放位置
      if (currentPlaying && currentPlaying.id !== episode.id && audioRef.current) {
        savePlayPosition(currentPlaying.id, audioRef.current.currentTime);
      }
      // 重置位置记录
      lastSavedPositionRef.current = position;
      pendingPlaybackRef.current = { episodeId: episode.id, position };
      // 播放新的episode
      setCurrentPlaying({
        ...episode,
        playable_audio_url: getPlayableAudioUrl(episode)
      });
      setIsPlaying(true);
    }
  };

  const handlePlaybackRejected = (error) => {
    if (error.name === 'AbortError') return;
    setIsPlaying(false);
    setPlaybackNotice({ message: t("ui.playbackDidNotStartUseThePlayer") });
  };

  const handleAudioReady = () => {
    const pending = pendingPlaybackRef.current;
    if (pending && pending.episodeId === currentPlaying?.id) {
      audioRef.current.currentTime = pending.position;
      pendingPlaybackRef.current = null;
    }
    if (isPlaying) audioRef.current.play().catch(handlePlaybackRejected);
  };

  const openEmbeddedPlayback = (episode, position) => {
    const src = getEmbeddedPlaybackUrl(episode, position);
    if (!src) return false;
    setIsPlaying(false);
    audioRef.current?.pause();
    setPlaybackNotice(null);
    setCurrentPlaying(null);
    setEmbeddedPlayback({ src, title: episode.title, original: getExternalPlaybackUrl(episode, position) });
    return true;
  };

  const startReportPlayback = (episode, startSeconds) => {
    if (episode.guid?.startsWith('bilibili:')) {
      handlePlay(episode, startSeconds);
      return;
    }
    if (getPlayableAudioUrl(episode)) {
      handlePlay(episode, startSeconds);
      return;
    }
    const url = getExternalPlaybackUrl(episode, startSeconds);
    if (url) window.open(url, '_blank', 'noopener,noreferrer');
    setPlaybackNotice({ message: url ? t("ui.listenOnTheOriginalPlatformTheLink") : t("ui.thisEpisodeHasNoPlayableAudioYet"), url });
  };
  reportPlaybackRef.current = startReportPlayback;

  const handleReportListen = async (card) => {
    const episode = await openEpisode(card.episode_id);
    if (episode) startReportPlayback(episode, card.start);
  };

  async function listenInWorkspace(card) {
    const owner = currentUserIdRef.current;
    pendingListen.current?.abort();
    const request = new AbortController();
    pendingListen.current = request;
    try {
      const result = await episodesApi.get(card.episode_id, { signal: request.signal, timeout: 20_000 });
      if (!request.signal.aborted && currentUserIdRef.current === owner) startReportPlayback(result.data || result, card.start);
    } catch (error) {
      if (!request.signal.aborted && currentUserIdRef.current === owner) setActionNotice({ message: error.message || t('research.playError'), error: true });
    } finally {
      if (pendingListen.current === request) pendingListen.current = null;
    }
  }

  const handlePlayPause = (playing) => {
    setIsPlaying(playing);
    if (audioRef.current) {
      if (playing) {
        audioRef.current.play().catch(handlePlaybackRejected);
      } else {
        // 暂停时保存播放位置
        if (currentPlaying) {
          savePlayPosition(currentPlaying.id, audioRef.current.currentTime);
        }
        audioRef.current.pause();
      }
    }
  };

  const handleSeek = (time) => {
    if (audioRef.current) {
      audioRef.current.currentTime = time;
    }
  };

  const handleAudioError = () => {
    if (!currentPlaying) return;

    const position = pendingPlaybackRef.current?.position ?? audioRef.current?.currentTime;
    if (getEmbeddedPlaybackUrl(currentPlaying, position) && !currentPlaying.local_audio_url) {
      waitForMacAudio(currentPlaying, position);
      return;
    }
    if (openEmbeddedPlayback(currentPlaying, position)) return;

    const canFallbackToRemote =
      currentPlaying.playable_audio_url &&
      currentPlaying.audio_url &&
      currentPlaying.playable_audio_url !== currentPlaying.audio_url;

    if (!canFallbackToRemote) {
      console.error('Audio playback failed:', currentPlaying.title || currentPlaying.id);
      setIsPlaying(false);
      setPlaybackNotice({ message: t("ui.audioIsUnavailableHereListenOnThe"), url: getExternalPlaybackUrl(currentPlaying, position) });
      return;
    }

    pendingPlaybackRef.current = {
      episodeId: currentPlaying.id,
      position: pendingPlaybackRef.current?.position ?? audioRef.current.currentTime
    };
    setCurrentPlaying(prev => prev ? {
      ...prev,
      playable_audio_url: prev.audio_url,
      local_audio_failed: true
    } : prev);

  };

  if (authLoading) {
    return (
      <div className="flex h-screen items-center justify-center bg-black text-zinc-100">
        <div className="text-center">
          <RefreshCw className="animate-spin mx-auto mb-4 text-indigo-500" size={32} />
          <p className="text-zinc-400">{t('common.loading')}</p>
        </div>
      </div>
    );
  }

  if (sessionError) return <LoadMessage overlay retry={retrySession} />;

  if (!currentUser) {
    return <AuthView onAuthenticated={handleAuthenticated} />;
  }

  if (loading && feeds.length === 0 && pageView !== 'today' && !pageView.startsWith('briefing')) {
    return (
      <div className="flex h-screen items-center justify-center bg-black text-zinc-100">
        <div className="text-center">
          <RefreshCw className="animate-spin mx-auto mb-4 text-indigo-500" size={32} />
          <p className="text-zinc-400">{t('common.loading')}</p>
        </div>
      </div>
    );
  }

  const readDaily = date => handleBriefingNavigate('reports', { periodType: 'day', periodStart: date || null, restore: false });
  const phoneNavigate = key => {
    setMobileSidebarOpen(false);
    if (key === 'briefing') readDaily();
    else if (key === 'qa') openResearch();
    else if (key === pageView) {
      document.querySelector('.app-page-content [data-page-scroll], .app-page-content .custom-scrollbar')?.scrollTo({ top: 0 });
    } else navigateToView(key);
  };
  const back = ['qa', 'feedDetail'].includes(pageView) ? () => {
    if (hasInAppNavigationRef.current) window.history.back();
    else navigateToView(pageView === 'feedDetail' ? 'list' : 'today', { replace: true });
  } : null;
  return (
    <TasksProvider key={currentUser.id} pollIntervalMs={taskPollSeconds * 1000} onTaskComplete={handleTaskComplete} onTaskProgress={handleTaskProgress} queuedTask={queuedTask}>
    <div className="app-shell flex bg-black text-zinc-100 font-sans selection:bg-indigo-500/30 overflow-hidden" style={{ '--player-height': currentPlaying ? 'var(--player-size)' : '0px' }}>
      <Sidebar
        open={mobileSidebarOpen}
        onClose={() => setMobileSidebarOpen(false)}
        feeds={feeds}
        activeFeed={activeFeed}
        setActiveFeed={setActiveFeed}
        setSelectedFeed={setSelectedFeed}
        setView={(next, options) => next === 'qa' ? openResearch() : navigateToView(next, options)}
        onAddFeed={() => { setMobileSidebarOpen(false); setAddOpen(true); }}
        onRefreshFeed={handleRefreshFeed}
        onDeleteFeed={handleDeleteFeed}
        onStarFeed={handleStarFeed}
        onNoteFeed={loadData}
        onFeedClick={handleFeedClick}
        feedList={feedList}
        hasPlayer={!!currentPlaying}
        currentView={view}
        viewMode={viewMode}
        onViewModeChange={handleViewModeChange}
        briefingState={briefingState}
        onBriefingNavigate={handleBriefingNavigate}
      />

      {mobileSidebarOpen && (
        <div className="nav-shade fixed inset-0 bg-black/60 z-30 md:hidden" onClick={() => setMobileSidebarOpen(false)} />
      )}

      <div className="app-main flex-1 flex flex-col min-w-0 bg-black relative">
        <MobileHeader back={back} onOpenMenu={() => setMobileSidebarOpen(true)} onOpenTasks={() => setTaskOpenRequest(value => value + 1)} />
        <div className="absolute top-0 left-0 w-full h-96 bg-indigo-900/10 pointer-events-none blur-3xl rounded-full translate-y-[-50%]"></div>

        <div className="desktop-locale absolute top-4 right-8 z-20 hidden md:block">
          <LanguageSwitcher />
        </div>

        <div className="app-page-content">
        <ViewBoundary key={pageView}>
        {pageView === 'today' ? (
          <TodayView key={currentUser.id} owner={currentUser.id} revision={`${refreshVersion}:${dailyRevision}`}
            onListen={listenInWorkspace} onEpisode={openEpisode} onDaily={readDaily}
            onRecent={() => navigateToView('recent')} onAsk={openResearch} />
        ) : pageView === 'qa' ? (
          <QaView
            key={currentUser?.id}
            currentUser={currentUser}
            location={researchLocation}
            onScope={openResearch}
            onOpenEpisode={openEpisode}
            onListen={listenInWorkspace}
            onOpenBriefing={period => handleBriefingNavigate('reports', period?.type && period?.start ? {
              periodType: period.type,
              periodStart: period.start,
              mode: period.mode || 'core',
            } : {})}
          />
        ) : pageView.startsWith('briefing') ? (
          <BriefingReportsView
            key={currentUser.id}
            currentUser={currentUser}
            dailyRevision={dailyRevision}
            feeds={feeds}
            onOpenEpisode={openEpisode}
            onListen={handleReportListen}
            onOpenAsk={openResearch}
            onDailyListen={listenInWorkspace}
            onToday={() => navigateToView('today')}
            onOpenMenu={() => setMobileSidebarOpen(true)}
            hasPlayer={!!currentPlaying}
            section={view === 'briefingSettings' ? 'settings' : view === 'briefingSaved' ? 'saved' : 'reports'}
            navigation={briefingNavigation}
            onNavigationStateChange={handleBriefingStateChange}
            onSectionChange={handleBriefingNavigate}
          />
        ) : pageView === 'list' ? (
          <div className="subscriptions-page flex-1 overflow-y-auto custom-scrollbar z-10">
            <div className="px-4 md:px-8 py-6 border-b border-zinc-800 bg-zinc-900/20">
              <div className="flex items-center justify-between gap-3">
                <div className="flex items-center gap-3 min-w-0">
                  <button
                    onClick={() => setMobileSidebarOpen(true)}
                    className="md:hidden shrink-0 rounded-lg border border-zinc-800 bg-zinc-900/60 p-2 text-zinc-300 hover:text-white"
                    aria-label={t('ui.openMenu')}
                  >
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M3 6h18M3 12h18M3 18h18"/></svg>
                  </button>
                  <div className="min-w-0">
                  <h2 className="text-2xl md:text-3xl font-bold text-white truncate">
                    {t('sidebar.subscriptions')}
                  </h2>
                  <p className="text-zinc-500 text-sm mt-1">
                    {feedList.pagination.total} {t('feed.subscriptions')}
                  </p>
                  </div>
                </div>
                <div className="flex gap-3">
                  <button type="button" className="subscribe-action" onClick={() => setAddOpen(true)}>
                    <Plus size={19} />{t('sidebar.addPodcast')}
                  </button>
                  <button
                    onClick={() => loadData()}
                    aria-label={t("ui.refreshPageData")}
                    className="flex items-center gap-2 px-4 py-2 bg-zinc-800 hover:bg-zinc-700 text-zinc-200 rounded-xl text-sm font-medium transition-colors"
                  >
                    <RefreshCw size={16} />
                  </button>
                </div>
              </div>
            </div>

            <ViewToolbar
              count={`${feedList.pagination.total} ${t('feed.subscriptions')}`}
              description={t('viewToolbar.subscriptionsDescription')}
              viewMode={episodeViewMode}
              onViewModeChange={setEpisodeViewMode}
            />

            <div className={`p-4 md:p-8 grid ${episodeViewMode === 'list' ? 'grid-cols-1 gap-3' : 'grid-cols-1 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6 gap-4'} ${currentPlaying ? 'pb-24' : ''}`}>
              {feeds.map(feed => (
                <FeedCard key={feed.id} feed={feed} onClick={handleFeedClick} onRefresh={handleRefreshFeed} viewMode={episodeViewMode} />
              ))}
            </div>
            <ListPagination list={feedList} />
          </div>
        ) : pageView === 'feedDetail' ? (
          <FeedDetailView
            feed={selectedFeed}
            refreshVersion={refreshVersion}
            onBack={() => navigateToView('list')}
            onRefresh={handleRefreshFeed}
            canAutoRefresh={['user', 'admin'].includes(currentUser.role)}
            onEpisodeClick={handleEpisodeClick}
            onPlay={handlePlay}
            onStar={handleStar}
            onViewed={handleFeedViewed}
            viewMode={episodeViewMode}
            onViewModeChange={setEpisodeViewMode}
          />
        ) : view === 'favorites' ? (
          <FavoritesView
            refreshVersion={refreshVersion}
            feeds={feeds}
            onEpisodeClick={handleEpisodeClick}
            onPlay={handlePlay}
            onStar={handleStar}
            viewMode={episodeViewMode}
            onViewModeChange={setEpisodeViewMode}
          />
        ) : pageView === 'workspace' ? (
          <WorkspaceView
            refreshVersion={refreshVersion}
            feeds={feeds}
            onEpisodeClick={handleEpisodeClick}
            onPlay={handlePlay}
            onStar={handleStar}
            viewMode={episodeViewMode}
            onViewModeChange={setEpisodeViewMode}
          />
        ) : pageView === 'recent' ? (
          <RecentUpdatesView
            key={currentUser.id}
            refreshVersion={refreshVersion}
            feeds={feeds}
            onEpisodeClick={handleEpisodeClick}
            onPlay={handlePlay}
            onStar={handleStar}
            viewMode={episodeViewMode}
            onViewModeChange={setEpisodeViewMode}
          />
        ) : (
          <EpisodeDetailView
            key={`${selectedEpisode?.id}:${episodeOpenVersion}`}
            episode={selectedEpisode}
            activeTab={episodeTab}
            onTabChange={setEpisodeTab}
            onBack={() => {
              if (hasInAppNavigationRef.current) {
                window.history.back();
              } else {
                navigateToView(previousView || 'workspace');
              }
            }}
            onRefresh={loadData}
            onOpenAsk={openResearch}
            onPlay={handlePlay}
          />
        )}
        </ViewBoundary>
        </div>
      </div>
      <MobileDock view={pageView} onNavigate={phoneNavigate} />

      {/* 隐藏的audio元素 */}
      <audio
        ref={audioRef}
        src={currentPlaying?.playable_audio_url || currentPlaying?.audio_url}
        preload="metadata"
        onLoadedMetadata={handleAudioReady}
        onError={handleAudioError}
      />

      {actionNotice && (
        <div role={actionNotice.error ? 'alert' : 'status'} className={`app-notice fixed ${currentPlaying ? 'bottom-24' : 'bottom-4'} left-4 md:left-72 right-4 z-50 rounded-xl border ${actionNotice.error ? 'border-red-800 text-red-300' : 'border-zinc-700'} bg-zinc-900 px-4 py-3 text-sm flex items-center gap-3 shadow-xl`}>
          <span className="flex-1">{localizeUiMessage(actionNotice.message, t)}</span>
          <button onClick={() => setActionNotice(null)} aria-label={t("ui.dismissActionNotice")} className="text-zinc-400">{t("ui.close")}</button>
        </div>
      )}

      {embeddedPlayback && (
        <section aria-label={embeddedPlayback.title} className="fixed inset-x-3 bottom-4 z-[60] mx-auto max-w-2xl rounded-2xl border border-zinc-700 bg-zinc-950 p-3 shadow-2xl">
          <div className="mb-2 flex items-center gap-3 text-sm">
            <strong className="min-w-0 flex-1 truncate">{embeddedPlayback.title}</strong>
            {embeddedPlayback.original && <a href={embeddedPlayback.original} target="_blank" rel="noopener noreferrer" className="text-indigo-300">{t("ui.openOriginalPlatform")}</a>}
            <button type="button" onClick={() => setEmbeddedPlayback(null)}>{t("ui.close")}</button>
          </div>
          <iframe title={embeddedPlayback.title} src={embeddedPlayback.src} className="aspect-video w-full rounded-lg bg-black" allow="autoplay; encrypted-media; picture-in-picture" allowFullScreen />
        </section>
      )}

      {playbackNotice && (
        <div role="status" className={`app-notice fixed ${currentPlaying ? 'bottom-24' : 'bottom-4'} left-4 md:left-72 right-4 z-50 rounded-xl border border-zinc-700 bg-zinc-900 px-4 py-3 text-sm flex items-center gap-3 shadow-xl`}>
          <span className="flex-1">{playbackNotice.message}</span>
          {playbackNotice.url && <a href={playbackNotice.url} target="_blank" rel="noopener noreferrer" className="text-indigo-300 shrink-0">{t("ui.openOriginalPlatform")}</a>}
          <button onClick={() => { audioRequest.current = null; setPlaybackNotice(null); }} aria-label={t("ui.dismissPlaybackNotice")} className="text-zinc-400">{t("ui.close")}</button>
        </div>
      )}

      <PlayerBar
        episode={currentPlaying}
        isPlaying={isPlaying}
        onPlayPause={handlePlayPause}
        onSeek={handleSeek}
        onEpisode={openEpisode}
        onStop={() => {
          pendingListen.current?.abort();
          audioRequest.current = null;
          pendingPlaybackRef.current = null;
          handlePlayPause(false);
          setCurrentPlaying(null);
        }}
        audioRef={audioRef}
      />

      {/* 任务进度面板 */}
      <TaskPanel
        onRetrySubscription={retrySubscription}
        openRequest={taskOpenRequest}
        onNavigate={({ type, id, tab, section, ...context }) => {
          if (type === 'episode') openEpisode(id, { tab });
          if (type === 'feed') openFeed(id);
          if (type === 'briefing') handleBriefingNavigate('reports', context);
          if (type === 'settings') openSettings({ section });
        }}
        historyWindowMinutes={taskHistoryWindowMinutes}
        defaultOpen={taskPanelDefaultOpen}
      />
    </div>
    {view === 'settings' && (
      <ViewBoundary overlay>
      <SettingsView
        onBack={returnFromSettings}
        initialTab={settingsTab}
        currentUser={currentUser}
        onLogout={handleLogout}
      />
      </ViewBoundary>
    )}
    {addOpen && <AddFeedDialog onAddFeed={handleAddFeed} onClose={() => setAddOpen(false)} />}
    </TasksProvider>
  );
}
