import { useId, useState } from 'react';
import { isApiError } from '@/api';
import { Banner, Button, Field, formatDateTime, LiquidHeart, Panel, Segmented, UntrustedText, useToast } from '@/ui';
import { messages as m } from './messages';
import { ReviewPill } from './outcome';
import { useReview, type AnswerDetail, type ReviewBody } from './queries';

const MAX = 500;
const options = [{ value: 'correct', label: m.review.correct }, { value: 'incorrect', label: m.review.incorrect }] as const;
const p = m.panel;

/** The supervisor's verdict on one answer. Confirmed, not optimistic. The note is sent once and never read back. */
export function ReviewPanel({ a }: { readonly a: AnswerDetail }) {
  const [verdict, setVerdict] = useState<ReviewBody['verdict'] | ''>('');
  const [note, setNote] = useState('');
  const noteInfo = useId();
  const save = useReview(a.answer_id);
  const toast = useToast();
  const unknown = save.isError && isApiError(save.error) && save.error.code === 'outcome_unknown';
  const submit = () => {
    if (verdict === '' || save.isPending) return;
    save.mutate({ verdict, note }, { onSuccess: () => { setVerdict(''); setNote(''); toast.push({ tone: 'success', title: p.saved }); } });
  };
  return (
    <Panel title={p.title}>
      <form className="col g3 an-form" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        {a.review !== null && (
          <p className="row an-pills sm">
            {p.latest} <ReviewPill review={a.review} />
            {a.review.reviewed_at !== null && <span className="mono">{formatDateTime(a.review.reviewed_at)}</span>}
          </p>
        )}
        {save.isError && (
          <Banner tone={unknown ? 'warning' : 'danger'} role="alert" title={unknown ? p.unknown : p.failed}>
            {isApiError(save.error) && save.error.serverMessage !== undefined ? <UntrustedText text={save.error.serverMessage} srLabel={p.serverMessage} /> : unknown ? p.unknownBody : p.nothingChanged}
          </Banner>
        )}
        <Segmented label={p.verdict} value={verdict} options={options} onChange={setVerdict} />
        <Field label={p.note} hint={p.hint}>
          {(c) => <textarea {...c} aria-describedby={`${c['aria-describedby'] ?? ''} ${noteInfo}`.trim()} className="in an-note" rows={3} value={note} maxLength={MAX} autoComplete="off" onChange={(e) => { setNote(e.target.value); }} />}
        </Field>
        <p className="sm muted" id={noteInfo}><span>{p.count(note.trim().length)}</span>. {p.neverShown}</p>
        <div className="row g2">
          <LiquidHeart pressed={verdict === 'correct'} onChange={(on) => { setVerdict(on ? 'correct' : ''); }} label={p.helpful} />
          <Button type="submit" variant="primary" loading={save.isPending} {...(verdict === '' ? { disabledReason: p.needVerdict } : {})}>{save.isPending ? p.saving : p.save}</Button>
        </div>
      </form>
    </Panel>
  );
}
