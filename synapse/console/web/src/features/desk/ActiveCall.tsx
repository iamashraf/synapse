import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError, type AcceptHandoff } from '@/api';
import { isCallLiveStale, useCallLive } from '@/live';
import { Banner, Button, ConfirmDialog, ErrorState, Field, Panel, Pill, SkeletonRows, Transcript, type Turn } from '@/ui';
import { messages as m } from './messages';
import { useAside, useCallTranscript, usePendingReplies, useSetPendingReplies } from './queries';
import { deskTestIds } from './testIds';
import { VoiceError, type JoinAside, type JoinVoice, type VoiceSession } from './voice';
import { useSay } from './useSay';
import { useEnd, useEndCall } from './useEnd';
import { HandBackDialog } from './HandBackDialog';
import { TransferDialog } from './TransferDialog';

interface ActiveCallProps {
  readonly callId: string;
  readonly handoff: AcceptHandoff;
  readonly joinVoice: JoinVoice;
  /** Joins a supervisor's whisper, listen only. Absent: the desk does not look for one. */
  readonly joinAside?: JoinAside;
  readonly onWrapUp: () => void;
  /** Handed back with the summary: the outcome is saved, `presence` is where the person goes now. The desk leaves the call. */
  readonly onHandedBack: (presence: string) => void;
  /** The agent holds desk.transfer. Absent: no Transfer control. */
  readonly canTransfer?: boolean;
  /** The call moved to another queue: `name` is that queue's name, or null when the server did not say. The desk goes to wrap-up. */
  readonly onTransferred?: (name: string | null) => void;
}

function historyTurns(handoff: AcceptHandoff): Turn[] {
  return handoff.kind === 'chat' ? handoff.history.map((line) => ({ at: line.ts, who: line.role, text: line.text })) : [];
}

function Voice({ handoff, joinVoice, onJoined }: { readonly handoff: Extract<AcceptHandoff, { kind: 'voice' }>; readonly joinVoice: JoinVoice; readonly onJoined: (joined: boolean) => void }) {
  const session = useRef<VoiceSession | undefined>(undefined);
  const [state, setState] = useState<'idle' | 'joining' | 'joined'>('idle');
  const [muted, setMuted] = useState(false);
  const [problem, setProblem] = useState<{ title: string; body: string } | undefined>();
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; void session.current?.leave(); session.current = undefined; };
  }, []);
  useEffect(() => { onJoined(state === 'joined'); }, [state, onJoined]);
  const join = () => {
    if (handoff.wsUrl === undefined) { setProblem(m.call.voiceNotConfigured); return; }
    setState('joining');
    setProblem(undefined);
    // The LiveKit address comes from the server's accept answer, never from this page.
    joinVoice(handoff.wsUrl, handoff.token, () => { session.current = undefined; setState('idle'); setProblem(m.call.joinLost); }).then(
      (joined) => {
        if (!mounted.current) { void joined.leave(); return; }
        session.current = joined; setMuted(false); setState('joined');
      },
      (error: unknown) => {
        if (!mounted.current) return;
        setState('idle');
        setProblem(error instanceof VoiceError && error.reason === 'denied' ? m.call.joinDenied : m.call.joinFailed);
      },
    );
  };
  const leave = () => { void session.current?.leave().finally(() => { session.current = undefined; setState('idle'); }); };
  const toggleMute = () => {
    const next = !muted;
    session.current?.setMuted(next).then(() => { setMuted(next); setProblem(undefined); }, () => { setProblem(m.call.muteFailed); });
  };
  return (
    <Panel title={m.call.voiceTitle}>
      <div className="col g3">
        {problem && <Banner tone="danger" title={problem.title}>{problem.body}</Banner>}
        <div className="row g2">
          {state === 'joined' ? (
            <>
              <Button icon={muted ? 'mic-off' : 'mic'} aria-pressed={muted} onClick={toggleMute}>{m.call.mute}</Button>
              <Button onClick={leave}>{m.call.leaveAudio}</Button>
            </>
          ) : (
            <>
              <Button variant="primary" icon="mic" loading={state === 'joining'} onClick={join}>{state === 'joining' ? m.call.joining : m.call.joinAudio}</Button>
              <span className="xs muted">{m.call.joinNeeds}</span>
            </>
          )}
          <span role="status">{state === 'joined' ? (muted ? m.call.muted : m.call.joined) : ''}</span>
        </div>
      </div>
    </Panel>
  );
}

