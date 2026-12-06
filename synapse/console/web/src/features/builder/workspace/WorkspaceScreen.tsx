import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { isApiError } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { bpWide, cssToken, FlowEditable, Strip, type EditorShell } from '@/features/flows/editor';
import { Banner, Button, ConfirmDialog, EmptyState, ErrorState, ForbiddenNotice, Icon, Link, Pill, SkeletonRows, TabBar, useParams, useRouter, useToast } from '@/ui';
import { DraftReview } from '../components/DraftReview';
import { messages as chat } from '../messages';
import { useSubmitDraft } from '../queries';
import { messages as m } from './messages';
import { SyncContext, studioSource } from './studioSource';
import { useDraftSync } from './useDraftSync';
import { WorkspaceChat } from './WorkspaceChat';
import './workspace.css';

type Layout = 'wide' | 'mid' | 'narrow';
const readLayout = (): Layout => (window.innerWidth >= bpWide() ? 'wide' : window.innerWidth >= cssToken('--bp-mid', 1024) ? 'mid' : 'narrow');
function useLayout(): Layout {
  const [layout, setLayout] = useState(readLayout);
  useEffect(() => {
    const on = () => { setLayout(readLayout()); };
    window.addEventListener('resize', on);
    return () => { window.removeEventListener('resize', on); };
  }, []);
  return layout;
}

const focusIn = (pane: Element | null | undefined) => {
  const target = pane?.matches('textarea, input, button, select, [tabindex]') ? pane : pane?.querySelector('textarea, input, select, button, [tabindex]:not([tabindex="-1"])') ?? pane;
  if (target instanceof HTMLElement) target.focus();
};

