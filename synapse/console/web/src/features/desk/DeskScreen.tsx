import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError, request, type AcceptHandoff, type Offer } from '@/api';
import { Banner, EmptyState, ErrorState, ForbiddenState, PageHeader, PanelErrorBoundary, SkeletonRows } from '@/ui';
import { ActiveCall } from './ActiveCall';
import { messages as m } from './messages';
import { OfferCard } from './OfferCard';
import { PresenceToggle, type DeskPresence } from './PresenceToggle';
import { useHeartbeat, useNow, useOffers } from './queries';
import { deskTestIds } from './testIds';
import { defaultJoin } from './transport';
import type { JoinVoice } from './voice';
import { WrapUp } from './WrapUp';
import './desk.css';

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

interface DeskScreenProps {
  /** Joins a voice call's audio. The default is LiveKit (a fake in fixture mode). */
  readonly joinVoice?: JoinVoice;
}

export default function DeskScreen({ joinVoice = defaultJoin }: DeskScreenProps) {
  const client = useQueryClient();
  const [presence, setPresence] = useState<DeskPresence>('offline');
  const [taken, setTaken] = useState<Taken | undefined>();
  const [wrapping, setWrapping] = useState(false);
  const [notice, setNotice] = useState<{ title: string; body: string } | undefined>();
  const [busy, setBusy] = useState<string | undefined>();
  const now = useNow();

  useHeartbeat(presence !== 'offline');
  const offers = useOffers(presence === 'ready' && !taken);
  const announcement = useAnnouncement(offers.data?.offers);

  const setStatus = useMutation({
    mutationFn: (state: DeskPresence) => request(endpoints.agentPresence, { body: { state } }),
    onSuccess: (ack) => { setPresence(ack.state); setNotice(undefined); },
    onError: () => { setNotice(m.presence.failed); },
  });

  const accept = useMutation({
    mutationFn: (offer: Offer) => request(endpoints.agentAccept, { params: { eid: offer.eid } }).then((handoff) => ({ offer, handoff })),
    onSuccess: ({ offer, handoff }) => { setTaken({ callId: offer.callId, handoff }); setWrapping(false); setNotice(undefined); },
    onError: (error) => {
      const code = isApiError(error) ? error.code : undefined;
      setNotice((code === undefined ? undefined : m.accept.failed[code]) ?? m.accept.fallback);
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
  if (taken && wrapping) {
    body = <WrapUp onBack={() => { setWrapping(false); }} onSaved={() => { setTaken(undefined); setWrapping(false); setPresence('ready'); }} />;
  } else if (taken) {
    body = <ActiveCall callId={taken.callId} handoff={taken.handoff} joinVoice={joinVoice} onWrapUp={() => { setWrapping(true); }} />;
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
    body = <EmptyState title={m.offers.emptyTitle}>{m.offers.emptyBody}</EmptyState>;
  } else {
    body = (
      <div className="col g3 desk-offers">
        <h2 className="h3">{m.offers.title} <span className="sm muted">{m.offers.count(list.length)}</span></h2>
        {list.map((offer) => (
          <OfferCard
            key={offer.eid}
            offer={offer}
            now={now}
            busy={busy === offer.eid}
            onAccept={(o) => { if (busy) return; setBusy(o.eid); accept.mutate(o); }}
            onDecline={(o) => { if (busy) return; setBusy(o.eid); decline.mutate(o); }}
          />
        ))}
      </div>
    );
  }

  return (
    <div className="desk col g4">
      <PageHeader title={m.title} actions={<PresenceToggle value={presence} onChange={(next) => { if (next !== presence && !setStatus.isPending) setStatus.mutate(next); }} />}>
        {m.subtitle}
      </PageHeader>
      <div className="sr" role="status" aria-live="polite" data-testid={deskTestIds.announce}>{announcement}</div>
      {notice && <Banner tone="danger" role="alert" title={notice.title}>{notice.body}</Banner>}
      <PanelErrorBoundary what={m.title}>{body}</PanelErrorBoundary>
    </div>
  );
}
