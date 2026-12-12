import { useId, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError, request, type CorrectionView } from '@/api';
import { Banner, Button, ConfirmDialog, ErrorState, Icon, Panel, SkeletonRows, UntrustedText } from '@/ui';
import { correctionMessages as m } from './correctionMessages';
import { approvalsTestIds } from './testIds';
import './approvals.css';

export const CORRECTION_POLL_MS = 3000;

type FixCard = NonNullable<CorrectionView['correction']>['current'];
interface Sent { readonly current: FixCard; readonly value: FixCard }
interface Notice { readonly tone: 'verified' | 'warning'; readonly text: string }

const cardText = (c: FixCard) => `${m.kinds[c.kind]} · ${m.statuses[c.status] ?? m.otherStatus}`;
const cardName = (c: FixCard) => `${m.kinds[c.kind].toLowerCase()} (${c.card})`;

function CardLine({ card }: { readonly card: FixCard }) {
  return <><Icon name="card" size="sm" /> {cardText(card)} <span className="mono xs muted">{card.card}</span></>;
}

/**
 * A person corrects the card the assistant captured for its pending action on a live call (shown with calls.correct; the server
 * decides). The change is compare-and-set on the card the person saw, and the caller hears the new card and says yes again.
 */
export function CorrectionPanel({ callId }: { readonly callId: string }) {
  const query = useQuery({ ...apiQuery(endpoints.callCorrection, { params: { id: callId } }), refetchInterval: CORRECTION_POLL_MS, staleTime: 0 });
  const [pick, setPick] = useState<string>();
  /** What the confirm dialog shows and sends: fixed when it opens, so a poll in between cannot change what is confirmed. */
  const [sent, setSent] = useState<Sent>();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<{ readonly title: string; readonly body: string }>();
  const [notice, setNotice] = useState<Notice>();
  const radioName = useId();

  const gone = isApiError(query.error) && query.error.status === 404; // the call ended: nothing is left to correct
  const fix = gone ? null : query.data?.correction ?? null;
  const chosen = fix?.options.find((o) => o.card === pick); // a poll that drops the picked card clears the pick
  const close = () => { setSent(undefined); setProblem(undefined); };

  const confirm = () => {
    if (sent === undefined) return;
    setBusy(true);
    setProblem(undefined);
    request(endpoints.callCorrect, { params: { id: callId }, body: { field: 'card', value: sent.value.card, current: sent.current.card } }).then(
      () => { setNotice({ tone: 'verified', text: m.done }); setPick(undefined); close(); },
      (error: unknown) => {
        const status = isApiError(error) ? error.status : undefined;
        if (status === 409 || status === 400 || status === 404) { setNotice({ tone: 'warning', text: m.changed }); setPick(undefined); close(); } else setProblem(m.failed);
      },
    ).finally(() => { setBusy(false); void query.refetch(); });
  };

  let body;
  if (gone || (query.data && fix === null)) {
    body = <p className="sm muted" data-testid={approvalsTestIds.correctionNone}>{m.none}</p>;
  } else if (fix !== null) {
    body = (
      <div className="col g3">
        {query.isError && <Banner tone="warning" title={m.stale.title}>{m.stale.body}</Banner>}
        <div className="col g1">
          <b>{(m.actions as Readonly<Record<string, string>>)[fix.action] ?? fix.action}</b>
          {query.data && <span className="sm muted"><UntrustedText text={query.data.callerLabel} /></span>}
          <span className="sm appr-cardline">{m.captured}: <CardLine card={fix.current} /></span>
        </div>
        {fix.options.length === 0 ? <p className="sm">{m.noOptions}</p> : (
          <fieldset className="appr-pick">
            <legend className="sm">{m.pick}</legend>
            {fix.options.map((o) => (
              <label key={o.card} className="appr-option">
                <input type="radio" name={radioName} value={o.card} checked={pick === o.card} onChange={() => { setPick(o.card); setNotice(undefined); }} />
                <CardLine card={o} />
              </label>
            ))}
          </fieldset>
        )}
        {fix.options.length > 0 && (
          <div className="row wrap">
            <Button variant="sensitive" icon="card" {...(chosen === undefined ? { disabledReason: m.pickFirst } : {})}
              onClick={() => { if (chosen) { setProblem(undefined); setSent({ current: fix.current, value: chosen }); } }}>{m.change}</Button>
          </div>
        )}
      </div>
    );
  } else if (query.isError) {
    body = <ErrorState title={m.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{m.error.body}</ErrorState>;
  } else {
    body = <SkeletonRows label={m.loading} rows={2} />;
  }

  return (
    <Panel title={m.title}>
      <div className="col g3" data-testid={approvalsTestIds.correction}>
        <p className="xs muted">{m.caption}</p>
        <div className="appr-notice" aria-live="polite" aria-label={m.updates}>{notice && <Banner tone={notice.tone} title={notice.text} />}</div>
        {body}
      </div>
      <ConfirmDialog
        open={sent !== undefined}
        title={m.confirmTitle}
        consequence={sent === undefined ? '' : m.consequence(cardName(sent.current), cardName(sent.value))}
        confirmLabel={m.confirm}
        busy={busy}
        problem={problem && <Banner tone="danger" role="alert" title={problem.title}>{problem.body}</Banner>}
        onConfirm={confirm}
        onCancel={() => { if (!busy) close(); }}
      />
    </Panel>
  );
}
