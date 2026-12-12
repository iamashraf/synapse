// Review mode: only rendered when the local review server (kept outside the repo) serves the page (window.DEMO_REVIEW).
// The committed file:// page never sets that flag, so it has no approve or publish controls.
import { useCallback, useEffect, useRef, useState } from 'react';
import { formatTime } from './logic.ts';
import { Player } from './Player.tsx';
import type { Demo, Manifest, TakeRow } from './types.ts';

interface State { takes: TakeRow[]; checklist: string[] }

const token = () => window.location.pathname.split('/')[1] ?? '';

async function fetchState(): Promise<State> {
  const r = await fetch('api/state');
  if (!r.ok) throw new Error(`HTTP ${String(r.status)}`);
  return (await r.json()) as State;
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Review-Token': token() }, body: JSON.stringify(body) });
  const data = (await r.json()) as T & { error?: string };
  if (!r.ok) throw new Error(data.error ?? `HTTP ${String(r.status)}`);
  return data;
}

const STATUS_LABEL = { pending: 'Pending', approved: 'Ready to publish', rejected: 'Rejected' } as const;

export function Review({ manifest }: { manifest: Manifest | undefined }) {
  const [state, setState] = useState<State | null>(null);
  const [error, setError] = useState('');
  const [sel, setSel] = useState<string>('');
  const [dialog, setDialog] = useState<{ plan: string; result?: string; busy: boolean } | null>(null);
  const dlg = useRef<HTMLDialogElement>(null);

  const load = useCallback(async () => {
    try { setState(await fetchState()); } catch (e) { setError(`Could not load the takes: ${(e as Error).message}`); }
  }, []);
  useEffect(() => {
    fetchState().then(setState, (e: unknown) => { setError(`Could not load the takes: ${(e as Error).message}`); });
  }, []);

  const takes = state?.takes ?? [];
  const take = takes.find((t) => `${t.slug}/${String(t.take)}` === sel) ?? takes[0];

  useEffect(() => {
    if (dialog && !dlg.current?.open) dlg.current?.showModal();
    if (!dialog && dlg.current?.open) dlg.current.close();
  }, [dialog]);

  const openDialog = async () => {
    setDialog({ plan: 'Loading what will happen...', busy: true });
    try {
      const r = await post<{ code: number; output: string }>('api/plan', {});
      setDialog({ plan: r.output, busy: false });
    } catch (e) { setDialog({ plan: `Could not get the plan: ${(e as Error).message}`, busy: false }); }
  };

  const runDialog = async () => {
    if (!dialog) return;
    setDialog({ ...dialog, busy: true });
    try {
      const r = await post<{ code: number; output: string }>('api/publish', {});
      setDialog({ ...dialog, busy: false, result: `${r.code === 0 ? 'Done.' : 'Failed.'}\n${r.output}` });
      await load();
    } catch (e) { setDialog({ ...dialog, busy: false, result: `Failed: ${(e as Error).message}` }); }
  };

  const demo: Demo | null = take ? {
    file: `media/${take.slug}/take-${String(take.take)}.mp4`, title: take.slug, ...(take.duration === null ? {} : { duration: take.duration }),
  } : null;
  const slugs = [...new Set(takes.map((t) => t.slug))];
  const approvedCount = takes.filter((t) => t.status === 'approved').length;

  return (
    <main className="page review">
      <header className="page-head review-head">
        <div>
          <h1>Review demo takes</h1>
          <p className="lede">Approve marks a take ready to publish, on this machine only. Nothing is copied into the repo until you press Publish approved and confirm. Nothing is committed or pushed.</p>
        </div>
        <div className="review-actions">
          <button type="button" className="btn btn-primary" disabled={approvedCount === 0} onClick={() => { void openDialog(); }}>Publish approved ({approvedCount})</button>
        </div>
      </header>
      {error && <p className="notice" role="alert">{error}</p>}
      {state && takes.length === 0 && <p className="notice" role="status">No staged takes. Stage one with the stage script in the demo sources.</p>}

      {take && demo && (
        <div className="review-grid">
          <nav className="queue" aria-label="Staged takes">
            {slugs.map((s) => (
              <section key={s}>
                <h2>{s}</h2>
                <ul>
                  {takes.filter((t) => t.slug === s).map((t) => {
                    const id = `${t.slug}/${String(t.take)}`;
                    return (
                      <li key={id}>
                        <button type="button" className={`row${t === take ? ' is-current' : ''}`} aria-current={t === take ? 'true' : undefined} onClick={() => { setSel(id); }}>
                          <span>Take {t.take}</span>
                          <span className={`tag status-${t.status}`}>{STATUS_LABEL[t.status]}</span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </section>
            ))}
          </nav>

          <section className="review-main" aria-label={`${demo.title}, take ${String(take.take)}`}>
            <h2 className="review-title">{demo.title}, take {take.take} <span className={`tag status-${take.status}`}>{STATUS_LABEL[take.status]}</span></h2>
            <p className="review-facts">
              {take.duration ? formatTime(take.duration) : 'length unknown'}, {(take.size / 1024 / 1024).toFixed(1)} MB, loudness {take.lufs === null ? 'not measured' : `${String(take.lufs)} LUFS`}, recorded {take.recordedAt.slice(0, 16).replace('T', ' ')}, spec {take.specCommit?.slice(0, 8) ?? 'unknown'}, sha256 {take.sha256.slice(0, 12)}
            </p>
            <Player key={`player-${take.slug}/${String(take.take)}`} manifest={manifest ?? { inputs: '', demos: [] }} demo={demo} startAt={null} embedded />
            <Decide key={`decide-${take.slug}/${String(take.take)}`} take={take} checklist={state?.checklist ?? []} onSaved={load} />
          </section>

        </div>
      )}

      <dialog ref={dlg} className="dialog" aria-labelledby="dlg-title" onClose={() => { setDialog(null); }}>
        {dialog && (
          <>
            <h2 id="dlg-title">Publish the approved takes?</h2>
            <p>Each take is copied into the repo's demos/ folder and staged with the rebuilt player. Nothing is committed or pushed.</p>
            <pre className="plan">{dialog.result ?? dialog.plan}</pre>
            <div className="bar">
              <button type="button" className="btn" onClick={() => { setDialog(null); }}>{dialog.result ? 'Close' : 'Cancel'}</button>
              {!dialog.result && (
                <button type="button" className="btn btn-primary" disabled={dialog.busy} onClick={() => { void runDialog(); }}>
                  Publish
                </button>
              )}
            </div>
          </>
        )}
      </dialog>
    </main>
  );
}

/** Checklist, note, Approve and Reject for one take. Keyed by take, so it starts fresh for each. */
function Decide({ take, checklist, onSaved }: { take: TakeRow; checklist: string[]; onSaved: () => Promise<void> }) {
  const [note, setNote] = useState(take.note);
  const [checks, setChecks] = useState<string[]>([]);
  const [msg, setMsg] = useState('');
  const all = checks.length === checklist.length;

  const decide = async (kind: 'approve' | 'reject') => {
    if (kind === 'reject' && !note.trim()) { setMsg('Write a note that says why, then Reject.'); return; }
    try {
      await post(`api/${kind}`, { slug: take.slug, take: take.take, note, checklist: checks });
      await onSaved();
      setMsg(kind === 'approve' ? `Take ${String(take.take)} is ready to publish. Nothing is copied yet.` : `Take ${String(take.take)} is rejected. Nothing tracked changed.`);
    } catch (e) { setMsg(`Not saved: ${(e as Error).message}`); }
  };

  return (
    <form className="decide" onSubmit={(e) => { e.preventDefault(); void decide('approve'); }}>
      <fieldset>
        <legend>Checklist</legend>
        {checklist.map((c) => (
          <label key={c} className="check">
            <input type="checkbox" checked={checks.includes(c)} onChange={(e) => { const on = e.currentTarget.checked; setChecks((old) => (on ? [...old, c] : old.filter((x) => x !== c))); }} />
            <span>{c}</span>
          </label>
        ))}
      </fieldset>
      <label className="field">
        <span>Note (needed to reject)</span>
        <textarea rows={3} value={note} onChange={(e) => { setNote(e.currentTarget.value); }} />
      </label>
      <div className="bar">
        <button type="submit" className="btn" disabled={!all}>Approve</button>
        <button type="button" className="btn btn-danger" onClick={() => { void decide('reject'); }}>Reject</button>
        {!all && <span className="hint">Tick every item to approve.</span>}
      </div>
      <p role="status" className="hint">{msg}</p>
    </form>
  );
}
