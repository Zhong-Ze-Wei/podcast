import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { settingsApi } from '../../../services/api';

/**
 * 说话人真名解析设置：local_spk 转录完成后自动用 LLM（可叠免费搜索兜底）
 * 把 [SpeakerN] 替换成真名，结果写入 transcript 的 speaker_names。
 */
export default function SpeakerResolutionPanel() {
  const { t } = useTranslation();
  const [config, setConfig] = useState(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [notice, setNotice] = useState(null);

  useEffect(() => {
    settingsApi.getSpeakerResolution()
      .then(data => setConfig(data))
      .catch(error => setNotice({ kind: 'error', text: error.message || t('settings.speakers.loadFailed') }));
  }, [t]);

  const update = patch => setConfig(previous => ({ ...previous, ...patch }));

  const save = async () => {
    setSaving(true); setNotice(null);
    try {
      const saved = await settingsApi.saveSpeakerResolution(config);
      setConfig(saved);
      setNotice({ kind: 'ok', text: t('settings.speakers.saved') });
    } catch (error) {
      setNotice({ kind: 'error', text: error.message || t('settings.speakers.saveFailed') });
    } finally {
      setSaving(false);
    }
  };

  const runTest = async () => {
    setTesting(true); setNotice(null);
    try {
      const result = await settingsApi.testSpeakerResolution();
      if (!result.success) {
        setNotice({ kind: 'error', text: result.error || t('settings.speakers.testFailed') });
      } else {
        const names = Object.entries(result.result?.speakers || {})
          .map(([label, info]) => `${label} → ${info?.name || '?'}`).join('，');
        setNotice({ kind: 'ok', text: `${result.episode_title ? `《${result.episode_title.slice(0, 24)}…》：` : ''}${names || t('settings.speakers.noSpeakers')}（${result.result?.source}）` });
      }
    } catch (error) {
      setNotice({ kind: 'error', text: error.message || t('settings.speakers.testFailed') });
    } finally {
      setTesting(false);
    }
  };

  if (!config) return <div className="p-6 text-sm text-zinc-400">{notice?.text || '…'}</div>;

  return (
    <div className="mx-auto max-w-2xl space-y-5 p-6">
      <div>
        <h3 className="text-sm font-medium text-zinc-100">{t('settings.speakers.title')}</h3>
        <p className="mt-1 text-xs leading-relaxed text-zinc-400">{t('settings.speakers.description')}</p>
      </div>

      <label className="flex cursor-pointer items-center justify-between rounded-lg border border-zinc-800 bg-zinc-900/60 px-4 py-3">
        <span className="text-sm text-zinc-200">{t('settings.speakers.enable')}</span>
        <input
          type="checkbox"
          className="h-4 w-8 appearance-none rounded-full bg-zinc-700 transition-colors checked:bg-indigo-600"
          checked={Boolean(config.enabled)}
          onChange={event => update({ enabled: event.target.checked })}
        />
      </label>

      <label className="flex cursor-pointer items-center justify-between rounded-lg border border-zinc-800 bg-zinc-900/60 px-4 py-3">
        <span className="text-sm text-zinc-200">
          {t('settings.speakers.searchFallback')}
          <span className="mt-0.5 block text-xs text-zinc-500">{t('settings.speakers.searchFallbackHint')}</span>
        </span>
        <input
          type="checkbox"
          className="h-4 w-8 appearance-none rounded-full bg-zinc-700 transition-colors checked:bg-indigo-600"
          checked={Boolean(config.search_fallback)}
          onChange={event => update({ search_fallback: event.target.checked })}
        />
      </label>

      <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 px-4 py-3">
        <div className="flex items-center justify-between">
          <span className="text-sm text-zinc-200">{t('settings.speakers.threshold')}</span>
          <span className="tabular-nums text-sm text-indigo-300">{Number(config.confidence_threshold).toFixed(2)}</span>
        </div>
        <input
          type="range" min="0.3" max="0.95" step="0.05"
          className="mt-3 w-full accent-indigo-500"
          value={config.confidence_threshold}
          onChange={event => update({ confidence_threshold: Number(event.target.value) })}
        />
        <p className="mt-1 text-xs text-zinc-500">{t('settings.speakers.thresholdHint')}</p>
      </div>

      {notice && (
        <div className={`rounded-lg px-4 py-2 text-xs ${notice.kind === 'ok' ? 'bg-emerald-500/10 text-emerald-300' : 'bg-red-500/10 text-red-300'}`} role="status">
          {notice.text}
        </div>
      )}

      <div className="flex gap-3">
        <button
          type="button" onClick={save} disabled={saving}
          className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-indigo-500 disabled:opacity-50"
        >
          {saving ? t('settings.speakers.saving') : t('settings.speakers.save')}
        </button>
        <button
          type="button" onClick={runTest} disabled={testing}
          className="rounded-lg border border-zinc-700 px-4 py-2 text-sm text-zinc-300 transition-colors hover:border-zinc-500 disabled:opacity-50"
        >
          {testing ? t('settings.speakers.testing') : t('settings.speakers.test')}
        </button>
      </div>
    </div>
  );
}
