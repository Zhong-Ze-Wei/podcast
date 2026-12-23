import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { X } from 'lucide-react';
import { feedsApi } from '../../services/api';
import { readableSubscriptionUrl } from '../../utils/subscriptionTask';

export default function AddFeedDialog({ onAddFeed, onClose }) {
  const { t } = useTranslation();
  const dialog = useRef(null);
  const [newFeedUrl, setNewFeedUrl] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const element = dialog.current;
    element.showModal();
    element.querySelector('input').focus();
    return () => element.close();
  }, []);

  const handleAddFeed = async (e) => {
    e.preventDefault();
    if (!newFeedUrl.trim()) return;

    setLoading(true);
    setError('');
    try {
      const response = await feedsApi.create({ rss_url: newFeedUrl.trim(), asynchronous: true });
      onAddFeed(response.data);
      onClose();
    } catch (err) {
      setError(err.message || t('feed.addFailed'));
    } finally {
      setLoading(false);
    }
  };

  return (
    <dialog className="add-feed-dialog" ref={dialog} onCancel={onClose} aria-labelledby="add-feed-title">
      <div className="flex items-center justify-between mb-4">
        <h3 id="add-feed-title" className="text-lg font-semibold text-white">{t('feed.addTitle')}</h3>
        <button type="button" aria-label={t('feed.cancel')} onClick={onClose} className="text-zinc-400 hover:text-white">
          <X size={20} />
        </button>
      </div>
      <form onSubmit={handleAddFeed}>
        <input
          type="url" autoComplete="url" autoCapitalize="off" aria-label={t('feed.urlPlaceholder')}
          value={newFeedUrl}
          onChange={(e) => setNewFeedUrl(e.target.value)}
          onPaste={event => { const value = event.clipboardData.getData('text').trim(); if (/^https?:\/\//i.test(value)) { event.preventDefault(); setNewFeedUrl(readableSubscriptionUrl(value)); } }}
          placeholder={t('feed.urlPlaceholder')}
          className="w-full bg-zinc-800 border border-zinc-700 rounded-lg px-4 py-2.5 text-sm text-white focus:outline-none focus:border-indigo-500 mb-3"
          required
        />
        {error && <p role="alert" className="text-red-400 text-xs mb-3">{error}</p>}
        <div className="flex gap-3">
          <button
            type="button"
            onClick={onClose}
            className="flex-1 py-2 text-zinc-400 hover:text-white text-sm font-medium"
          >
            {t('feed.cancel')}
          </button>
          <button
            type="submit"
            disabled={loading}
            className="flex-1 py-2 bg-indigo-600 hover:bg-indigo-500 text-white rounded-lg text-sm font-medium disabled:opacity-50"
          >
            {loading ? t('feed.adding') : t('feed.addFeed')}
          </button>
        </div>
      </form>
    </dialog>
  );
}
