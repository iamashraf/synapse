import { useEffect, useId, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError, request, type Approval, type DecideBody, type RejectReason } from '@/api';
import { useMe } from '@/auth';
import {
  Banner, Button, DroppedNote, EmptyState, ErrorState, Field, ForbiddenState, Icon, PageHeader, Pill, RadioGroup, SkeletonRows, UntrustedText, cx, formatDuration, useNow,
} from '@/ui';
import { messages as m } from './messages';
import { approvalsTestIds } from './testIds';
import './approvals.css';

export const APPROVALS_POLL_MS = 2000;
/** The server's lease is 30 s; the claim is renewed once less than this is left. */
export const RENEW_BELOW_S = 10;
const URGENT_BELOW_S = 15;
/** synapse/interventions.py NOTE_MAX: the server refuses a longer note. */
const NOTE_MAX = 200;
const reasons = Object.keys(m.reasons) as RejectReason[];

type Outcome = 'approve' | 'reject' | 'edit';
/** What goes with the outcome: the card for an edit, the closed reason and an optional staff note for a reject. */
interface Detail { readonly card?: string; readonly reason?: RejectReason; readonly note?: string }
interface Notice { readonly tone: 'verified' | 'warning'; readonly text: string }

const cardText = (card: Approval['card']) => (card === null ? m.noCard : m.card(m.kinds[card.kind], card.status));

/** What a cardless action will run with (a dispute's payment, a forget's scope), exactly as the review row holds it. */
function PayloadLines({ payload }: { readonly payload: Readonly<Record<string, string>> }) {
  return (
    <dl className="sm appr-payload" data-testid={approvalsTestIds.payload}>
      {Object.entries(payload).map(([k, v]) => (
        <div key={k} className="appr-payload-row">
          <dt className="muted">{m.payload[k] ?? k}</dt>
          <dd><UntrustedText text={k === 'scope' ? m.scopes[v] ?? v : v} /></dd>
        </div>
      ))}
    </dl>
  );
}

interface CardProps {
  readonly approval: Approval;
  readonly user: string;
  readonly elapsed: number;
  readonly decided: Outcome | undefined;
  readonly busy: boolean;
  readonly onClaim: () => void;
  readonly onDecide: (outcome: Outcome, detail?: Detail) => void;
}