/** Hears a supervisor's whisper while one is open: joins the aside room subscribe-only, leaves when it closes or the call goes. */
function Aside({ join }: { readonly join: JoinAside }) {
  const token = useAside(true).data?.aside ?? null;
  const key = token === null ? null : `${token.wsUrl}\n${token.token}`;
  // The banner follows the audio, not the token: a failed or dropped join says so and offers a rejoin.
  const [attempt, setAttempt] = useState(0);
  const [lost, setLost] = useState<string | null>(null);
  const tryKey = `${key ?? ''}#${String(attempt)}`;
  const heard = lost !== tryKey;
  useEffect(() => {
    if (token === null) return;
    let session: { leave: () => Promise<void> } | undefined;
    let stale = false;
    join(token.wsUrl, token.token, () => { session = undefined; if (!stale) setLost(tryKey); }).then((s) => { if (stale) void s.leave(); else session = s; }, () => { if (!stale) setLost(tryKey); });
    return () => { stale = true; void session?.leave(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the join belongs to the token, not to its object identity
  }, [key, join, attempt, tryKey]);
  if (token === null) return null;
  return heard
    ? <Banner tone="ai" role="status" title={m.call.whispering} />
    : <Banner tone="warning" role="alert" title={m.call.whisperLost.title} action={<Button size="sm" onClick={() => { setAttempt((n) => n + 1); }}>{m.call.whisperLost.rejoin}</Button>}>{m.call.whisperLost.body}</Banner>;
}

/** `persons`: how many person lines the polled transcript holds (undefined until it is read). A reply is Sent only once it shows there:
 *  the server can still drop a taken reply (the call moved on), and the wrap-up says so. */
function ReplyBox({ eid, callId, persons }: { readonly eid: string; readonly callId: string; readonly persons: number | undefined }) {
  const [text, setText] = useState('');
  const [sentNote, setSentNote] = useState(false);
  const say = useSay(eid);
  const client = useQueryClient();
  const pending = usePendingReplies();
  const setPending = useSetPendingReplies();
  useEffect(() => {
    if (persons !== undefined && pending.some((p) => persons > p.after)) setPending((all) => all.filter((p) => persons <= p.after));
  }, [persons, pending, setPending]);
  const submit = (event: SyntheticEvent) => {
    event.preventDefault();
    if (text.trim() === '' || say.isPending) return;
    setSentNote(false);
    const at = persons;
    say.mutate(text, { onSuccess: () => {
      // an unread transcript gives no count: the reply then stays pending, so a wrap-up warns rather than a false Sent
      setPending((all) => [...all, { text, after: (at ?? Number.MAX_SAFE_INTEGER) + all.length }]);
      setText('');
      setSentNote(true);
      void client.invalidateQueries({ queryKey: apiQuery(endpoints.call, { params: { id: callId } }).queryKey });
    } });
  };
  const lost = say.error && isApiError(say.error) && say.error.status === 409;
  return (
    <Panel title={m.reply.label}>
      <form className="col g3" onSubmit={submit} data-testid={deskTestIds.reply}>
        {say.isError && <Banner tone="danger" title={(lost ? m.reply.notYours : m.reply.failed).title}>{(lost ? m.reply.notYours : m.reply.failed).body}</Banner>}
        <Field label={m.reply.label} hint={m.reply.hint}>
          {(control) => (
            <textarea {...control} rows={3} value={text} maxLength={m.reply.max} autoComplete="off" onChange={(e) => { setText(e.target.value); }} />
          )}
        </Field>
        <div className="row g2">
          <Button type="submit" variant="primary" loading={say.isPending}>{say.isPending ? m.reply.sending : m.reply.send}</Button>
          <span className="xs muted">{m.reply.count(text.length, m.reply.max)}</span>
          <span role="status" className="xs">{!sentNote ? '' : pending.length > 0 ? m.reply.onItsWay : m.reply.sent}</span>
        </div>
      </form>
    </Panel>
  );
}

/** The call you took: the live transcript, the way to answer, and the way out to wrap-up. Nothing here is stored in the browser. */
export function ActiveCall({ callId, handoff, joinVoice, joinAside, onWrapUp, onHandedBack, canTransfer = false, onTransferred }: ActiveCallProps) {
  // The call's own live stream carries the transcript; the 2.5 s re-read runs only while it has no snapshot (down or not yet open).
  // The stream closes itself on call.ended; a call that ends while it is down stops it after the bounded retries.
  const live = useCallLive(callId, true);
  const revoked = live.status === 'revoked';
  const detail = useCallTranscript(callId, live.turns === undefined && !revoked);
  const fallback = historyTurns(handoff);
  const ended = detail.data?.state === 'ended' || live.status === 'ended';
  const end = useEnd(handoff.eid);
  const endCall = useEndCall(handoff.eid);
  const [ending, setEnding] = useState(false);
  const [handingBack, setHandingBack] = useState(false);
  const [transferring, setTransferring] = useState(false);
  const [audioOn, setAudioOn] = useState(false);
  // A failed read of the call's record leaves the rest to the server, which refuses a call that cannot move.
  const connected = handoff.kind !== 'voice' || audioOn || handoff.state === 'live';
  const notLive = ended ? m.transfer.notLive : !connected ? m.transfer.joinFirst : detail.isPending ? m.transfer.connecting : undefined;
  const turns: readonly Turn[] = live.turns ?? (detail.data ? detail.data.transcript.filter((t) => t.final !== false) : fallback);
  const haveLines = live.turns !== undefined || detail.data !== undefined;
  const kind = handoff.kind === 'voice' ? m.call.voice : m.call.chat;
  return (
    <section className="col g4 desk-active" data-testid={deskTestIds.active} aria-label={m.call.title}>
      <Panel title={`${m.call.title}: ${kind}`}>
        <div className="row g2">
          <Pill tone={ended ? 'unverified' : 'live'}>{ended ? m.call.ended : m.call.live}</Pill>
          {!ended && <Button loading={end.isPending} onClick={() => { if (!end.isPending) end.mutate(undefined, { onSuccess: onWrapUp }); }}>{end.isPending ? m.call.ending : m.call.end}</Button>}
          {!ended && <Button data-testid={deskTestIds.handBack} onClick={() => { setHandingBack(true); }}>{m.call.endWithSummary}</Button>}
          {!ended && <Button variant="danger" data-testid={deskTestIds.endCall} {...(connected ? {} : { disabledReason: m.endCall.joinFirst, reasonAs: 'tooltip' as const })} onClick={() => { setEnding(true); }}>{m.call.endCall}</Button>}
          {canTransfer && <Button icon="users" data-testid={deskTestIds.transfer} {...(notLive === undefined ? {} : { disabledReason: notLive })} onClick={() => { setTransferring(true); }}>{m.transfer.open}</Button>}
          <Button variant={ended ? 'primary' : 'default'} onClick={onWrapUp}>{m.call.wrapUp}</Button>
        </div>
        {end.isError && <Banner tone="danger" role="alert" title={m.call.endFailed.title}>{m.call.endFailed.body}</Banner>}
      </Panel>
      <ConfirmDialog
        open={ending}
        tone="danger"
        title={m.endCall.title}
        consequence={m.endCall.consequence}
        confirmLabel={m.endCall.confirm}
        busy={endCall.isPending}
        problem={endCall.isError && <Banner tone="danger" role="alert" title={m.endCall.failed.title}>{m.endCall.failed.body}</Banner>}
        onConfirm={() => { endCall.mutate(undefined, { onSuccess: () => { setEnding(false); onWrapUp(); } }); }}
        onCancel={() => { if (!endCall.isPending) { endCall.reset(); setEnding(false); } }}
      />
      <HandBackDialog open={handingBack} eid={handoff.eid} onClose={() => { setHandingBack(false); }} onHandedBack={onHandedBack} />
      {canTransfer && <TransferDialog open={transferring} ended={ended} eid={handoff.eid} onClose={() => { setTransferring(false); }} onTransferred={(name) => { setTransferring(false); onTransferred?.(name); }} />}
      {handoff.kind === 'voice' && <Voice handoff={handoff} joinVoice={joinVoice} onJoined={setAudioOn} />}
      {handoff.kind === 'voice' && !ended && joinAside && <Aside join={joinAside} />}
      <Panel title={m.call.transcriptTitle}>
        <p className="xs muted">{m.call.transcriptCaption}</p>
        {handoff.kind === 'chat' && handoff.historyDropped > 0 && <p className="xs muted">{m.call.historyDropped(handoff.historyDropped)}</p>}
        {revoked ? <p className="muted" data-testid={deskTestIds.revoked}>{m.call.revoked}</p> : !haveLines && detail.isPending && fallback.length === 0 ? <SkeletonRows label={m.call.loading} rows={3} /> : !haveLines && detail.isError && fallback.length === 0 ? (
          <ErrorState title={m.call.transcriptFailed.title} onRetry={() => { void detail.refetch(); }}>{m.call.transcriptFailed.body}</ErrorState>
        ) : (
          <>
            {live.turns === undefined && detail.isError && <Banner tone="warning" title={m.call.transcriptFailed.title}>{m.call.transcriptFailed.body}</Banner>}
            <Transcript turns={turns} partials={live.partials} callerSpeaking={live.speaking.caller === true} stale={isCallLiveStale(live)} />
          </>
        )}
      </Panel>
      {handoff.kind === 'chat' ? <ReplyBox eid={handoff.eid} callId={callId} persons={haveLines ? turns.filter((t) => t.who === 'person').length : undefined} /> : <p className="xs muted">{m.reply.voiceOnly}</p>}
    </section>
  );
}