/** /builder/flows/:name: the flow's canvas and its chat side by side, on the studio draft. */
export default function WorkspaceScreen() {
  const { name } = useParams('/builder/flows/:name');
  const { navigate } = useRouter();
  const me = useMe();
  const toast = useToast();
  const panelId = useId();
  const [dirty, setDirty] = useState(false);
  const sync = useDraftSync(name, dirty);
  const { query, shown } = sync;
  const submit = useSubmitDraft('flow', name);
  const [voice, setVoice] = useState(false);
  const [pending, setPending] = useState(0);
  const layout = useLayout();
  const [midTab, setMidTab] = useState<'chat' | 'step'>('chat');
  const [narrowTab, setNarrowTab] = useState<'canvas' | 'chat'>('canvas');
  const [midSlot, setMidSlot] = useState<HTMLElement | null>(null);
  const [narrowSlot, setNarrowSlot] = useState<HTMLElement | null>(null);
  const [asking, setAsking] = useState<'discard' | 'top' | 'leave' | null>(null);
  const [note, setNote] = useState('');
  // a step selected opens the Step settings tab (1024 to 1439), and closing it goes back to the chat
  const onDockOpen = useCallback((open: boolean) => { setMidTab(open ? 'step' : 'chat'); }, []);
  const last = useRef<number | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const chatPane = useRef<HTMLDivElement>(null);
  /** The chat owns the microphone and stays mounted behind the canvas: press its own stop button. */
  const stopVoice = () => {
    [...(chatPane.current?.querySelectorAll('button') ?? [])].find((b) => (b.getAttribute('aria-label') ?? b.textContent) === chat.voice.stop)?.click();
  };
  const rev = shown?.rev;
  useEffect(() => {
    if (rev === undefined) { last.current = null; return; }
    if (last.current !== null && last.current !== rev) setNote(m.revisionLoaded(rev));
    last.current = rev;
  }, [rev]);

  // F6 walks canvas, step settings and chat, as the browser does between panes
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // a modal dialog holds focus: F6 must not walk out of it
      if (event.key !== 'F6' || root.current === null || document.querySelector('dialog[open]') !== null) return;
      event.preventDefault();
      const panes = [
        layout === 'narrow' && narrowTab === 'chat' ? null : root.current.querySelector('.flows-stage-main'),
        layout === 'mid' && midTab === 'chat' ? null : root.current.querySelector('.flows-dock'),
        layout === 'narrow' && narrowTab === 'canvas' ? null : chatPane.current,
      ].filter((p) => p !== null);
      const at = panes.findIndex((p) => p.contains(document.activeElement));
      focusIn(panes[(at + (event.shiftKey ? panes.length - 1 : 1)) % panes.length]);
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [layout, midTab, narrowTab]);

  const head = (
    <Link to="/workflows?kind=flow" className="btn icon quiet builder-ws-back" onClick={(event) => { if (dirty) { event.preventDefault(); setAsking('leave'); } }}>
      <Icon name="chevron-right" />
      <span className="sr">{m.back}</span>
    </Link>
  );
  const unavailable = (body: ReactNode) => <>{head}<h1 className="builder-ws-title">{name}</h1>{body}</>;

  let canvas: ReactNode;
  const keep = sync.lost !== null || (shown?.rev === 0 && !sync.empty && query.isError && isApiError(query.error) && query.error.status === 404);
  if (!keep && query.isError && isApiError(query.error) && query.error.forbidden) {
    canvas = unavailable(<ForbiddenNotice what={m.forbiddenWhat} needed={rolesFor('studio.chat')} yours={roleName(me.roles)} />);
  } else if (!keep && sync.empty) {
    canvas = unavailable(<EmptyState title={m.noDraft.title}>{m.noDraft.body}</EmptyState>);
  } else if (!keep && query.data?.graph === null) {
    canvas = unavailable(<><Banner tone="warning" title={m.unreadable.title}>{m.unreadable.body}</Banner><DraftReview kind="flow" name={name} /></>);
  } else if (query.isError && shown === null) {
    canvas = unavailable(<ErrorState title={m.failed.title} reference={isApiError(query.error) ? query.error.ref : undefined} onRetry={() => { void query.refetch(); }}>{m.failed.body}</ErrorState>);
  } else if (shown === null) {
    canvas = unavailable(<SkeletonRows label={m.loading} />);
  } else {
    const waiting = query.data?.waitingVersion ?? null;
    const submitReason = voice ? m.submitVoice : shown.rev === 0 ? m.submitNoDraft : dirty ? m.submitDirty : waiting !== null ? chat.review.waiting(waiting) : undefined;
    const behind = sync.behind;
    const lost = sync.lost;
    const strips: EditorShell['strips'] = ({ save, saving }) => lost !== null ? (
      <Strip tone="warning" icon="alert"><b>{lost === 'gone' ? m.lost.gone : m.lost.unreadable}</b> {m.lost.kept}</Strip>
    ) : behind !== null && (
      <Strip
        tone="warning"
        icon="alert"
        actions={<>
          <Button size="sm" onClick={() => { setAsking('discard'); }}>{m.conflict.discard(behind)}</Button>
          <Button size="sm" variant="primary" loading={saving} onClick={() => { setAsking('top'); }}>{m.conflict.onTop}</Button>
          <ConfirmDialog
            open={asking === 'top'}
            title={m.conflict.confirmTitle}
            consequence={m.conflict.confirmBody(behind)}
            confirmLabel={m.conflict.onTop}
            tone="danger"
            onConfirm={() => { setAsking(null); void save({ version: 'draft', sha256: String(behind) }); }}
            onCancel={() => { setAsking(null); }}
          />
        </>}
      >
        <b>{m.conflict.title(behind)}</b> {m.conflict.kept}
      </Strip>
    );
    const tabs = layout === 'narrow' && (
      <div className="builder-ws-tabs">
        <TabBar panelId={panelId} label={m.tabs.label} value={narrowTab} onChange={setNarrowTab} options={[{ value: 'canvas', label: m.tabs.canvas }, { value: 'chat', label: pending > 0 ? m.tabs.chatWith(pending) : m.tabs.chat }]} />
      </div>
    );
    const shell: EditorShell = {
      tabs, strips, saveLabel: m.save, onDockOpen, oneToolbar: true,
      // the 75 percent floor crops a wide flow once the dock opens; it stays for the narrow layout, where the canvas pans
      ...(layout === 'narrow' ? {} : { fitFloor: 0.5 }),
      // the chat tab is off screen at this width: the strip carries the way out
      ...(voice && layout === 'narrow' ? { lockAction: <Button size="sm" onClick={stopVoice}>{chat.voice.stopShort}</Button> } : {}),
      ...(lost !== null || behind !== null ? { saveBlocked: m.saveBlocked } : {}),
      ...(layout === 'mid' ? { dockSlot: midSlot } : layout === 'narrow' ? { dockSlot: narrowSlot } : {}),
    };
    canvas = (
      <SyncContext value={{ shown, onSaved: sync.take }}>
        <FlowEditable
          flow={name}
          version="draft"
          view="editor"
          source={studioSource}
          shell={shell}
          barStart={<>{head}<h1 title={name}>{name}</h1><Pill tone="unverified" icon="file">{shown.live !== undefined ? m.livePill(shown.live) : m.revPill(shown.rev)}</Pill></>}
          barEnd={<>
            {voice && <Pill tone="human">{m.voicePill}</Pill>}
            <Button
              variant="primary"
              loading={submit.isPending}
              {...(submitReason !== undefined ? { disabledReason: submitReason, reasonAs: 'tooltip' as const } : {})}
              onClick={() => {
                submit.mutate(shown.rev, {
                  onSuccess: (done) => { toast.push({ tone: 'success', title: m.submitted(done.version), body: m.submittedBody }); },
                  onError: (e) => { toast.push({ tone: 'danger', title: submitFailed(e) }); },
                });
              }}
            >
              {submit.isPending ? m.submitting : m.submit}
            </Button>
          </>}
          onDirtyChange={setDirty}
          onSaved={noop}
          onCompareNewest={noop}
          readOnlyReason={voice ? m.voiceLock : undefined}
        />
      </SyncContext>
    );
  }

  const showChat = layout !== 'narrow' || narrowTab === 'chat';
  return (
    <div ref={root} className="builder-ws" data-layout={layout} data-tab={layout === 'narrow' ? narrowTab : layout === 'mid' ? midTab : undefined} data-voice={voice || undefined}>
      <section className="builder-ws-main" aria-label={m.canvasRegion} id={panelId}>
        {canvas}
        {layout === 'narrow' && <div ref={setNarrowSlot} className="builder-ws-inspector" />}
      </section>
      <ChatRegion layout={layout} hidden={!showChat} tab={midTab} onTab={setMidTab} pending={pending} setSlot={setMidSlot}>
        <div ref={chatPane} className="builder-ws-chat" hidden={layout === 'mid' && midTab === 'step'}>
          <WorkspaceChat name={name} dirty={dirty} onVoice={setVoice} onPending={setPending} escapeScope={chatPane} />
        </div>
      </ChatRegion>
      <span className="sr" role="status">{note}</span>
      <ConfirmDialog
        open={asking === 'discard'}
        title={m.conflict.discard(sync.behind ?? 0)}
        consequence={m.leave.consequence}
        confirmLabel={m.conflict.discard(sync.behind ?? 0)}
        tone="danger"
        onConfirm={() => { setAsking(null); if (sync.behind !== null) sync.take(sync.behind); }}
        onCancel={() => { setAsking(null); }}
      />
      <ConfirmDialog
        open={asking === 'leave'}
        title={m.leave.title}
        consequence={m.leave.consequence}
        confirmLabel={m.leave.confirm}
        tone="danger"
        onConfirm={() => { setAsking(null); setDirty(false); navigate('/workflows?kind=flow'); }}
        onCancel={() => { setAsking(null); }}
      />
    </div>
  );
}

