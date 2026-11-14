import { useState } from 'react';
import { isApiError } from '@/api';
import { useMe } from '@/auth';
import { Banner, Button, EmptyState, ErrorState, ForbiddenNotice, PageHeader, Panel, SkeletonRows } from '@/ui';
import { roleName, rolesFor } from '@/auth';
import { ChatPanel } from './components/ChatPanel';
import { ProposalCard } from './components/ProposalCard';
import { messages as m } from './messages';
import { isDown, useAssistantStatus, useEndChat, useProposals, useStartChat } from './queries';
import './builder.css';

/** Admin chat with the builder assistant. Accept only ever stages a draft; publishing stays in Flows. */
export default function BuilderScreen() {
  const me = useMe();
  const status = useAssistantStatus();
  const start = useStartChat();
  const [sid, setSid] = useState<string | null>(null);
  const [closed, setClosed] = useState(false);
  const [down, setDown] = useState(false);
  const retry = () => { setDown(false); void status.refetch(); };

  let body;
  if (status.isError && isApiError(status.error) && status.error.forbidden) {
    body = <ForbiddenNotice what={m.forbiddenWhat} needed={rolesFor('flows.draft')} yours={roleName(me.role)} />;
  } else if (status.isError && !isDown(status.error)) {
    body = <ErrorState title={m.statusFailed} reference={isApiError(status.error) ? status.error.ref : undefined} onRetry={retry}>{m.statusFailedNext}</ErrorState>;
  } else if (status.isPending) {
    body = <SkeletonRows label={m.loadingStatus} />;
  } else if (status.isError || !status.data.up || down) {
    body = <Banner tone="warning" title={m.down} action={<Button size="sm" onClick={retry}>{m.tryAgain}</Button>}>{m.downNext}</Banner>;
  } else if (sid === null) {
    const failed = start.isError ? (isApiError(start.error) && start.error.status === 429 ? m.tooManyChats : m.startFailed) : null;
    body = (
      <>
        {failed !== null && <Banner tone="danger" title={failed} />}
        <EmptyState
          title={m.noChatTitle}
          action={
            <Button variant="primary" loading={start.isPending} onClick={() => { start.mutate(undefined, { onSuccess: (s) => { setClosed(false); setSid(s.id); }, onError: (e) => { if (isDown(e)) setDown(true); } }); }}>
              {start.isPending ? m.starting : m.startChat}
            </Button>
          }
        >
          {m.noChatBody}
        </EmptyState>
      </>
    );
  } else {
    body = <Chat sid={sid} closed={closed} onEnded={() => { setClosed(true); }} onDown={() => { setDown(true); }} onNew={() => { setSid(null); start.reset(); }} />;
  }

  return (
    <>
      <PageHeader title={m.title}>{m.intro}</PageHeader>
      {body}
    </>
  );
}

function Chat({ sid, closed, onEnded, onDown, onNew }: { readonly sid: string; readonly closed: boolean; readonly onEnded: () => void; readonly onDown: () => void; readonly onNew: () => void }) {
  const end = useEndChat(sid);
  const proposals = useProposals(sid);
  return (
    <div className="builder-grid">
      <div className="builder-col">
        <ChatPanel sid={sid} closed={closed} onDown={onDown} />
        {end.isError && <Banner tone="danger" title={m.endFailed} />}
        {closed ? (
          <Button onClick={onNew}>{m.startChat}</Button>
        ) : (
          <Button variant="danger" loading={end.isPending} onClick={() => { end.mutate(undefined, { onSuccess: onEnded, onError: (e) => { if (isDown(e)) onDown(); } }); }}>{m.endChat}</Button>
        )}
      </div>
      <Panel title={m.proposalsTitle}>
        {proposals.data ? (
          proposals.data.items.length === 0 ? (
            <EmptyState title={m.noProposalsTitle}>{m.noProposalsBody}</EmptyState>
          ) : (
            <div className="builder-col">
              {proposals.data.items.map((p) => <ProposalCard key={p.id} sid={sid} proposal={p} onDown={onDown} />)}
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
