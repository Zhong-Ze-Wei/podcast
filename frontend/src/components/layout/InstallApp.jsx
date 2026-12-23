import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Download, MoreVertical, PlusSquare, Share, Smartphone, X } from 'lucide-react';
import { publicPath } from '../../utils/publicPath';
import { PHONE_LAYOUT } from '../../utils/mobileBrief';
import useMediaQuery from '../../hooks/useMediaQuery';

// Some browsers dispatch before React finishes checking the user's session.
let installEvent;
window.addEventListener('beforeinstallprompt', event => {
  if (window.matchMedia(PHONE_LAYOUT).matches) {
    event.preventDefault();
    installEvent = event;
  }
});
window.addEventListener('appinstalled', () => { installEvent = null; });

export default function InstallApp() {
  const { t } = useTranslation();
  const dialog = useRef(null);
  const prompt = useRef(false);
  const standalone = useMediaQuery('(display-mode: standalone)');
  const [installed, setInstalled] = useState(false);
  const [platform, setPlatform] = useState(() =>
    /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1) ? 'ios' : 'android');
  useEffect(() => {
    const done = () => setInstalled(true);
    window.addEventListener('appinstalled', done);
    return () => window.removeEventListener('appinstalled', done);
  }, []);
  if (installed || standalone || navigator.standalone) return null;

  async function install() {
    if (prompt.current) return;
    if (installEvent) {
      const event = installEvent;
      installEvent = null;
      prompt.current = true;
      try {
        await event.prompt();
        if ((await event.userChoice)?.outcome === 'accepted') setInstalled(true);
        return;
      } catch {
        // A browser can revoke its one-use event after navigation.
      } finally {
        prompt.current = false;
      }
    }
    dialog.current?.showModal();
  }
  const ios = platform === 'ios';
  return <>
    <button type="button" className="phone-install" aria-label={t('mobile.installTitle')} onClick={install}>
      <Download size={16} /><span>{t('mobile.install')}</span>
    </button>
    <dialog ref={dialog} className="phone-sheet install-sheet" aria-labelledby="install-title"
      onClick={event => { if (event.target === dialog.current) dialog.current.close(); }}>
      <div>
        <header>
          <img src={publicPath('/icon-192.png')} alt="" width="48" height="48" />
          <div><h2 id="install-title">{t('mobile.installTitle')}</h2><p>PodMaster</p></div>
          <button type="button" aria-label={t('ui.close')} onClick={() => dialog.current.close()}><X size={22} /></button>
        </header>
        <div className="install-os">
          {['ios', 'android'].map(key => <button key={key} type="button" aria-pressed={platform === key} onClick={() => setPlatform(key)}>{key === 'ios' ? 'iPhone' : 'Android'}</button>)}
        </div>
        <ol>
          <li><Smartphone size={21} />{t(ios ? 'mobile.safari' : 'mobile.chrome')}</li>
          <li>{ios ? <Share size={21} /> : <MoreVertical size={21} />}{t(ios ? 'mobile.share' : 'mobile.more')}</li>
          <li><PlusSquare size={21} />{t(ios ? 'mobile.addApple' : 'mobile.addAndroid')}</li>
        </ol>
        <p>{t('mobile.installNote')}</p>
      </div>
    </dialog>
  </>;
}
