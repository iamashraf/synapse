import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, type FlowSummary, type FlowVersionInfo } from '@/api';
import { useCan } from '@/auth';
import { Pill, UntrustedText, formatVersion } from '@/ui';
import { diffGraphs, impactSummary } from '../diff';
import { newestFirst } from '../format';
import { messages } from '../messages';
import { useVersionPair } from '../queries';
import './Views.css';

const m = messages.publish.impact;

/** What publishing `info` changes for callers: what is in it, which phone numbers it leaves alone, and how to undo. */
export function PublishImpact({ flow, info }: { readonly flow: FlowSummary; readonly info: FlowVersionInfo }) {
  const can = useCan();
  const lines = useQuery({ ...apiQuery(endpoints.lines), enabled: can('lines.read') }).data;
  // Compared with the published version, else the one just before this.
  const older = newestFirst(flow.versions).filter((v) => v.version.localeCompare(info.version, 'en', { numeric: true }) < 0);
  const base = flow.active !== null && older.some((v) => v.version === flow.active) ? flow.active : older[0]?.version;
  // Roll back is not offered for a rejected version, so the undo line names the newest older one that has it.
  const undoTo = older.find((v) => v.version === base && v.state !== 'rejected')?.version ?? older.find((v) => v.state !== 'rejected')?.version;
  const pair = useVersionPair(flow.name, base ?? '', info.version, base !== undefined);
  const version = formatVersion(info.version);
  const label = (id: string) => lines?.items.find((l) => l.id === id)?.label ?? id;
  const summary = () => {
    if (base === undefined) return m.first;
    if (pair.from.isError || pair.to.isError) return m.failed;
    if (pair.from.data === undefined || pair.to.data === undefined) return m.loading;
    return impactSummary(diffGraphs(pair.from.data.graph, pair.to.data.graph));
  };
  const bindings = flow.bindings;
  const here = bindings?.some((b) => b.version === info.version) ?? false;
  return (
    <div className="flows-impact">
      <section>
        <h3>{m.contents(version)}</h3>
        <p>{summary()}</p>
      </section>
      <section>
        <h3>{m.phones}</h3>
        {bindings === undefined ? (
          <p>{m.unlisted}</p>
        ) : (
          <>
            {bindings.length > 0 && (
              <table aria-label={m.phones}>
                <tbody>
                  {bindings.map((b) => (
                    <tr key={b.line}>
                      <td><UntrustedText text={label(b.line)} /></td>
                      <td>{b.version === info.version ? m.already(version) : m.stays(formatVersion(b.version))}</td>
                      <td>{b.testOnly ? <Pill tone="unverified">{m.testOnly}</Pill> : <span className="hint">{m.liveCallers}</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {!here && <p>{m.noneOnThis(version)}</p>}
          </>
        )}
      </section>
      {undoTo !== undefined && <p className="hint">{m.undo(formatVersion(undoTo))}</p>}
    </div>
  );
}