function ApprovalCard({ approval: a, user, elapsed, decided, busy, onClaim, onDecide }: CardProps) {
  const [mode, setMode] = useState<'edit' | 'reject'>();
  const [pick, setPick] = useState<string>();
  const [reason, setReason] = useState<RejectReason | null>(null);
  const [note, setNote] = useState('');
  const radioName = useId();
  const reasonLabel = useId();
  const noteCount = useId();
  // Whole seconds, rounded up like the offer countdown: 0 only once the time has really run out.
  const left = Math.max(0, Math.ceil(a.deadlineIn - elapsed));
  const expired = left <= 0;
  const holder = a.claimedBy === null ? 'none' : a.claimedBy.toLowerCase() === user ? 'you' : 'other';
  const leaseLeft = Math.max(0, Math.ceil((a.leaseIn ?? 0) - elapsed));
  const canEdit = a.editable.includes('card') && a.options.length > 0;
  const action = (m.tools as Readonly<Record<string, string>>)[a.tool] ?? a.tool;
  const holderPill = {
    none: <Pill tone="unverified" icon="flag">{m.holder.none}</Pill>,
    you: <Pill tone="human">{m.holder.you}</Pill>,
    other: <Pill tone="unverified" icon="lock">{m.holder.other(a.claimedBy ?? '')}</Pill>,
  }[holder];

  let actions;
  if (decided !== undefined) {
    actions = <Pill tone={decided === 'reject' ? 'unverified' : 'verified'} icon="check">{decided === 'reject' ? m.rejected : m.approved}</Pill>;
  } else if (holder !== 'you') {
    const reason = expired ? m.expired : holder === 'other' ? m.heldBy(a.claimedBy ?? '') : undefined;
    actions = <Button icon="flag" loading={busy} {...(reason === undefined ? {} : { disabledReason: reason })} onClick={onClaim}>{m.claim}</Button>;
  } else if (mode === 'edit') {
    actions = (
      <div className="col">
        <fieldset className="appr-pick">
          <legend className="sm">{m.pickCard}</legend>
          {a.options.map((o) => (
            <label key={o.card} className="appr-option">
              <input type="radio" name={radioName} value={o.card} checked={pick === o.card} onChange={() => { setPick(o.card); }} />
              <Icon name="card" size="sm" /> {cardText(o)}
            </label>
          ))}
        </fieldset>
        <div className="row wrap">
          <Button variant="primary" icon="check" loading={busy} {...(expired ? { disabledReason: m.expired } : pick === undefined ? { disabledReason: m.pickFirst } : {})}
            onClick={() => { if (pick !== undefined) onDecide('edit', { card: pick }); }}>{m.approveWith}</Button>
          <Button variant="quiet" onClick={() => { setMode(undefined); setPick(undefined); }}>{m.keepCard}</Button>
        </div>
      </div>
    );
  } else if (mode === 'reject') {
    const trimmed = note.trim();
    actions = (
      <div className="col appr-reject">
        <span className="sm appr-label" id={reasonLabel}>{m.reasonLegend}</span>
        <RadioGroup labelledBy={reasonLabel} value={reason} options={reasons.map((r) => ({ value: r, label: m.reasons[r] }))} onChange={setReason} />
        <Field label={m.noteLabel} hint={m.noteHint}>
          {(c) => <textarea {...c} aria-describedby={`${c['aria-describedby'] ?? ''} ${noteCount}`.trim()} className="in appr-note" rows={2} value={note} maxLength={NOTE_MAX} autoComplete="off" onChange={(e) => { setNote(e.target.value); }} />}
        </Field>
        <span className="xs muted" id={noteCount}>{m.noteCount(trimmed.length, NOTE_MAX)}</span>
        <div className="row wrap">
          <Button variant="danger" icon="x" loading={busy} {...(expired ? { disabledReason: m.expired } : reason === null ? { disabledReason: m.reasonFirst } : {})}
            onClick={() => { if (reason !== null) onDecide('reject', trimmed === '' ? { reason } : { reason, note: trimmed }); }}>{m.rejectWith}</Button>
          <Button variant="quiet" onClick={() => { setMode(undefined); setReason(null); setNote(''); }}>{m.back}</Button>
        </div>
      </div>
    );
  } else {
    const blocked = expired ? { disabledReason: m.expired } : {};
    actions = (
      <div className="row wrap">
        <Button variant="primary" icon="check" loading={busy} {...blocked} onClick={() => { onDecide('approve'); }}>{m.approve}</Button>
        <Button variant="danger" icon="x" {...(busy ? { loading: true } : blocked)} onClick={() => { setMode('reject'); }}>{m.reject}</Button>
        {canEdit && <Button variant="quiet" icon="card" onClick={() => { setMode('edit'); }}>{m.changeCard}</Button>}
      </div>
    );
  }

  return (
    <li className={cx('appr-card', holder === 'you' && decided === undefined && 'mine', decided !== undefined && 'decided')}
      data-testid={approvalsTestIds.card} data-approval-id={a.id} aria-label={m.groupLabel(action, a.callerLabel)}>
      <div className="appr-main">
        <div className="appr-head">
          <b>{action}</b>
          {holderPill}
        </div>
        <span className="sm muted"><UntrustedText text={a.callerLabel} /> · <UntrustedText text={a.line} /></span>
        {a.card === null && a.payload ? <PayloadLines payload={a.payload} /> : <span className="sm appr-cardline"><Icon name="card" size="sm" /> {cardText(a.card)}</span>}
      </div>
      <div className="appr-clock">
        <span className="xs muted">{m.answerWithin}</span>
        <Pill tone={left < URGENT_BELOW_S ? 'danger' : 'unverified'} icon="timer">{expired ? m.timeUp : formatDuration(left)}</Pill>
        {holder === 'you' && decided === undefined && <span className="xs muted">{m.holdFor} {formatDuration(leaseLeft)}</span>}
      </div>
      <div className="appr-actions">{actions}</div>
    </li>
  );
}

