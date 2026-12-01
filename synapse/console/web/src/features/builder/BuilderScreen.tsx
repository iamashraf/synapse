import { useEffect, useRef, useState } from 'react';
import { isApiError } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { Banner, Button, EmptyState, ErrorState, ForbiddenNotice, PageHeader, Panel, SkeletonRows } from '@/ui';
import { ChatPanel, jobOf } from './components/ChatPanel';
import { ProposalCard } from './components/ProposalCard';
import { messages as m } from './messages';
import { isDown, isUnconfigured, useAutoSave, useEndChat, useMessages, useProposals, useSend, useStartChat } from './queries';
import './builder.css';

/** Admin chat with the builder assistant. Accept only ever stages a draft; activation stays in Tools and Flows. */
export default function BuilderScreen() {
  const me = useMe();
  const start = useStartChat();
  const [sid, setSid] = useState<string | null>(null);
  const [down, setDown] = useState<'down' | 'unconfigured' | null>(null);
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
      {body}
    </>
  );
}

function Chat({ sid, onDown, onNew }: { readonly sid: string; readonly onDown: (kind: 'down' | 'unconfigured') => void; readonly onNew: () => void }) {
  const thread = useMessages(sid);
  const proposals = useProposals(sid);
  const down = (e: unknown) => { if (isDown(e)) onDown(isUnconfigured(e) ? 'unconfigured' : 'down'); };
  const [voice, setVoice] = useState(false);
  const [saveFailed, setSaveFailed] = useState<string | null>(null);
  // proposals that were already there when voice started, or that failed to save: they wait for a click
  const [skip, setSkip] = useState<ReadonlySet<string>>(new Set());
  const tried = useRef(new Set<string>());
  const autoSave = useAutoSave(sid);
  const undo = useSend(sid);
  const end = useEndChat(sid);
  const working = thread.data !== undefined && jobOf(thread.data.items) === 'working';
  const [waiting, setWaiting] = useState(0);
  const onVoice = (on: boolean) => {
    setVoice(on);
    if (on) setSkip(new Set(proposals.data?.items.map((p) => p.id)));
  };
  const candidates = voice ? (proposals.data?.items ?? []).filter((p) => p.status === 'staged' && p.issues.length === 0 && !skip.has(p.id)) : [];
  // only the newest proposal for one draft is saved; an older one would land on the same revision and lose the race
  const toSave = candidates.filter((p, i) => !candidates.slice(i + 1).some((q) => q.kind === p.kind && q.name === p.name));
  // Spoken text waits until the proposals were read after the latest turn and every save is done: the next turn builds on the saved draft.
  const behind = voice && !proposals.isError && proposals.dataUpdatedAt < thread.dataUpdatedAt;
  const hold = voice && (autoSave.isPending || behind || toSave.length > 0);
  useEffect(() => { if (behind && waiting > 0 && !proposals.isFetching) void proposals.refetch({ cancelRefetch: false }); });

  // Voice mode: a valid proposal that shows up while voice is on is saved into the draft, one at a time, through the same accept
  // route as the button. A failed save is skipped (it waits for a click), so the spoken queue never freezes on it.
  useEffect(() => {
    if (autoSave.isPending) return;
    const p = toSave.find((x) => !tried.current.has(x.id));
    if (p === undefined) return;
    tried.current.add(p.id);
    autoSave.mutateAsync({ id: p.id, changeIds: p.diff.changes.map((c) => c.id), baseRev: p.baseRev }).catch((e: unknown) => {
      setSkip((now) => new Set([...now, p.id]));
      if (isDown(e)) down(e); else setSaveFailed(p.name);
    });
  });

  return (
    <div className="builder-grid">
      <div className="builder-col">
        <ChatPanel sid={sid} thread={thread} onDown={down} onVoice={onVoice} hold={hold} onWaiting={setWaiting} />
        {/* a failed end still leaves the chat: the studio expires it after 8 idle hours */}
        <Button loading={end.isPending} onClick={() => { end.mutate(undefined, { onSettled: onNew }); }}>{m.endChat}</Button>
      </div>
      <Panel title={m.proposalsTitle}>
        {voice && <Banner tone="ai" title={m.voice.on} />}
        {saveFailed !== null && <Banner tone="warning" title={m.voice.saveFailed(saveFailed)} />}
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