const noop = () => undefined;
const submitFailed = (e: unknown): string => {
  const status = isApiError(e) ? e.status : undefined;
  return status === 412 ? chat.review.stale : status === 400 ? chat.review.invalid : status === 409 ? chat.review.conflict : status === 403 ? chat.review.forbidden : chat.review.failed;
};

/** The side region, named "Builder chat". Between 1024 and 1439 it also holds the step settings, behind a second tab. */
function ChatRegion({ layout, hidden, tab, onTab, pending, setSlot, children }: {
  readonly layout: Layout; readonly hidden: boolean; readonly tab: 'chat' | 'step'; readonly onTab: (tab: 'chat' | 'step') => void;
  readonly pending: number; readonly setSlot: (el: HTMLElement | null) => void; readonly children: ReactNode;
}) {
  const panelId = useId();
  const title = useId();
  return (
    <section className="builder-ws-side" aria-labelledby={title} hidden={hidden}>
      <h2 id={title} className="sr">{m.chatRegion}</h2>
      {layout === 'mid' && (
        <div className="builder-ws-tabs">
          <TabBar panelId={panelId} label={m.tabs.label} value={tab} onChange={onTab} options={[{ value: 'chat', label: pending > 0 ? m.tabs.chatWith(pending) : m.tabs.chat }, { value: 'step', label: m.tabs.step }]} />
        </div>
      )}
      <div id={panelId} className="builder-ws-slotted">
        {children}
        {layout === 'mid' && <div ref={setSlot} className="builder-ws-slot" hidden={tab === 'chat'} />}
      </div>
    </section>
  );
}
