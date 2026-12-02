import { useEffect, useRef, useState, type RefObject } from 'react';
import { endpoints, isApiError, request, type Proposal } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { Banner, Button, EmptyState, ForbiddenNotice, Icon, Link } from '@/ui';
import { ChatPanel, jobOf } from '../components/ChatPanel';
import { ProposalCard } from '../components/ProposalCard';
import { messages as chat } from '../messages';
import { isDown, isUnconfigured, useMessages, useProposals, useSend, useStartChat } from '../queries';
import { useVoiceAutoSave } from '../useVoiceAutoSave';
import { messages as m } from './messages';

interface Props {
  readonly name: string;
  /** Hand edits are unsaved: a proposal and voice would race them. */
  readonly dirty: boolean;
  readonly onVoice: (on: boolean) => void;
  readonly onPending: (n: number) => void;
  readonly escapeScope: RefObject<HTMLElement | null>;
}

/** The chat of one flow: it starts on a click (the studio allows three open chats), and ends when the screen closes. */
export function WorkspaceChat(props: Props) {
  const me = useMe();
  const start = useStartChat();
  const [sid, setSid] = useState<string | null>(null);
  const [down, setDown] = useState<'down' | 'unconfigured' | null>(null);
  const open = useRef<string | null>(null);
  useEffect(() => { open.current = sid; }, [sid]);
  // a failed end still leaves: the studio expires an idle chat after 8 hours
  useEffect(() => () => { if (open.current !== null) void request(endpoints.assistantSessionEnd, { params: { s: open.current } }).catch(() => undefined); }, []);
  const begin = () => {
    setDown(null);
    start.mutate(undefined, { onSuccess: (s) => { setSid(s.id); }, onError: (e) => { if (isDown(e)) setDown(isUnconfigured(e) ? 'unconfigured' : 'down'); } });
  };

  if (start.isError && isApiError(start.error) && start.error.forbidden) {
    return <ForbiddenNotice what={chat.forbiddenWhat} needed={rolesFor('studio.chat')} yours={roleName(me.roles)} />;
  }
  if (down !== null) {
    return (
      <Banner tone="warning" title={down === 'unconfigured' ? chat.unconfigured : chat.down} action={<Button size="sm" onClick={() => { start.reset(); setDown(null); setSid(null); }}>{chat.tryAgain}</Button>}>
        {down === 'unconfigured' ? chat.unconfiguredNext : chat.downNext}
      </Banner>
    );
  }
  if (sid === null) {
    const failed = start.isError ? (isApiError(start.error) && start.error.status === 429 ? chat.tooManyChats : chat.startFailed) : null;
    return (
      <>
        {failed !== null && <Banner tone="danger" title={failed} />}
        <EmptyState title={m.chatNeeded.title} action={<Button variant="primary" loading={start.isPending} onClick={begin}>{start.isPending ? chat.starting : chat.startChat}</Button>}>
          {m.chatNeeded.body}
        </EmptyState>
      </>
    );
  }
  return <Chat sid={sid} {...props} onDown={setDown} />;
}

function Chat({ sid, name, dirty, onVoice, onPending, onDown, escapeScope }: Props & { readonly sid: string; readonly onDown: (kind: 'down' | 'unconfigured') => void }) {
  const thread = useMessages(sid);
  const proposals = useProposals(sid);
  const mine = (p: Proposal) => p.kind === 'flow' && p.name === name;
  const { voice, onVoice: voiceChanged, hold, setWaiting, saveFailed, down } = useVoiceAutoSave(sid, proposals, mine, thread, onDown);
  const undo = useSend(sid);
  const working = thread.data !== undefined && jobOf(thread.data.items) === 'working';
  const all = proposals.data?.items ?? [];
  // pending ones wait for a click; saved ones are on the canvas, and their Undo stays behind one disclosure
  const pending = all.filter((p) => mine(p) && p.status === 'staged');
  const saved = all.filter((p) => mine(p) && p.status === 'accepted');
  const others = all.filter((p) => !mine(p) && p.status === 'staged').length;
  useEffect(() => { onVoice(voice); }, [voice, onVoice]);
  useEffect(() => { onPending(pending.length); }, [pending.length, onPending]);

  return (
    <ChatPanel bare sid={sid} thread={thread} onDown={down} onVoice={voiceChanged} hold={hold} onWaiting={setWaiting} voiceBlocked={dirty ? m.voiceDirty : undefined} escapeScope={escapeScope}>
      <div className="builder-ws-proposals">
        <div className="row">
          <h3>{m.proposals} {pending.length > 0 && <span className="builder-ws-count">{pending.length}</span>}</h3>
          {others > 0 && <Link to="/builder" className="sm">{m.moreInBuilder(others)}</Link>}
        </div>
        {saveFailed !== null && <Banner tone="warning" title={chat.voice.saveFailed(saveFailed)} />}
        {proposals.isError && !isDown(proposals.error) && <Banner tone="warning" title={chat.proposalsFailed} />}
        {dirty && pending.length > 0 && <p className="sm builder-ws-reason"><Icon name="lock" /> {m.dirtyReason}</p>}
        {pending.map((p) => <ProposalCard key={p.id} plain sid={sid} proposal={p} onDown={down} {...(dirty ? { blockedReason: m.dirtyReason } : {})} />)}
        {saved.length > 0 && (
          <details className="builder-ws-saved">
            <summary>{m.saved(saved.length)}</summary>
            {saved.map((p) => <ProposalCard key={p.id} plain sid={sid} proposal={p} onDown={down} undoBusy={working || undo.isPending} onUndo={(text, onError) => { undo.mutate(text, { onError }); }} />)}
          </details>
        )}
      </div>
    </ChatPanel>
  );
}
