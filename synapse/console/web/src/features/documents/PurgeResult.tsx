import { Fragment } from 'react';
import { formatDate, Pill, UntrustedText } from '@/ui';
import { messages as m } from './messages';
import type { Purged } from './queries';

const TONE = { pending: 'warning', verified: 'unverified', complete: 'verified', not_held: 'unverified', failed: 'danger' } as const;

/** What a purge did at each provider: its state and, per store, hidden or erased. Shared by the dialog and the detail panel. */
export function PurgeResult({ p }: { readonly p: Purged }) {
  return (
    <>
      <dl className="dc-kv">
        {p.providers.map((r) => (
          <Fragment key={r.provider}>
            <dt className="mono">{m.sync.providerLabel(r.provider)}</dt>
            <dd>
              <Pill tone={TONE[r.state]}>{m.purge.states[r.state]}</Pill>
              {r.overdue === true && <> <Pill tone="danger">{m.purge.overdue}</Pill></>}
              {r.code !== undefined && <span className="sm"> {m.purge.code(r.code)}</span>}
              <ul className="dc-list sm">
                {Object.entries(r.stores).map(([store, how]) => <li key={store} className="mono">{m.purge.line(store, m.purge.stores[how])}</li>)}
                {r.backups_expire_on !== undefined && <li>{m.purge.expires(formatDate(r.backups_expire_on, { timeZone: 'UTC' }))}</li>}
              </ul>
            </dd>
          </Fragment>
        ))}
      </dl>
      {p.manual.length > 0 && <ManualNotice names={p.manual} />}
    </>
  );
}

export function ManualNotice({ names }: { readonly names: readonly string[] }) {
  return (
    <div className="dc-manual" role="note">
      <strong>{m.purge.manualTitle}</strong>
      <ul className="dc-list">{names.map((n) => <li key={n}><UntrustedText text={m.purge.manual(n)} /></li>)}</ul>
    </div>
  );
}
