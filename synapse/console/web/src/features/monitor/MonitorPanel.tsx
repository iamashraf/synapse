import { useEffect, useRef, useState } from 'react';
import { endpoints, isApiError, request } from '@/api';
import { Banner, Button, Panel, Pill } from '@/ui';
import { messages as m } from './messages';
import './monitor.css';
import { defaultJoins, type Joins, type ListenRoom, type TalkRoom } from './transport';

const RENEW_MS = 30_000; // the server's lease is 90 s
type Mode = 'listen' | 'whisper';
interface Problem { readonly title: string; readonly body: string }
type Errors = typeof m.errors;

function problemOf(error: unknown): Problem {
  const code = isApiError(error) ? error.code : undefined;
  return code !== undefined && code in m.errors && code !== 'generic' && code !== 'joinFailed' ? m.errors[code as keyof Errors] : m.errors.generic;
}

/** Listen-in and whisper for a supervisor (the app shows it only with calls.monitor; the server decides). Holds no token past the join. */
export function MonitorPanel({ callId, ended, joins = defaultJoins }: { readonly callId: string; readonly ended: boolean; readonly joins?: Joins }) {
  const [mode, setMode] = useState<Mode | undefined>();
  const [busy, setBusy] = useState(false);
  const [talking, setTalking] = useState(false);
  const [problem, setProblem] = useState<Problem | undefined>();
  const [note, setNote] = useState('');
  const rooms = useRef<{ listen?: ListenRoom; talk?: TalkRoom; active: boolean }>({ active: false });

  const stop = (why = '') => {
    const r = rooms.current;
    const had = r.active;
    void r.listen?.leave();
    void r.talk?.leave();
    rooms.current = { active: false };
    setMode(undefined); setTalking(false); setBusy(false);
    if (why) setNote(why);
    if (had) request(endpoints.monitorStop, { params: { id: callId } }).catch(() => { setNote(m.stopFailed); }); // the server keeps the monitor and retries, and the lease ends it
  };
  const dead = useRef(false); // set on unmount: a join that resolves after it must not keep a room open
  const stopRef = useRef(stop);
  useEffect(() => { stopRef.current = stop; });
  // Leaving the screen, or the call ending, closes both rooms and tells the server.
  useEffect(() => () => { dead.current = true; if (rooms.current.active) stopRef.current(); }, []);
  useEffect(() => { if (ended && rooms.current.active) stopRef.current(m.endedStatus); }, [ended]);

  const gone = () => dead.current; // a function, so each check after an await is read afresh
  // Runs only after unmount, so there is no panel to show a failure on; the lease ends the monitor.
  const abandon = () => { request(endpoints.monitorStop, { params: { id: callId } }).catch(() => undefined); };
  // The lease: the server ends a monitor that is not renewed, so a closed tab or a removed role cannot keep listening.
  useEffect(() => {
    if (mode === undefined) return;
    const id = setInterval(() => { request(endpoints.monitorRenew, { params: { id: callId } }).catch(() => { stopRef.current(m.lapsed); }); }, RENEW_MS);
    return () => { clearInterval(id); };
  }, [mode, callId]);

  const start = async (wanted: Mode) => {
    setBusy(true); setProblem(undefined); setNote('');
    rooms.current.active = true; // from here a failure must tell the server too
    try {
      const got = await request(endpoints.monitorStart, { params: { id: callId }, body: { mode: wanted } });
      if (gone()) { abandon(); return; }
      try {
        const l = await joins.listen(got.wsUrl, got.listen, () => { stopRef.current(m.lost); });
        if (gone()) { void l.leave(); abandon(); return; }
        rooms.current.listen = l;
        if (wanted === 'whisper') {
          if (got.aside === null) throw new Error('no aside');
          const t = await joins.talk(got.wsUrl, got.aside, () => { stopRef.current(m.lost); });
          if (gone()) { void t.leave(); abandon(); return; }
          rooms.current.talk = t;
        }
      } catch {
        stop();
        setProblem(m.errors.joinFailed);
        return;
      }
      setMode(wanted); setBusy(false);
    } catch (error) {
      rooms.current = { active: false };
      setBusy(false);
      setProblem(problemOf(error));
    }
  };
  const toggleTalk = () => {
    const next = !talking;
    rooms.current.talk?.setTalking(next).then(() => { setTalking(next); setProblem(undefined); }, () => { setProblem({ title: m.errors.generic.title, body: m.micDenied }); });
  };

  const active = mode !== undefined;
  return (
    <Panel title={m.title}>
      <div className="col g3">
        <p className="xs muted">{m.caption}</p>
        {problem && <Banner tone="danger" role="alert" title={problem.title}>{problem.body}</Banner>}
        <div className="row g2 monitor-actions">
          {active ? (
            <>
              <Pill tone="live" icon="ear">{mode === 'whisper' ? 'Whisper' : 'Listening'}</Pill>
              {mode === 'whisper' && <Button icon={talking ? 'mic' : 'mic-off'} aria-pressed={talking} onClick={toggleTalk}>{m.talk}</Button>}
              <Button variant="danger" onClick={() => { stop(); }}>{m.stop}</Button>
            </>
          ) : (
            <>
              <Button variant="sensitive" icon="ear" {...(ended ? { disabledReason: m.ended } : {})} loading={busy} onClick={() => { void start('listen'); }}>{busy ? m.starting : m.listen}</Button>
              <Button variant="sensitive" icon="mic" {...(ended ? { disabledReason: m.ended } : {})} loading={busy} onClick={() => { void start('whisper'); }}>{m.whisper}</Button>
            </>
          )}
        </div>
        <span role="status" className="xs">{active ? (mode === 'whisper' ? (talking ? m.talking : m.whispering) : m.listening) : note}</span>
      </div>
    </Panel>
  );
}
