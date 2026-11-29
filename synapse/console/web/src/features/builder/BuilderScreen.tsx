import { useEffect, useRef, useState } from 'react';
import { isApiError } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { Banner, Button, EmptyState, ErrorState, ForbiddenNotice, PageHeader, Panel, SkeletonRows } from '@/ui';
import { ChatPanel, jobOf } from './components/ChatPanel';
import { ProposalCard } from './components/ProposalCard';
import { messages as m } from './messages';
import { isDown, isUnconfigured, useAutoSave, useMessages, useProposals, useSend, useStartChat } from './queries';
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
    body = <ForbiddenNotice what={m.forbiddenWhat} needed={rolesFor('studio.chat')} yours={roleName(me.role)} />;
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
  const seen = useRef(new Set<string>());
  const autoSave = useAutoSave(sid);
  const undo = useSend(sid);
  const working = thread.data !== undefined && jobOf(thread.data.items) === 'working';

  // Voice mode: a valid proposal that first shows up while voice is on is saved into the draft. Earlier ones wait for a click.
  useEffect(() => {
    for (const p of proposals.data?.items ?? []) {
      if (seen.current.has(p.id)) continue;
      seen.current.add(p.id);
      if (!voice || p.status !== 'staged' || p.issues.length > 0) continue;
      autoSave.mutate({ id: p.id, changeIds: p.diff.changes.map((c) => c.id), baseRev: p.baseRev }, {
        onError: (e) => { if (isDown(e)) down(e); else setSaveFailed(p.name); },
      });
    }
  });

  return (
    <div className="builder-grid">
      <div className="builder-col">
        <ChatPanel sid={sid} thread={thread} onDown={down} onVoice={setVoice} />
        <Button onClick={onNew}>{m.newChat}</Button>
      </div>
      <Panel title={m.proposalsTitle}>
        {voice && <Banner tone="ai" title={m.voice.on} />}
        {saveFailed !== null && <Banner tone="warning" title={m.voice.saveFailed(saveFailed)} />}
        {proposals.data ? (
          proposals.data.items.length === 0 ? (
            <EmptyState title={m.noProposalsTitle}>{m.noProposalsBody}</EmptyState>
          ) : (
            <div className="builder-col">
              {proposals.data.items.map((p) => <ProposalCard key={p.id} sid={sid} proposal={p} onDown={down} undoBusy={working || undo.isPending} onUndo={(text) => { undo.mutate(text, { onError: down }); }} />)}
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
