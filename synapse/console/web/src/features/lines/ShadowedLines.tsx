import { useCallback } from 'react';
import { isApiError } from '@/api';
import { useCan } from '@/auth';
import { DroppedNote, EmptyState, ErrorState, IdText, Panel, Pill, SkeletonRows, Table, type Column } from '@/ui';
import { messages } from './messages';
import { useLines, useShadowedLines } from './queries';

const m = messages.shadowed;

/** Studio lines whose callers a flows/ line takes. The studio_shadowed alert links here (`/lines#shadowed`). */
export function ShadowedLines() {
  return useCan()('lines.read') ? <Section /> : null;
}

function Section() {
  const query = useShadowedLines();
  // Arrive only once both lists have their height, or the table above pushes the focused section off screen.
  const settled = !useLines().isPending && !query.isPending;
  // Opened at the anchor: the router does not scroll to it, and focus tells a screen reader where it landed.
  const arrive = useCallback((node: HTMLElement | null) => {
    if (node && window.location.hash === '#shadowed') node.focus();
  }, []);
  type Row = NonNullable<typeof query.data>['items'][number];
  const columns: readonly Column<Row>[] = [
    { id: 'line', header: m.columns.line, cell: (row) => <IdText value={row.line} /> },
    { id: 'reason', header: m.columns.reason, cell: (row) => <span className="lines-nowrap"><Pill tone="warning">{m.reason[row.reason]}</Pill></span> },
    { id: 'effect', header: m.columns.effect, cell: (row) => m.effect[row.reason](row.reaches) },
  ];
  let body = null;
  if (query.data) {
    const { items, dropped } = query.data;
    // Only unreadable rows: the note alone, never "none".
    if (items.length > 0) body = <Table label={m.title} columns={columns} rows={items} getRowId={(row) => row.line} />;
    else if (dropped === 0) body = <EmptyState title={m.empty.title}>{m.empty.body}</EmptyState>;
  } else if (query.isError) {
    body = (
      <ErrorState title={m.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>
        {m.error.body}
      </ErrorState>
    );
  } else body = <SkeletonRows label={m.loading} />;
  // The Panel is the named region; this group is what the anchor focuses, so it needs the name too.
  return (
    <div id="shadowed" role="group" aria-label={m.title} tabIndex={-1} ref={settled ? arrive : null}>
      <Panel title={m.title} headingLevel={2} body="flat">
        {body}
        <DroppedNote count={query.data?.dropped} />
      </Panel>
    </div>
  );
}
