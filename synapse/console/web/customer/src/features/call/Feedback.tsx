import { useRef, useState } from 'react';
import { t, type MsgKey } from '../../messages';
import { Btn } from '../../ui/parts';

export function Feedback({ onSend, onSkip }: { onSend: (rating: number, comment: string) => Promise<void>; onSkip: () => void }) {
  const [rating, setRating] = useState(0);
  const [asked, setAsked] = useState(false);
  const note = useRef<HTMLTextAreaElement>(null);
  const first = useRef<HTMLInputElement>(null);
  const submit = (e: { preventDefault: () => void }) => {
    e.preventDefault();
    if (rating > 0) void onSend(rating, note.current?.value ?? '');
    else { setAsked(true); first.current?.focus(); }
  };
  return (
    <form onSubmit={submit}>
      <fieldset className="rate">
        <legend>{t('fb_legend')}</legend>
        <div className="opts">
          {[1, 2, 3, 4, 5].map((i) => (
            <label key={i}>
              <input ref={i === 1 ? first : undefined} type="radio" name="rate" value={i} checked={rating === i} onChange={() => { setRating(i); }} />
              <span>{i}</span>
              <span className="hint">{t(`fb_${String(i) as '1'}` as MsgKey)}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <div className="comp flush">
        <label htmlFor="fbn">{t('fb_note')}</label>
        <textarea className="in" id="fbn" rows={2} maxLength={500} ref={note} aria-describedby="fbn-h" />
        <span className="hint" id="fbn-h">{t('fb_store')}</span>
        {asked && rating === 0 ? <p className="hint" role="alert">{t('fb_need_now')}</p> : null}
        <div className="row">
          <button type="submit" className="btn primary" aria-disabled={rating === 0 || undefined} aria-describedby={rating === 0 ? 'fb-need' : undefined}>{t('fb_send')}</button>
          <Btn onClick={onSkip}>{t('fb_skip')}</Btn>
        </div>
        {rating === 0 ? <span className="hint" id="fb-need">{t('fb_need')}</span> : null}
      </div>
    </form>
  );
}
