import { useEffect, useRef, useState } from 'react';
import { isApiError } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { Banner, Button, DroppedNote, EmptyState, ErrorState, ForbiddenNotice, Link, PageHeader, Panel, SkeletonRows } from '@/ui';
import { ChatPanel, jobOf } from './components/ChatPanel';
import { ProposalCard } from './components/ProposalCard';
import { messages as m } from './messages';
import { endChatQuietly, isDown, isUnconfigured, useEndChat, useMessages, useProposals, useSend, useStartChat } from './queries';
import { useVoiceAutoSave } from './useVoiceAutoSave';
import './builder.css';

/** Admin chat with the builder assistant. Accept only ever stages a draft; activation stays in Tools and Flows. */
export default function BuilderScreen() {
  const me = useMe();
  const start = useStartChat();
  const [sid, setSid] = useState<string | null>(null);
  const [down, setDown] = useState<'down' | 'unconfigured' | null>(null);
  // Leaving the page or hiding it ends the open chat, so sessions do not pile up toward the start cap.
  const live = useRef<string | null>(null);
  useEffect(() => { live.current = sid; }, [sid]);
  useEffect(() => {
    const hide = () => { if (live.current !== null) endChatQuietly(live.current, true); };
    window.addEventListener('pagehide', hide);
    return () => { window.removeEventListener('pagehide', hide); if (live.current !== null) endChatQuietly(live.current); };
  }, []);
  const open = () => { setDown(null); start.mutate(undefined, { onSuccess: (s) => { setSid(s.id); }, onError: (e) => { if (isDown(e)) setDown(isUnconfigured(e) ? 'unconfigured' : 'down'); } }); };

  let body;
  if (start.isError && isApiError(start.error) && start.error.forbidden) {
    body = <ForbiddenNotice what={m.forbiddenWhat} needed={rolesFor('studio.chat')} yours={roleName(me.roles)} />;
  } else if (down !== null) {
    body = (
      <Banner tone="warning" title={down === 'unconfigured' ? m.unconfigured : m.down} action={<Button size="sm" onClick={() => { start.reset(); setDown(null); setSid(null); }}>{m.tryAgain}</Button>}>
        {down === 'unconfigured' ? m.unconfiguredNext : m.downNext}
      </Banner>
    );
  } else if (sid === null) {
    const failed = start.isError ? (isApiError(start.error) && start.error.status === 429 ? m.tooManyChats : m.startFailed) : null;
    body = (
      <>
        {failed !== null && <Banner tone="danger" title={failed} />}
        <EmptyState title={m.noChatTitle} action={<Button variant="primary" loading={start.isPending} onClick={open}>{start.isPending ? m.starting : m.startChat}</Button>}>
          {m.noChatBody}
        </EmptyState>
      </>
    );
  } else {
    body = <Chat sid={sid} onDown={(kind) => { setDown(kind); }} onNew={() => { setSid(null); start.reset(); }} />;
  }

  return (
    <>
      <PageHeader title={m.title}>{m.intro}</PageHeader>
      <Banner tone="ai" title={m.nothingActive} />
      <p><Link to="/workflows?kind=flow">{m.flowsLink}</Link></p>
      {body}
    </>
  );
}

function Chat({ sid, onDown, onNew }: { readonly sid: string; readonly onDown: (kind: 'down' | 'unconfigured') => void; readonly onNew: () => void }) {
  const thread = useMessages(sid);
  const proposals = useProposals(sid);
  const { voice, onVoice, hold, setWaiting, saveFailed, held, down } = useVoiceAutoSave(sid, proposals, undefined, thread, onDown);
  const undo = useSend(sid);
  const end = useEndChat(sid);
  const working = thread.data !== undefined && jobOf(thread.data.items) === 'working';

  return (
    <div className="builder-grid">
      <div className="builder-col">
        <ChatPanel sid={sid} thread={thread} onDown={down} onVoice={onVoice} hold={hold} onWaiting={setWaiting} />
        {/* a failed end still leaves the chat: the studio expires it after 8 idle hours */}
        <Button loading={end.isPending} onClick={() => { end.mutate(undefined, { onSettled: onNew }); }}>{m.endChat}</Button>
      </div>
      <Panel title={m.proposalsTitle}>
        {voice && <Banner tone="ai" title={m.voice.on} />}
        {saveFailed !== null && <Banner tone="warning" title={saveFailed} />}
        {held.map((name) => <Banner key={name} tone="warning" title={m.voice.held(name)} />)}
        <DroppedNote count={proposals.data?.dropped} />
        {proposals.data ? (
          proposals.data.items.length === 0 ? (
            <EmptyState title={m.noProposalsTitle}>{m.noProposalsBody}</EmptyState>
          ) : (
            <div className="builder-col">
              {proposals.data.items.map((p) => <ProposalCard key={p.id} sid={sid} proposal={p} onDown={down} undoBusy={working || undo.isPending} onUndo={(text, onError) => { undo.mutate(text, { onError }); }} />)}
            </div>
          )
        ) : proposals.isError ? (
          isDown(proposals.error) ? <Banner tone="warning" title={m.down}>{m.downNext}</Banner> : (
            <ErrorState title={m.proposalsFailed} reference={isApiError(proposals.error) ? proposals.error.ref : undefined} onRetry={() => { void proposals.refetch(); }} />
          )
        ) : (
          <SkeletonRows label={m.loadingProposals} />
        )}
      </Panel>
    </div>
  );
}
