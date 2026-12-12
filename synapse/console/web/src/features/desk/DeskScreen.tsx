import { useCallback, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError, request, type AcceptHandoff, type Offer } from '@/api';
import { useCan, useMe } from '@/auth';
import { SOUND_KEYS, useLocalFlag, Banner, Button, ConfirmDialog, DroppedNote, EmptyState, Field, Select, ErrorState, ForbiddenState, matchPath, PageHeader, PanelErrorBoundary, SkeletonRows, useNow, useRouter } from '@/ui';
import { ActiveCall } from './ActiveCall';
import { messages as m } from './messages';
import { OfferCard } from './OfferCard';
import { askForAttention, useOfferAlert } from './offerAlert';
import { presenceNotice } from './presenceError';
import { PresenceToggle, type DeskPresence } from './PresenceToggle';
import { lastBeatSeq, useBeatLimited, useNotePresence, useSetPendingReplies, useOffers, useServerPresence } from './queries';
import { deskTestIds } from './testIds';
import { defaultJoin, defaultJoinAside } from './transport';
import type { JoinAside, JoinVoice } from './voice';
import { WrapUp } from './WrapUp';
import './desk.css';

const awayReasons = ['break', 'meal', 'training', 'meeting'] as const;
type AwayReason = (typeof awayReasons)[number];

interface Taken {
  readonly callId: string;
  readonly handoff: AcceptHandoff;
}

/** The first-seen offers, announced once each to screen readers (derived while rendering, not in an effect). */
function useAnnouncement(offers: readonly Offer[] | undefined): string {
  const [state, setState] = useState<{ readonly seen: ReadonlySet<string>; readonly text: string }>({ seen: new Set(), text: '' });
  if (offers) {
    const fresh = offers.filter((o) => !state.seen.has(o.eid));
    const first = fresh[0];
    if (first) {
      const kind = first.kind === 'voice' ? m.offer.voice : m.offer.chat;
      setState({ seen: new Set([...state.seen, ...fresh.map((o) => o.eid)]), text: m.offers.announce(kind.toLowerCase(), first.priority === 'high') });
    }
  }
  return state.text;
}

const heldStates = ['ready', 'reserved', 'on_call', 'wrap_up'];
/** What the server calls the agent's state, as the desk's three. A held call (reserved, on call, wrap-up) reads as Ready: the heartbeat runs. A state it does not know reads as Offline. */
function presenceOf(server: string | null): DeskPresence {
  if (server === 'not_ready' || server === 'offline') return server;
  return server !== null && heldStates.includes(server) ? 'ready' : 'offline';
}
const awayReasonOf = (value: string | null): AwayReason | undefined => awayReasons.find((r) => r === value);

interface DeskScreenProps {
  /** Joins a voice call's audio. The default is LiveKit (a fake in fixture mode). */
  readonly joinVoice?: JoinVoice;
  /** Joins a supervisor's whisper, listen only. The default is LiveKit (a fake in fixture mode). */
  readonly joinAside?: JoinAside;
}

