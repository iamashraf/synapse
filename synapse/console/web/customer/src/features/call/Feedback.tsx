import { useRef, useState } from 'react';
import { t, type MsgKey } from '../../messages';
import { Btn } from '../../ui/parts';

export function Feedback({ onSend, onSkip }: { onSend: (rating: number, comment: string) => Promise<void>; onSkip: () => void }) {
  const [rating, setRating] = useState(0);
  const note = useRef<HTMLTextAreaElement>(null);
  const submit = (e: { preventDefault: () => void }) => {
    e.preventDefault();
    if (rating > 0) void onSend(rating, note.current?.value ?? '');
  };
  return (
    <form onSubmit={submit}>
      <fieldset className="rate">
        <legend>{t('fb_legend')}</legend>
        <div className="opts">
          {[1, 2, 3, 4, 5].map((i) => (
            <label key={i}>
              <input type="radio" name="rate" value={i} checked={rating === i} onChange={() => { setRating(i); }} />
              <span>{i}</span>
              <span className="hint">{t(`fb_${String(i) as '1'}` as MsgKey)}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <div className="comp flush">
        <label htmlFor="fbn">{t('fb_note')}</label>
        <textarea className="in" id="fbn" rows={2} maxLength={500} ref={note} />
        <div className="row">
          <button type="submit" className="btn primary" aria-disabled={rating === 0 || undefined}>{t('fb_send')}</button>
          <Btn onClick={onSkip}>{t('fb_skip')}</Btn>
        </div>
      </div>
    </form>
  );
}
