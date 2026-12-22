import React, { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { settingsApi } from '../../../services/api';

/**
 * 批量转写与音频缓存：
 * - 批量把"无转录且可下载"的单集提交给本地 ASR（自动下载音频）
 * - 缓存上限：转录完成的音频按上限回收（孤儿文件 → 已转录 → 最旧优先）
 */
export default function TranscribePanel() {
  const { t } = useTranslation();
  const [cache, setCache] = useState(null);
  const [maxGb, setMaxGb] = useState('20');
  const [provider, setProvider] = useState('local_auto');
  const [limit, setLimit] = useState(20);
  const [remaining, setRemaining] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [worker, setWorker] = useState(null);

  useEffect(() => {
    let stopped = false;
    const check = () => settingsApi.getAsrWorker().then(value => { if (!stopped) setWorker(value); }).catch(() => {});
    check();
    const timer = setInterval(check, 15000);
    return () => { stopped = true; clearInterval(timer); };
  }, []);

  const refresh = useCallback(async () => {
    try {
      const stats = await settingsApi.getAudioCache();
      setCache(stats);
      setMaxGb(previous => (previous === '' ? String(stats.max_gb ?? 20) : previous));
    } catch (error) {
      setNotice({ kind: 'error', text: error.message || t('settings.transcribe.loadFailed') });
    }
  }, [t]);

  useEffect(() => { refresh(); }, [refresh]);

  const saveCap = async () => {
    setBusy(true); setNotice(null);
    try {
      await settingsApi.saveAudioCache({ max_gb: Number(maxGb) || 0 });
      setNotice({ kind: 'ok', text: t('settings.transcribe.capSaved') });
      refresh();
    } catch (error) {
      setNotice({ kind: 'error', text: error.message || t('settings.transcribe.saveFailed') });
    } finally {
      setBusy(false);
    }
  };

  const enforce = async () => {
    setBusy(true); setNotice(null);
    try {
      const result = await settingsApi.enforceAudioCache();
      setNotice({ kind: 'ok', text: t('settings.transcribe.enforced', { value1: result.deleted, value2: result.freed_mb }) });
      refresh();
    } catch (error) {
      setNotice({ kind: 'error', text: error.message || t('settings.transcribe.enforceFailed') });
    } finally {
      setBusy(false);
    }
  };

  const runBatch = async () => {
    setBusy(true); setNotice(null);
    try {
      const result = await settingsApi.batchTranscribe({ provider, limit });
      setRemaining(result.remaining);
      setNotice({
        kind: 'ok',
        text: t('settings.transcribe.batchStarted', { value1: result.submitted, value2: result.remaining }),
      });
    } catch (error) {
      setNotice({ kind: 'error', text: error.message || t('settings.transcribe.batchFailed') });
    } finally {
      setBusy(false);
    }
  };

  if (!cache) return <div className="p-6 text-sm text-zinc-400">{notice?.text || '…'}</div>;

  const usagePct = cache.max_gb > 0
    ? Math.min(100, Math.round((cache.total_mb / (cache.max_gb * 1024)) * 100))
    : 0;

  return (
    <div className="mx-auto max-w-2xl space-y-5 p-6">
      {worker?.enabled && <section className="rounded-lg border border-indigo-500/30 bg-indigo-950/20 p-4" aria-live="polite">
        <h3 className="text-sm font-medium text-zinc-100">Mac 转写设备 · {worker.workers.some(item => item.online) ? '在线' : '离线'}</h3>
        <p className="mt-2 text-xs leading-relaxed text-zinc-400">{worker.workers.some(item => item.online) ? '音频由 Mac 本地模型识别，完成后字幕自动回到这里。' : 'Mac 离线时任务保留，设备上线后继续。已有字幕和阅读不受影响。'} 当前等待 {worker.queued} 项。</p>
      </section>}
      <section className="space-y-3">
        <h3 className="text-sm font-medium text-zinc-100">{t('settings.transcribe.batchTitle')}</h3>
        <p className="text-xs leading-relaxed text-zinc-400">{t('settings.transcribe.batchDesc')}</p>
        <div className="flex flex-wrap items-center gap-3 rounded-lg border border-zinc-800 bg-zinc-900/60 px-4 py-3">
          <label className="flex items-center gap-2 text-sm text-zinc-300">
            {t('settings.transcribe.engine')}
            <select
              className="rounded-md border border-zinc-700 bg-zinc-800 px-2 py-1 text-sm text-zinc-200"
              value={provider}
              onChange={event => setProvider(event.target.value)}
            >
              <option value="local_auto">{t('settings.transcribe.engineAuto')}</option>
              <option value="local_paraformer">{t('settings.transcribe.engineFast')}</option>
              <option value="local_qwen">{t('settings.transcribe.engineAccurate')}</option>
              <option value="local_spk">{t('settings.transcribe.engineSpk')}</option>
            </select>
          </label>
          <label className="flex items-center gap-2 text-sm text-zinc-300">
            {t('settings.transcribe.batchSize')}
            <input
              type="number" min="1" max="100"
              className="w-20 rounded-md border border-zinc-700 bg-zinc-800 px-2 py-1 text-sm text-zinc-200"
              value={limit}
              onChange={event => setLimit(Number(event.target.value) || 20)}
            />
          </label>
          <button
            type="button" onClick={runBatch} disabled={busy}
            className="ml-auto rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-indigo-500 disabled:opacity-50"
          >
            {busy ? t('settings.transcribe.working') : t('settings.transcribe.start')}
          </button>
        </div>
        {remaining !== null && (
          <p className="text-xs text-zinc-500">{t('settings.transcribe.remaining', { value: remaining })}</p>
        )}
      </section>

      <section className="space-y-3 border-t border-zinc-800 pt-5">
        <h3 className="text-sm font-medium text-zinc-100">{t('settings.transcribe.cacheTitle')}</h3>
        <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 px-4 py-3">
          <div className="flex items-center justify-between text-sm">
            <span className="text-zinc-300">
              {t('settings.transcribe.usage', { value1: (cache.total_mb / 1024).toFixed(1), value2: cache.file_count })}
            </span>
            <span className="tabular-nums text-zinc-500">
              {cache.max_gb > 0 ? `${t('settings.transcribe.cap')} ${cache.max_gb} GB` : t('settings.transcribe.noCap')}
            </span>
          </div>
          {cache.max_gb > 0 && (
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-zinc-800">
              <div className="h-full rounded-full bg-indigo-500" style={{ width: `${usagePct}%` }} />
            </div>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-sm text-zinc-300">
            {t('settings.transcribe.capLabel')}
            <input
              type="number" min="0" max="500" step="1"
              className="w-24 rounded-md border border-zinc-700 bg-zinc-800 px-2 py-1 text-sm text-zinc-200"
              value={maxGb}
              onChange={event => setMaxGb(event.target.value)}
            />
            GB
          </label>
          <span className="text-xs text-zinc-500">{t('settings.transcribe.capHint')}</span>
          <button
            type="button" onClick={saveCap} disabled={busy}
            className="rounded-lg border border-zinc-700 px-4 py-2 text-sm text-zinc-300 transition-colors hover:border-zinc-500 disabled:opacity-50"
          >
            {t('settings.transcribe.saveCap')}
          </button>
          <button
            type="button" onClick={enforce} disabled={busy}
            className="rounded-lg border border-zinc-700 px-4 py-2 text-sm text-zinc-300 transition-colors hover:border-zinc-500 disabled:opacity-50"
          >
            {t('settings.transcribe.enforceNow')}
          </button>
        </div>
        <p className="text-xs leading-relaxed text-zinc-500">{t('settings.transcribe.evictRule')}</p>
      </section>

      {notice && (
        <div className={`rounded-lg px-4 py-2 text-xs ${notice.kind === 'ok' ? 'bg-emerald-500/10 text-emerald-300' : 'bg-red-500/10 text-red-300'}`} role="status">
          {notice.text}
        </div>
      )}
    </div>
  );
}