export default function DeskScreen({ joinVoice = defaultJoin, joinAside = defaultJoinAside }: DeskScreenProps) {
  const client = useQueryClient();
  const [presence, setPresence] = useState<DeskPresence>('offline');
  const [taken, setTaken] = useState<Taken | undefined>();
  const [wrapping, setWrapping] = useState(false);
  /** The call was just handed back with its summary: say so where focus lands, since the call view is gone. */
  const [handedBack, setHandedBack] = useState(false);
  const focusOnMount = useCallback((el: HTMLDivElement | null) => { el?.focus(); }, []);
  /** The call went to another queue: its name (null when unknown). Set by a transfer here or by a restore. */
  const [movedTo, setMovedTo] = useState<{ readonly name: string | null } | undefined>();
  const canTransfer = useCan()('desk.transfer');
  const [notice, setNotice] = useState<{ title: string; body: string } | undefined>();
  const [reason, setReason] = useState<AwayReason>('break');
  /** The reason the server holds while Away: what we sent, what another tab sent, or what a restore says. */
  const [awayWhy, setAwayWhy] = useState<AwayReason | undefined>();
  const [pickingAway, setPickingAway] = useState(false);
  const [failures, setFailures] = useState(0);
  const roles = useMe().roles;
  const isAgent = roles.includes('agent') && !roles.includes('supervisor'); // someone who is a supervisor has no one to tell
  const [busy, setBusy] = useState<string | undefined>();
  const now = useNow();
  const route = useRouter().path;
  // After a reload the accepted call lives only on the server: ask once, never cache the answer (it carries a token).
  const restore = useQuery({ ...apiQuery(endpoints.agentMine), staleTime: 0, gcTime: 0, retry: false, refetchOnWindowFocus: false });
  const [restored, setRestored] = useState(false);
  const [changedAt, setChangedAt] = useState(0);
  if (restore.data && !restored) {
    setRestored(true);
    setChangedAt(lastBeatSeq());
    const open = restore.data.open;
    setPresence(presenceOf(restore.data.presence));
    setAwayWhy(awayReasonOf(restore.data.reason));
    if (open) {
      setTaken({ callId: open.callId, handoff: open.handoff });
      setWrapping(open.wrapUp || open.transferred); // a transferred call is never shown as active, whatever state mine reports
      setMovedTo(open.transferred ? { name: open.transferredTo } : undefined);
      const wanted = matchPath('/desk/call/:cid', route)?.['cid'] ?? matchPath('/desk/wrapup/:cid', route)?.['cid'];
      if (wanted !== undefined && wanted !== open.callId) setNotice(m.restore.otherCall);
    }
  }

  // The shell beats and keeps the server's answer. Apply a reply only once the restore has answered, if its beat went out
  // after our last acknowledged status change (the ack notes the beat counter), and not while a change is in flight.
  const server = useServerPresence();
  const beatLimited = useBeatLimited();
  const setPending = useSetPendingReplies();
  const offers = useOffers(presence === 'ready' && !taken);
  const notePresence = useNotePresence();
  const [sound, setSound] = useLocalFlag(SOUND_KEYS.desk, true);
  const alertState = useOfferAlert(presence === 'ready' && !taken ? offers.data?.offers : undefined, sound);
  const announcement = useAnnouncement(offers.data?.offers);

  const setStatus = useMutation({
    mutationFn: (state: DeskPresence) => request(endpoints.agentPresence, { body: state === 'not_ready' ? { state, reason } : { state } }),
    onSuccess: (ack, sent) => {
      setPresence(ack.state); setAwayWhy(sent === 'not_ready' ? reason : undefined); setNotice(undefined); setFailures(0); setChangedAt(lastBeatSeq());
      notePresence(ack.state, sent === 'not_ready' ? reason : null);
    },
    onError: (error) => {
      setFailures(failures + 1);
      setNotice(presenceNotice(error, { onCall: taken !== undefined, failures: failures + 1, isAgent }));
    },
  });

  if (restored && server && server.seq > changedAt && !setStatus.isPending) {
    setChangedAt(server.seq);
    setPresence(presenceOf(server.presence));
    setAwayWhy(awayReasonOf(server.reason));
    if (server.presence === 'not_ready' && (server.reason === 'missed_offer' || server.reason === 'connection_lost')) setNotice(m.presence.serverMoved[server.reason]);
  }

  const accept = useMutation({
    mutationFn: (offer: Offer) => request(endpoints.agentAccept, { params: { eid: offer.eid } }).then((handoff) => ({ offer, handoff })),
    onSuccess: ({ offer, handoff }) => { setTaken({ callId: offer.callId, handoff }); setWrapping(false); setMovedTo(undefined); setNotice(undefined); setHandedBack(false); },
    onError: (error) => {
      const code = isApiError(error) ? error.code : undefined;
      setNotice((code !== undefined && Object.hasOwn(m.accept.failed, code) ? m.accept.failed[code] : undefined) ?? m.accept.fallback);
      void client.invalidateQueries({ queryKey: apiQuery(endpoints.agentOffers).queryKey });
    },
    onSettled: () => { setBusy(undefined); },
  });

  const decline = useMutation({
    mutationFn: (offer: Offer) => request(endpoints.agentDecline, { params: { eid: offer.eid } }),
    onSuccess: () => { setNotice(undefined); },
    onError: () => { setNotice(m.decline.failed); },
    onSettled: () => { setBusy(undefined); void client.invalidateQueries({ queryKey: apiQuery(endpoints.agentOffers).queryKey }); },
  });

  const error = offers.error;
  const forbidden = isApiError(error) && error.forbidden;
  const notWired = isApiError(error) && (error.code === 'not_configured' || error.code === 'dependency_down');
  const list = offers.data?.offers ?? [];

  let body;
  if (restore.isPending) {
    body = <SkeletonRows label={m.restore.loading} rows={2} />;
  } else if (restore.isError) {
    body = <ErrorState title={m.restore.failed} onRetry={() => { void restore.refetch(); }} reference={isApiError(restore.error) ? restore.error.ref : undefined}>{m.restore.failedBody}</ErrorState>;
  } else if (taken && wrapping) {
    body = <WrapUp {...(movedTo ? { transferred: { name: movedTo.name ?? m.wrapup.otherQueue } } : {})} onBack={() => { setWrapping(false); }} onSaved={(state) => { setPending(() => []); setTaken(undefined); setWrapping(false); setMovedTo(undefined); setPresence(presenceOf(state)); }} />;
  } else if (taken) {
    body = <ActiveCall callId={taken.callId} handoff={taken.handoff} joinVoice={joinVoice} joinAside={joinAside} onWrapUp={() => { setWrapping(true); }}
      onHandedBack={(state) => { setPending(() => []); setTaken(undefined); setWrapping(false); setMovedTo(undefined); setPresence(presenceOf(state)); setHandedBack(true); }} canTransfer={canTransfer} onTransferred={(name) => { setMovedTo({ name }); setWrapping(true); }} />;
  } else if (presence === 'offline') {
    body = <EmptyState title={m.offers.offlineTitle}>{m.offers.offlineBody}</EmptyState>;
  } else if (presence === 'not_ready') {
    body = <EmptyState title={m.offers.awayTitle}>{m.offers.awayBody}</EmptyState>;
  } else if (forbidden) {
    body = <ForbiddenState>{m.offers.forbidden}</ForbiddenState>;
  } else if (notWired) {
    body = <EmptyState title={m.offers.notWired.title}>{m.offers.notWired.body}</EmptyState>;
  } else if (offers.isError && !offers.data) {
    body = <ErrorState title={m.offers.loadFailed} onRetry={() => { void offers.refetch(); }} reference={isApiError(error) ? error.ref : undefined}>{m.offers.loadFailedBody}</ErrorState>;
  } else if (offers.isPending) {
    body = <SkeletonRows label={m.offers.title} rows={2} />;
  } else if (list.length === 0) {
    body = <><EmptyState title={m.offers.emptyTitle}>{m.offers.emptyBody}</EmptyState><DroppedNote count={offers.data.dropped} /></>;
  } else {
    body = (
      <div className="col g3 desk-offers">
        <h2 className="h3">{m.offers.title} <span className="sm muted">{m.offers.count(list.length)}</span></h2>
        {list.map((offer, index) => (
          <OfferCard
            key={offer.eid}
            offer={offer}
            now={now}
            follow={index === 0}
            busy={busy === offer.eid}
            onAccept={(o) => { if (busy) return; setBusy(o.eid); accept.mutate(o); }}
            onDecline={(o) => { if (busy) return; setBusy(o.eid); decline.mutate(o); }}
          />
        ))}
        <DroppedNote count={offers.data.dropped} />
      </div>
    );
  }

  return (
    <div className="desk col g4">
      <PageHeader title={m.title} actions={
        <div className="row g2">
          {alertState.blocked && <Button size="sm" onClick={alertState.enable}>{m.alert.soundOff}</Button>}
          <label className="sm"><input type="checkbox" checked={sound} onChange={(e) => { setSound(e.target.checked); }} /> {m.alert.sound}</label>
          {presence === 'not_ready' && awayWhy && <span className="sm muted" data-testid={deskTestIds.awayReason}>{m.presence.awayFor(m.presence.reasons[awayWhy])}</span>}
          {!restore.isError && <PresenceToggle value={presence} onChange={(next) => {
            if (next === presence || setStatus.isPending) return;
            if (next === 'ready') askForAttention();
            if (next === 'not_ready') setPickingAway(true); else setStatus.mutate(next);
          }} />}
        </div>
      }>
        {m.subtitle}
      </PageHeader>
      <ConfirmDialog
        open={pickingAway}
        title={m.presence.awayTitle}
        consequence={m.presence.awayLead}
        confirmLabel={m.presence.awayConfirm}
        onCancel={() => { setPickingAway(false); }}
        onConfirm={() => { setPickingAway(false); setStatus.mutate('not_ready'); }}
      >
        <Field label={m.presence.reasonLabel}>
          {(control) => (
            <Select {...control} value={reason} options={awayReasons.map((r) => ({ value: r, label: m.presence.reasons[r] }))} onValueChange={(v) => { setReason(v as AwayReason); }} />
          )}
        </Field>
      </ConfirmDialog>
      <div className="sr" role="status" aria-live="polite" data-testid={deskTestIds.announce}>{announcement}</div>
      {notice && <Banner tone="danger" role="alert" title={notice.title}>{notice.body}</Banner>}
      {handedBack && !taken && <div tabIndex={-1} ref={focusOnMount} data-testid={deskTestIds.handedBack}><Banner tone="verified" title={m.handBack.saved.title}>{m.handBack.saved.body}</Banner></div>}
      {beatLimited && <Banner tone="warning" title={m.presence.beatLimited.title}>{m.presence.beatLimited.body}</Banner>}
      <PanelErrorBoundary what={m.title}>{body}</PanelErrorBoundary>
    </div>
  );
}
