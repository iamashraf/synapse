import { useId, useState } from 'react';
import { endpoints, isApiError, request, type HandBackBody, type HandBackMood, type HandBackTopic } from '@/api';
import { Banner, Button, Dialog, DialogBody, DialogFooter, RadioGroup } from '@/ui';
import { messages } from './messages';
import { usePendingReplies } from './queries';
import { useEnd } from './useEnd';

const m = messages.handBack;
type Disposition = HandBackBody['disposition'];
const dispositions = ['resolved', 'callback_needed', 'no_answer'] as const;
const topics = Object.keys(m.topics) as HandBackTopic[];
const moods = Object.keys(m.moods) as HandBackMood[];

interface HandBackDialogProps {
  readonly open: boolean;
  readonly eid: string;
  readonly onClose: () => void;
  /** The server saved the summary and the outcome: `presence` is where the person goes now (no wrap-up). */
  readonly onHandedBack: (presence: string) => void;
}

function problemOf(error: unknown) {
  const status = isApiError(error) ? error.status : undefined;
  return status === 409 ? messages.call.endFailed : status === 422 ? m.invalid : m.failed;
}

/** The one way to hand a call back: a closed summary (fixed codes only) the assistant reads, and the outcome, in one request. */
export function HandBackDialog({ open, eid, onClose, onHandedBack }: HandBackDialogProps) {
  const end = useEnd(eid);
  const close = () => { if (!end.isPending) { end.reset(); onClose(); } };
  /** A refusal or a lost answer may follow a hand-back that did go through (a retry then gets 409): if the call is no longer ours, leave it. */
  const reconcile = () => {
    request(endpoints.agentMine).then((mine) => { if (mine.open === null) onHandedBack(mine.presence ?? 'ready'); }, () => undefined);
  };
  const send = (body: HandBackBody) => {
    if (end.isPending) return;
    end.mutate(body, {
      onSuccess: (ack) => { onHandedBack(ack.presence ?? 'ready'); },
      onError: (error) => { if (!isApiError(error) || error.status !== 422) reconcile(); },
    });
  };
  return (
    <Dialog open={open} onClose={close} title={m.title}>
      <HandBackForm pending={end.isPending} problem={end.isError ? problemOf(end.error) : undefined} onSubmit={send} onClose={close} />
    </Dialog>
  );
}

interface FormProps {
  readonly pending: boolean;
  readonly problem: { readonly title: string; readonly body: string } | undefined;
  readonly onSubmit: (body: HandBackBody) => void;
  readonly onClose: () => void;
}

function TopicGroup({ legend, hint, picked, onToggle }: { readonly legend: string; readonly hint: string; readonly picked: readonly HandBackTopic[]; readonly onToggle: (t: HandBackTopic, on: boolean) => void }) {
  return (
    <fieldset className="desk-hb-topics" aria-describedby={hint}>
      <legend className="sm">{legend}</legend>
      {topics.map((t) => (
        <label key={t} className="desk-hb-option">
          <input type="checkbox" checked={picked.includes(t)} onChange={(e) => { onToggle(t, e.target.checked); }} /> {m.topics[t]}
        </label>
      ))}
    </fieldset>
  );
}

function HandBackForm({ pending, problem, onSubmit, onClose }: FormProps) {
  const [disposition, setDisposition] = useState<Disposition | null>(null);
  const [done, setDone] = useState<readonly HandBackTopic[]>([]);
  const [todo, setTodo] = useState<readonly HandBackTopic[]>([]);
  const [mood, setMood] = useState<HandBackMood>('calm');
  const [identity, setIdentity] = useState<'yes' | 'no' | null>(null);
  const lost = usePendingReplies().at(-1);
  const ids = { disposition: useId(), mood: useId(), identity: useId(), hint: useId() };
  // A topic sits in one list only: ticking it in one list takes it out of the other.
  const toggle = (into: 'done' | 'todo') => (t: HandBackTopic, on: boolean) => {
    const [setIn, setOut] = into === 'done' ? [setDone, setTodo] : [setTodo, setDone];
    setIn((list) => (on ? [...list.filter((x) => x !== t), t] : list.filter((x) => x !== t)));
    if (on) setOut((list) => list.filter((x) => x !== t));
  };
  const reason = pending ? undefined : disposition === null ? m.pickDisposition : identity === null ? m.pickIdentity : undefined;
  const submit = () => {
    if (disposition === null || identity === null) return;
    onSubmit({ disposition, done, todo, mood, identity_checked: identity === 'yes' });
  };
  return (
    <>
      <DialogBody>
        <p>{m.lead}</p>
        <p className="sm">{m.consequence}</p>
        {lost && <Banner tone="warning" role="alert" title={messages.wrapup.replyLost}><q>{lost.text}</q></Banner>}
        {problem && <Banner tone="danger" role="alert" title={problem.title}>{problem.body}</Banner>}
        <div className="col g3">
          <div className="col g1">
            <span className="sm" id={ids.disposition}>{m.disposition}</span>
            <RadioGroup labelledBy={ids.disposition} value={disposition} onChange={setDisposition} options={dispositions.map((d) => ({ value: d, label: m.dispositions[d] }))} />
          </div>
          <p className="xs muted" id={ids.hint}>{m.bothHint}</p>
          <div className="desk-hb-lists">
            <TopicGroup legend={m.done} hint={ids.hint} picked={done} onToggle={toggle('done')} />
            <TopicGroup legend={m.todo} hint={ids.hint} picked={todo} onToggle={toggle('todo')} />
          </div>
          <div className="col g1">
            <span className="sm" id={ids.mood}>{m.mood}</span>
            <RadioGroup labelledBy={ids.mood} value={mood} onChange={setMood} options={moods.map((x) => ({ value: x, label: m.moods[x] }))} />
          </div>
          <div className="col g1">
            <span className="sm" id={ids.identity}>{m.identity}</span>
            <RadioGroup labelledBy={ids.identity} value={identity} onChange={setIdentity} options={(['yes', 'no'] as const).map((x) => ({ value: x, label: m.yesNo[x] }))} />
          </div>
        </div>
        {pending && <p role="status" className="sm">{m.busy}</p>}
      </DialogBody>
      <DialogFooter>
        <Button {...(pending ? { disabledReason: m.busy } : {})} onClick={onClose}>{m.keep}</Button>
        <Button variant="primary" loading={pending} {...(reason === undefined ? {} : { disabledReason: reason })} onClick={submit}>{pending ? m.busy : m.confirm}</Button>
      </DialogFooter>
    </>
  );
}
