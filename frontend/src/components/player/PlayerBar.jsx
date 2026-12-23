import React, { useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Play, Pause, RotateCcw, RotateCw, Volume2, AudioLines, ChevronDown, BookOpen, X } from 'lucide-react';

const formatTime = seconds => {
  const value = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  const h = Math.floor(value / 3600);
  const m = Math.floor(value % 3600 / 60);
  const s = value % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
};

export default function PlayerBar({ episode, isPlaying, onPlayPause, onSeek, audioRef, onEpisode, onStop }) {
  const { t } = useTranslation();
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [volume, setVolume] = useState(0.7);
  const [rate, setRate] = useState(1);
  const sheet = useRef(null);
  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;
    const time = () => setCurrentTime(audio.currentTime);
    const metadata = () => setDuration(Number.isFinite(audio.duration) ? audio.duration : episode?.duration || 0);
    const ended = () => onPlayPause(false);
    audio.addEventListener('timeupdate', time);
    audio.addEventListener('durationchange', metadata);
    audio.addEventListener('ended', ended);
    return () => { audio.removeEventListener('timeupdate', time); audio.removeEventListener('durationchange', metadata); audio.removeEventListener('ended', ended); };
  }, [audioRef, onPlayPause, episode?.duration]);
  useEffect(() => { setCurrentTime(0); setDuration(0); }, [episode?.id]);
  useEffect(() => {
    if (!audioRef.current) return;
    audioRef.current.defaultPlaybackRate = rate;
    audioRef.current.playbackRate = rate;
  }, [audioRef, rate, episode?.id]);
  useEffect(() => { if (audioRef.current) audioRef.current.volume = volume; }, [audioRef, volume]);
  if (!episode) return null;
  const skip = seconds => onSeek(Math.max(0, Math.min(duration, currentTime + seconds)));
  const feed = episode.feed_title || episode.feed?.title;
  const seek = <div className="player-seek">
    <span>{formatTime(currentTime)}</span>
    <input type="range" aria-label={t('ui.playbackPosition')} aria-valuetext={formatTime(currentTime)}
      min="0" max={duration || 0} step="1" value={Math.min(currentTime, duration)} disabled={!duration}
      onChange={event => onSeek(Number(event.target.value))} />
    <span>{formatTime(duration)}</span>
  </div>;
  const controls = <div className="player-controls">
    <button type="button" onClick={() => skip(-15)} aria-label={t('ui.back15Seconds')} disabled={!duration}><RotateCcw size={21} /><small>15</small></button>
    <button type="button" onClick={() => onPlayPause(!isPlaying)} className="player-play" aria-label={isPlaying ? t('ui.pausePlayback') : t('ui.resumePlayback')}>
      {isPlaying ? <Pause size={21} fill="currentColor" stroke="none" /> : <Play size={21} fill="currentColor" stroke="none" />}
    </button>
    <button type="button" onClick={() => skip(30)} aria-label={t('ui.forward30Seconds')} disabled={!duration}><RotateCw size={21} /><small>30</small></button>
  </div>;
  return <>
    <section className="player-bar" aria-label={t('ui.audioPlayer')} style={{ '--played': `${duration ? Math.min(100, currentTime * 100 / duration) : 0}%` }}>
      <button type="button" className="player-title" aria-label={t('mobile.expand', { title: episode.title })} onClick={() => sheet.current?.showModal()}>
        <span className="player-cover"><AudioLines size={22} /></span>
        <span className="track-text"><strong>{episode.title}</strong><span>{feed || formatTime(currentTime)}</span></span>
      </button>
      {controls}
      {seek}
      <label className="player-volume"><Volume2 size={18} aria-hidden="true" /><input type="range" aria-label={t('ui.volume')} min="0" max="1" step="0.05" value={volume} onChange={event => setVolume(Number(event.target.value))} /></label>
    </section>
    <dialog ref={sheet} className="phone-sheet now-playing" aria-labelledby="player-track"
      onClick={event => { if (event.target === sheet.current) sheet.current.close(); }}>
      <div>
        <header>
          <button type="button" onClick={() => sheet.current.close()} aria-label={t('mobile.minimize')}><ChevronDown /></button>
          <span>{t('mobile.playing')}</span>
          <button type="button" onClick={() => { sheet.current.close(); onStop(); }} aria-label={t('mobile.stop')}><X size={21} /></button>
        </header>
        <div className="track-poster" aria-hidden="true"><AudioLines size={52} /></div>
        <h2 id="player-track">{episode.title}</h2>
        {feed && <p>{feed}</p>}
        {seek}
        {controls}
        <div className="track-extras">
          <label>
            <select value={rate} aria-label={t('mobile.speed')} onChange={event => setRate(Number(event.target.value))}>
              {[0.75, 1, 1.25, 1.5, 1.75, 2].map(value => <option key={value} value={value}>{value}×</option>)}
            </select>
          </label>
          <button type="button" onClick={() => { sheet.current.close(); onEpisode(episode.id); }}><BookOpen size={17} />{t('mobile.openEpisode')}</button>
        </div>
      </div>
    </dialog>
  </>;
}
