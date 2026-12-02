import { useEffect, useRef, useState, type RefObject } from 'react';
import { endpoints, isApiError, request, type Proposal } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { Banner, Button, EmptyState, ForbiddenNotice, Icon } from '@/ui';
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

/** The chat this tab has open (the studio allows three): a reload cannot end it, so the next load closes it. */
export const OPEN_CHAT_KEY = 'synapse.workspace.openChat';
const remember = (id: string | null) => {
  try { if (id === null) window.sessionStorage.removeItem(OPEN_CHAT_KEY); else window.sessionStorage.setItem(OPEN_CHAT_KEY, id); } catch { /* storage may be blocked: the studio expires an idle chat after 8 hours */ }
};
/** Best effort: a failed end still leaves, as the studio expires an idle chat after 8 hours. */
const end = (id: string, keepalive = false) => { void request(endpoints.assistantSessionEnd, { params: { s: id }, keepalive }).catch(() => undefined); };

/** The chat of one flow: it starts on a click, and ends when the screen closes, the page is hidden, or the next load finds it left over. */
export function WorkspaceChat(props: Props) {
  const me = useMe();
  const start = useStartChat();
  const [sid, setSid] = useState<string | null>(null);
  const [down, setDown] = useState<'down' | 'unconfigured' | null>(null);
  const open = useRef<string | null>(null);
  const gone = useRef(false);
  useEffect(() => { open.current = sid; if (sid !== null) remember(sid); }, [sid]);
  useEffect(() => {
    gone.current = false;
    try { const stale = window.sessionStorage.getItem(OPEN_CHAT_KEY); if (stale !== null) { remember(null); end(stale); } } catch { /* see remember */ }
    const hide = () => { if (open.current !== null) end(open.current, true); };
    window.addEventListener('pagehide', hide);
    return () => {
      window.removeEventListener('pagehide', hide);
      gone.current = true;
      if (open.current !== null) { end(open.current); remember(null); }
    };
  }, []);
  const begin = () => {
    setDown(null);
    // mutate's own callbacks never run after unmount, so a start still in flight is read from the promise
    start.mutateAsync().then(
      (s) => { if (gone.current) end(s.id); else setSid(s.id); },
      (e: unknown) => { if (!gone.current && isDown(e)) setDown(isUnconfigured(e) ? 'unconfigured' : 'down'); },
    );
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
          {others > 0 && <span className="sm">{m.moreElsewhere(others)}</span>}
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
