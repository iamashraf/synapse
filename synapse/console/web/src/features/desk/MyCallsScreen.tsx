import { useState } from 'react';
import { isApiError } from '@/api';
import { rolesFor, roleName, useMe } from '@/auth';
import { Button, DroppedNote, EmptyState, ErrorState, ForbiddenNotice, PageHeader, Panel, Pill, SkeletonRows, Table, formatDateTime, formatDurationWords, type Column, type IconName, type Tone } from '@/ui';
import { PAGE, useMyCalls, type HandledCall } from './myCalls';
import { m } from './myCallsMessages';
import './MyCallsScreen.css';

/** The tone's own icon, except where it would say something else (the unverified tone's lock is not "no answer"). */
const LOOK: Record<NonNullable<HandledCall['disposition']>, { readonly tone: Tone; readonly icon?: IconName }> = {
  resolved: { tone: 'verified' }, callback_needed: { tone: 'warning', icon: 'clock' }, transferred: { tone: 'ai' }, no_answer: { tone: 'unverified', icon: 'phone-off' },
};

function ended(r: HandledCall): { readonly tone: Tone; readonly text: string; readonly icon?: IconName } {
  if (r.state === 'live') return { tone: 'live', text: m.live };
  if (r.taken_over) return { tone: 'human', text: m.takenOver };
  if (r.not_connected) return { tone: 'unverified', icon: 'phone-off', text: m.notConnected };
  if (r.disposition === 'transferred' && r.transferred_to !== null) return { ...LOOK.transferred, text: m.transferredTo(r.transferred_to) };
  if (r.disposition !== null) return { ...LOOK[r.disposition], text: m.ended[r.disposition] };
  return { tone: 'unverified', icon: 'minus', text: m.notRecorded };
}

const columns: readonly Column<HandledCall>[] = [
  { id: 'at', header: m.columns.at, cell: (r) => <span className="mycalls-nowrap">{r.at === null ? m.unknownTime : formatDateTime(r.at)}</span> },
  { id: 'ended', header: m.columns.ended, cell: (r) => { const e = ended(r); return <Pill tone={e.tone} {...(e.icon === undefined ? {} : { icon: e.icon })}>{e.text}</Pill>; } },
  { id: 'call', header: m.columns.call, cell: (r) => <span className="mono mycalls-nowrap" aria-label={m.callLabel(r.call)}>…{r.call}</span> },
  { id: 'channel', header: m.columns.channel, cell: (r) => m.channel[r.channel] },
  { id: 'line', header: m.columns.line, cell: (r) => (r.line === null ? m.noLine : <span className="mono mycalls-nowrap">{r.line}</span>) },
  { id: 'length', header: m.columns.length, cell: (r) => <span className="mycalls-nowrap">{r.seconds === null ? m.noLength : formatDurationWords(r.seconds)}</span> },
  { id: 'summary', header: m.columns.summary, cell: (r) => (r.summary ? m.summary.yes : m.summary.no) },
];

/** The signed-in agent's or supervisor's own handled calls, newest first, paged. Read only: no row opens anything. */
export default function MyCallsScreen() {
  const me = useMe();
  const [offset, setOffset] = useState(0);
  const q = useMyCalls(offset);
  const total = q.data?.total ?? 0;
  // The list shrank under the reader (calls aged out): step back to the last page that exists.
  const lastOffset = Math.max(0, Math.ceil(total / PAGE) - 1) * PAGE;
  if (q.data && offset > lastOffset) setOffset(lastOffset);
  let body;
  if (q.isError) {
    const e = q.error;
    body = isApiError(e) && e.forbidden
      ? <ForbiddenNotice what={m.forbiddenWhat} needed={rolesFor('desk.handle')} yours={roleName(me.roles)} />
      : <ErrorState title={m.error.title} onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{m.error.body}</ErrorState>;
  } else if (!q.data) body = <SkeletonRows label={m.loading} />;
  else if (q.data.items.length === 0) body = <EmptyState title={m.empty.title}>{m.empty.body}</EmptyState>;
  else {
    const rows = q.data.items;
    body = (
      <>
        <Table label={m.tableLabel} columns={columns} rows={rows} getRowId={(r) => `${String(offset + rows.indexOf(r))}-${r.call}`} />
        {total > PAGE && (
          <div className="mycalls-pager">
            <Button size="sm" {...(offset === 0 ? { disabledReason: m.firstPage } : {})} onClick={() => { setOffset(Math.max(0, offset - PAGE)); }}>{m.previous}</Button>
            <span aria-live="polite">{m.range(offset + 1, offset + rows.length + q.data.dropped, total)}</span>
            <Button size="sm" {...(offset + PAGE >= total ? { disabledReason: m.lastPage } : {})} onClick={() => { setOffset(offset + PAGE); }}>{m.next}</Button>
          </div>
        )}
      </>
    );
  }
  return (
    <div className="col g4">
      <PageHeader title={m.title}>{m.intro}</PageHeader>
      <Panel title={m.tableLabel} headingLevel={2} body="flat">{body}<DroppedNote count={q.data?.dropped} /></Panel>
    </div>
  );
}
