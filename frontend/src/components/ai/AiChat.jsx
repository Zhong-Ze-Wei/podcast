import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowDown, ArrowRight, ArrowUp, ArrowUpRight, AudioLines, BookOpen, ChevronDown, Square, Copy, Headphones, MessageSquare, RotateCcw, X } from 'lucide-react';
import { searchApi } from '../../services/api';
import '../views/research-studio.css';

function timestamp(seconds) {
  if (seconds == null) return '';
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
}

function inline(text, lookup, onPreview) {
  return text.split(/(\[\d+\]|\*\*[^*]+\*\*|`[^`]+`)/g).map((part, i) => {
    const match = /^\[(\d+)\]$/.exec(part);
    const citation = match && lookup.get(match[1]);
    if (citation) return <button type="button" key={i} className="research-inline-cite" onClick={() => onPreview(citation)} title={citation.title}>{match[1]}</button>;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) return <strong key={i}>{part.slice(2, -2)}</strong>;
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) return <code key={i}>{part.slice(1, -1)}</code>;
    return part;
  });
}

function ReplyText({ content, lookup, onPreview }) {
  const blocks = [];
  for (const line of content.split('\n')) {
    if (!line.trim()) { blocks.push({ type: 'space' }); continue; }
    const heading = /^#{1,6}\s+(.+)/.exec(line);
    const bullet = /^(\s*)([-*+]|\d+[.)])\s+(.+)/.exec(line);
    if (heading) {
      blocks.push({ type: 'heading', text: heading[1] });
    } else if (bullet) {
      const type = /\d/.test(bullet[2]) ? 'ol' : 'ul';
      const previous = blocks.at(-1);
      if (previous?.type === type) previous.items.push(bullet[3]);
      else blocks.push({ type, items: [bullet[3]], start: parseInt(bullet[2], 10) || 1 });
    } else if (blocks.at(-1)?.type === 'text') {
      blocks.at(-1).text += '\n' + line;
    } else blocks.push({ type: 'text', text: line });
  }
  return blocks.map((block, i) => {
    const Tag = block.type;
    if (Tag === 'heading') return <h3 key={i}>{inline(block.text, lookup, onPreview)}</h3>;
    if (Tag === 'ul' || Tag === 'ol') return <Tag key={i} start={Tag === 'ol' ? block.start : undefined}>{block.items.map((line, n) => <li key={n}>{inline(line, lookup, onPreview)}</li>)}</Tag>;
    if (Tag === 'text') return <p key={i}>{inline(block.text, lookup, onPreview)}</p>;
    return null;
  });
}

function Message({ message, onPreview, onRetry, deck }) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  if (message.role === 'user') return <div className="research-user-turn"><p>{message.content}</p></div>;
  const lookup = new Map((message.citations || []).map(c => [String(c.index), c]));
  const used = new Set([...message.content.matchAll(/\[(\d+)\]/g)].map(match => match[1]));
  const cited = [...lookup.values()].filter(source => used.has(String(source.index)));
  const extra = [...lookup.values()].filter(source => !used.has(String(source.index)));
  const copy = async () => {
    try { await navigator.clipboard.writeText(message.content); setCopied(true); }
    catch { setCopied(false); }
  };
  const list = sources => <div className="research-evidence-list">{sources.map(source => (
    <button key={source.index} type="button" className="research-evidence-card" onClick={() => onPreview(source)}>
      <span className="research-source-number">{source.index}</span>
      <span className="research-evidence-text"><strong>{source.title || t('research.source')}</strong><small>{[source.feed, timestamp(source.start) || source.published].filter(Boolean).join(' · ')}</small></span>
      <ArrowUpRight size={15} />
    </button>
  ))}</div>;
  return <article className="research-reply">
    <header><span className="research-mark"><AudioLines size={17} /></span><strong>{t('research.answer')}</strong></header>
    {message.content && <div className="research-reply-prose"><ReplyText content={message.content} lookup={lookup} onPreview={onPreview} /></div>}
    {message.pending && <div className="research-turn-state" role="status"><span className="studio-index-dot" />
      {t(message.content ? 'research.writing' : message.citations.length ? 'research.reading' : 'research.retrieving')}</div>}
    {!message.pending && <>
      {message.incomplete && <p className="research-turn-state" role="status">{message.stopped ? t('research.stopped') : message.error || t('research.failed')}</p>}
      {cited.length > 0 && <section className="research-evidence">
        <h3><BookOpen size={15} />{t('research.cited', { count: cited.length })}</h3>{list(cited)}
      </section>}
      {extra.length > 0 && <details className="research-extra"><summary><BookOpen size={15} />{t('research.retrieved', { count: extra.length })}<ChevronDown size={14} /></summary>{list(extra)}</details>}
      <footer className="research-answer-actions">
        {message.content && <button type="button" className="studio-control" onClick={copy}><Copy size={14} />{t(copied ? 'research.copied' : 'research.copy')}</button>}
        {onRetry && message.incomplete && <button type="button" className="studio-control" onClick={onRetry}><RotateCcw size={14} />{t('research.retry')}</button>}
        {deck && onRetry && !message.incomplete && <button type="button" className="studio-control" onClick={deck}><MessageSquare size={14} />{t('research.followUp')}</button>}
      </footer>
    </>}
  </article>;
}

function getDraft(key, initialPrompt) {
  if (!key) return { messages: [], text: initialPrompt || '' };
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || 'null');
    if (Array.isArray(saved?.messages)) return { messages: saved.messages, text: saved.text || (saved.messages.length ? '' : initialPrompt || '') };
  } catch { /* no storage */ }
  return { messages: [], text: initialPrompt || '' };
}

function storeDraft(key, messages, text) {
  if (!key) return;
  try {
    const safe = messages.slice(-30).map(m => m.pending ? { ...m, pending: false, incomplete: true, stopped: true } : m);
    sessionStorage.setItem(key, JSON.stringify({ messages: safe, text }));
  } catch { /* no storage */ }
}

export default function AiChat({
  scope = {}, quickQuestions = [], placeholder, onCitation, onOpenSource,
  emptyHint, emptyTitle, scopeLabel, storageKey, initialPrompt, className = '', dense = false, workbench = false,
}) {
  const { t } = useTranslation();
  const [initial] = useState(() => getDraft(storageKey, initialPrompt));
  const [messages, setMessages] = useState(initial.messages);
  const [text, setText] = useState(initial.text);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState(null);
  const [atBottom, setAtBottom] = useState(true);
  const scrollRef = useRef(null);
  const draftRef = useRef(null);
  const abortRef = useRef(null);
  const dialogRef = useRef(null);
  const pinned = useRef(true);
  const opener = useRef(null);
  const live = useRef(true);
  const saveRef = useRef({ messages, text });
  saveRef.current = { messages, text };

  function scrollToBottom() {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }

  useEffect(() => {
    live.current = true;
    const save = () => storeDraft(storageKey, saveRef.current.messages, saveRef.current.text);
    window.addEventListener('pagehide', save);
    return () => { live.current = false; abortRef.current?.abort(); save(); window.removeEventListener('pagehide', save); };
  }, [storageKey]);
  useEffect(() => {
    const timer = setTimeout(() => storeDraft(storageKey, messages, text), 300);
    return () => clearTimeout(timer);
  }, [storageKey, messages, text]);
  useLayoutEffect(() => { if (pinned.current) scrollToBottom(); }, [messages]);
  useLayoutEffect(() => {
    const field = draftRef.current;
    if (!field || !workbench) return;
    field.style.height = 'auto';
    field.style.height = Math.min(field.scrollHeight, 156) + 'px';
  }, [text, workbench]);

  async function ask(value, retry = false) {
    const question = (value || '').trim();
    if (!question || question.length > 4000 || abortRef.current) return;
    const previous = retry ? messages.slice(0, -2) : messages;
    const history = previous.flatMap((m, n) => {
      if (!m.content || m.pending || m.incomplete || (m.role === 'user' && (previous[n + 1]?.incomplete || previous[n + 1]?.pending))) return [];
      return [{ role: m.role, content: m.content }];
    }).slice(-8);
    const assistant = { role: 'assistant', content: '', citations: [], pending: true };
    setMessages([...previous, { role: 'user', content: question }, assistant]);
    if (!retry) setText('');
    setBusy(true); pinned.current = true; setAtBottom(true);

    const patch = updater => {
      if (!live.current) return;
      setMessages(prev => [...prev.slice(0, -1), updater(prev.at(-1))]);
    };
    const controller = new AbortController();
    abortRef.current = controller;
    let receivedText = false;
    let incomplete = false;
    let error = '';
    try {
      await searchApi.askStream(question, {
        ...scope, history, signal: controller.signal,
        onEvent: (kind, data) => {
          if (kind === 'sources') patch(m => ({ ...m, citations: data.citations || [] }));
          else if (kind === 'delta' && data.text) { receivedText = true; patch(m => ({ ...m, content: m.content + data.text })); }
          else if (kind === 'error') { incomplete = true; error = t('research.failed'); }
        },
      });
      if (!receivedText) incomplete = true;
    } catch {
      incomplete = true;
      if (!controller.signal.aborted && !receivedText) {
        try {
          const response = await searchApi.ask(question, 8, history, scope, controller.signal);
          const result = response?.data || response || {};
          incomplete = !result.answer;
          patch(m => ({ ...m, content: result.answer || '', citations: result.citations || [] }));
        } catch { error = t('research.failed'); }
      } else if (!controller.signal.aborted) error = t('research.interrupted');
    } finally {
      abortRef.current = null;
      patch(m => ({ ...m, pending: false, incomplete: incomplete || controller.signal.aborted, stopped: controller.signal.aborted, error }));
      if (live.current) setBusy(false);
    }
  }

  const seenPrompt = useRef(initialPrompt);
  useEffect(() => {
    if (initialPrompt && initialPrompt !== seenPrompt.current) setText(initialPrompt);
    seenPrompt.current = initialPrompt;
  }, [initialPrompt]);

  function openPreview(citation) {
    opener.current = document.activeElement;
    setPreview(citation);
    dialogRef.current?.showModal();
  }

  const composer = <form className="research-composer" onSubmit={event => { event.preventDefault(); ask(text); }}>
    <textarea ref={draftRef} rows={dense || workbench ? 2 : 3} value={text} maxLength={4000}
      aria-label={placeholder || t('research.placeholder')}
      onChange={event => setText(event.target.value)}
      onKeyDown={event => {
        if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
        event.preventDefault(); ask(text);
      }}
      placeholder={messages.length ? t('research.followUpPlaceholder') : placeholder || t('research.placeholder')}
    />
    <div className="research-composer-footer">
      <span className="research-composer-scope">{scopeLabel && <><BookOpen size={14} /><span>{scopeLabel}</span></>}</span>
      <button type={busy ? 'button' : 'submit'} className="research-send" disabled={!busy && !text.trim()}
        aria-label={t(busy ? 'research.stop' : 'research.send')} onClick={busy ? () => abortRef.current?.abort() : undefined}>
        {busy ? <Square size={20} /> : <ArrowUp size={20} />}
      </button>
    </div>
  </form>;

  return <div className={`research-chat ${workbench ? 'research-workbench' : 'research-embedded'} ${dense ? 'research-dense' : ''} ${className}`}>
    {!messages.length ? <div className="research-welcome">
      {workbench ? <><div className="research-logo"><AudioLines size={30} /></div><p className="studio-kicker">{t('research.eyebrow')}</p><h2>{emptyTitle || t('research.welcome')}</h2></> : null}
      {emptyHint && <p className="research-welcome-hint">{emptyHint}</p>}
      {workbench && composer}
      {quickQuestions.length > 0 && <div className="research-quick">
        {quickQuestions.map(q => <button key={q} type="button" className="studio-control" onClick={() => ask(q)}>{q}<ArrowRight size={15} /></button>)}
      </div>}
    </div> : <>
      <div ref={scrollRef} className="research-thread custom-scrollbar" onScroll={() => {
        const el = scrollRef.current;
        if (!el) return;
        pinned.current = el.scrollHeight - el.clientHeight - el.scrollTop < 90;
        setAtBottom(pinned.current);
      }} aria-label={t('research.conversation')}>
        <div className="research-transcript">
          {messages.map((m, i) => <Message key={i} message={m} onPreview={openPreview}
            onRetry={i === messages.length - 1 && !busy ? () => ask(messages[i - 1]?.content, true) : null}
            deck={() => draftRef.current?.focus()}
          />)}
        </div>
      </div>
      {!atBottom && <button type="button" className="studio-control research-jump" onClick={() => { pinned.current = true; scrollToBottom(); }}><ArrowDown size={14} />{t('research.jump')}</button>}
    </>}
    {(!workbench || messages.length > 0) && <div className="research-composer-dock">{composer}</div>}
    <dialog className="studio-dialog research-source-preview" ref={dialogRef} onClose={() => opener.current?.focus()}>
      <header><h2>{t('research.source')}</h2><button className="studio-control studio-icon" type="button" aria-label={t('dailyReader.close')} onClick={() => dialogRef.current.close()}><X size={18} /></button></header>
      {preview && <div className="research-source-content">
        <p className="studio-kicker">{[preview.feed, preview.published, timestamp(preview.start)].filter(Boolean).join(' · ')}</p>
        <h3>{preview.title}</h3>
        {preview.snippet && <blockquote>{preview.snippet}</blockquote>}
        <div className="research-source-actions">
          {onCitation && <button type="button" className="studio-primary" onClick={() => { dialogRef.current.close(); onCitation(preview); }}>
            {preview.episode_id && preview.start != null ? <><Headphones size={16} />{t('research.playAt', { time: timestamp(preview.start) })}</> : <>{t('research.openSource')}<ArrowUpRight size={16} /></>}
          </button>}
          {onOpenSource && preview.episode_id && preview.start != null && <button type="button" className="studio-control" onClick={() => { dialogRef.current.close(); onOpenSource(preview); }}>{t('research.openSource')}<ArrowUpRight size={15} /></button>}
        </div>
      </div>}
    </dialog>
  </div>;
}
