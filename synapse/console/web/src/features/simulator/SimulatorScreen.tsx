import { useEffect, useRef, useState } from 'react';
import { isApiError } from '@/api';
import { roleName, rolesFor, useCan, useMe } from '@/auth';
import { Banner, ConfirmDialog, EmptyState, ErrorState, ForbiddenNotice, Link, PageHeader, PanelErrorBoundary, SkeletonRows, UntrustedText } from '@/ui';
import { Connecting, Ended, Live, ProblemView, Ready } from './CallerViews';
import { messages } from './messages';
import { useLines } from './queries';
import { useCaller, type Target } from './useCaller';
import './caller.css';

function Forbidden() {
  const me = useMe();
  return <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('sim.run')} yours={roleName(me.roles)} />;
}

export default function SimulatorScreen() {
  const query = useLines();
  const raw = useCaller();
  const can = useCan();
  // Every way to place a new call (Start, Call again, New chat, Try again) asks first: a test call is a real call.
  // UI only: the server gate is sim.run (admin, superuser). Switching a chat to a voice leg is the same, already confirmed call (CallerViews).
  const [asked, setAsked] = useState<Target | null>(null);
  const c = { ...raw, start: (next: Target) => { setAsked(next); return Promise.resolve(); } };
  const stage = useRef<HTMLDivElement>(null);
  const first = useRef(true);
  const stateKey = `${c.phase}-${c.channel}-${String(c.switched)}`;

  // Focus moves to the state heading on each state change (not on the first render).
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    const heading = stage.current?.querySelector('h2');
    if (heading) { heading.tabIndex = -1; heading.focus(); }
  }, [stateKey]);

  // Alt+M mutes during a call. `code`, not `key`: Option+M types a different character on a Mac.
  useEffect(() => {
    if (raw.phase !== 'live' || raw.channel !== 'call') return;
    const onKey = (event: KeyboardEvent) => {
      if (event.altKey && event.code === 'KeyM') { event.preventDefault(); void raw.setMute(!raw.muted); }
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [raw]);

  const lines = query.data?.items;
  return (
    <>
      <Banner tone="warning" title={messages.banner} />
      <PageHeader title={messages.title}>
        {messages.purpose}{can('calls.watch') && <> <Link to="/wall">{messages.wall}</Link>.</>}
      </PageHeader>
      <PanelErrorBoundary what="the caller page">
        <div ref={stage} className="caller-stage">
          {c.phase === 'connecting' ? <Connecting c={c} />
            : c.phase === 'live' || c.phase === 'switching' ? <Live c={c} />
            : c.phase === 'ended' ? <Ended c={c} />
            : c.phase === 'problem' && c.problem ? <ProblemView c={c} problem={c.problem} />
            : lines ? (
              lines.length === 0 ? <EmptyState title={messages.empty.title}>{messages.empty.body}</EmptyState>
              : <Ready lines={lines} callers={c.callers} canWall={can('calls.watch')} onStart={(channel, line, customer) => { void c.start({ channel, lineId: line.id, lineName: line.label, customer }); }} />
            ) : query.isError ? (
              isApiError(query.error) && query.error.forbidden ? <Forbidden />
              : <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{messages.error.body}</ErrorState>
            ) : <SkeletonRows label={messages.loading} />}
        </div>
      </PanelErrorBoundary>
      <ConfirmDialog
        open={asked !== null}
        title={messages.realCall.title}
        consequence={messages.realCall.consequence(<UntrustedText text={asked?.lineName ?? ''} />)}
        confirmLabel={messages.realCall.confirm}
        onConfirm={() => { const next = asked; setAsked(null); if (next) void raw.start(next); }}
        onCancel={() => { setAsked(null); }}
      />
    </>
  );
}