/** Staff review of a pending bank action: claim it, then approve, reject or approve with another card. The server decides everything. */
export default function ApprovalsScreen() {
  const query = useQuery({ ...apiQuery(endpoints.approvals), refetchInterval: APPROVALS_POLL_MS, staleTime: 0 });
  const client = useQueryClient();
  const user = useMe().name.toLowerCase();
  const now = useNow();
  const [notice, setNotice] = useState<Notice>();
  const [decided, setDecided] = useState<ReadonlyMap<string, Outcome>>(new Map());
  const [busy, setBusy] = useState<string>();
  /** Claim answers run ahead of the poll: a claim bumps the version, so the next request must use the newer one. */
  const versions = useRef(new Map<string, number>());
  /** id -> the list fetch a renewal was tried for: one try per fetch, so a list that stops refreshing cannot loop claims. */
  const renewed = useRef(new Map<string, number>());
  /** id -> the renewal in flight: a decision waits for it, so it carries the version the claim answered with. */
  const renewing = useRef(new Map<string, Promise<void>>());

  const data = query.data;
  const elapsed = Math.max(0, (now - query.dataUpdatedAt) / 1000);
  const versionOf = (a: Approval) => Math.max(a.version, versions.current.get(a.id) ?? 0);
  const refresh = () => client.invalidateQueries({ queryKey: [endpoints.approvals.key] });

  const failed = (error: unknown) => {
    const status = isApiError(error) ? error.status : undefined;
    setNotice({ tone: 'warning', text: status === 409 ? m.conflict : status === 422 ? m.editRefused : m.failed });
  };

  const claim = async (a: Approval) => {
    const got = await request(endpoints.approvalClaim, { params: { rid: a.id }, body: { version: versionOf(a) } });
    versions.current.set(a.id, got.version);
  };

  const run = (a: Approval, work: () => Promise<void>) => {
    setBusy(a.id);
    setNotice(undefined);
    work().catch(failed).finally(() => { setBusy(undefined); void refresh(); });
  };

  const onDecide = (a: Approval, outcome: Outcome, detail: Detail = {}) => {
    run(a, async () => {
      await renewing.current.get(a.id);
      const version = versionOf(a);
      const { card = '', reason, note } = detail;
      const body: DecideBody = outcome === 'edit' ? { outcome, version, card }
        : outcome === 'reject' ? { outcome, version, ...(reason === undefined ? {} : { reason }), ...(note === undefined ? {} : { note }) }
        : { outcome, version };
      await request(endpoints.approvalDecide, { params: { rid: a.id }, body });
      setDecided((before) => new Map(before).set(a.id, outcome));
      setNotice({ tone: 'verified', text: m.done[outcome] });
    });
  };

  // Keep a held claim alive while it is on screen: re-claim once less than RENEW_BELOW_S of the lease is left.
  useEffect(() => {
    for (const a of data?.approvals ?? []) {
      const mine = a.claimedBy !== null && a.claimedBy.toLowerCase() === user;
      if (!mine || decided.has(a.id) || renewed.current.get(a.id) === query.dataUpdatedAt) continue;
      if ((a.leaseIn ?? 0) - elapsed >= RENEW_BELOW_S) continue;
      renewed.current.set(a.id, query.dataUpdatedAt);
      const renewal = claim(a).catch(failed).finally(() => { renewing.current.delete(a.id); void refresh(); });
      renewing.current.set(a.id, renewal);
    }
  });

  let body;
  if (data) {
    body = data.approvals.length === 0 ? (
      <EmptyState title={m.empty.title}>{m.empty.body}</EmptyState>
    ) : (
      <ul className="appr-list" aria-label={m.listLabel}>
        {data.approvals.map((a) => (
          <ApprovalCard
            key={a.id}
            approval={a}
            user={user}
            elapsed={elapsed}
            decided={decided.get(a.id)}
            busy={busy === a.id}
            onClaim={() => { run(a, () => claim(a)); }}
            onDecide={(outcome, detail) => { onDecide(a, outcome, detail); }}
          />
        ))}
      </ul>
    );
  } else if (isApiError(query.error) && query.error.forbidden) {
    body = <ForbiddenState>{m.forbidden}</ForbiddenState>;
  } else if (query.isError) {
    body = (
      <div data-testid={approvalsTestIds.error}>
        <ErrorState title={m.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{m.error.body}</ErrorState>
      </div>
    );
  } else {
    body = <SkeletonRows label={m.loading} />;
  }

  return (
    <>
      <PageHeader title={m.title}>{m.subtitle}</PageHeader>
      <div className="appr-notice" aria-live="polite" aria-label={m.decisions} data-testid={approvalsTestIds.notice}>
        {notice && <Banner tone={notice.tone} title={notice.text} />}
      </div>
      {data && query.isError && <div className="appr-notice"><Banner tone="warning" title={m.stale.title}>{m.stale.body}</Banner></div>}
      {body}
      <DroppedNote count={data?.dropped} />
    </>
  );
}
