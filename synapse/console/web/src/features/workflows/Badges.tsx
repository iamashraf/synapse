import { Icon, Pill, formatVersion } from '@/ui';
import { messages } from './messages';

/** The plain note every Workflows screen carries: what "live" means for calls. */
export function LiveNote() {
  return <p className="wf-note sm" data-testid="wf-live-note"><Icon name="info" size="sm" /> {messages.liveNote}</p>;
}

/** A gate status from the server. Anything but "passed" is never shown as a pass. */
export function GateBadge({ status }: { readonly status: string | null | undefined }) {
  if (status === null || status === undefined) return <span className="muted">{messages.gateNotRun}</span>;
  return <Pill tone={messages.gateTone[status] ?? 'warning'}>{messages.gateStatus[status] ?? status}</Pill>;
}

export function Badges({ disabled, regate }: { readonly disabled: boolean; readonly regate: boolean }) {
  if (!disabled && !regate) return null;
  return (
    <span className="wf-badges">
      {disabled && <Pill tone="danger" icon="stop">{messages.disabled}</Pill>}
      {regate && <Pill tone="warning">{messages.regate}</Pill>}
    </span>
  );
}

/** Test and Live pills for one object, or for one version (`only`). */
export function EnvPills({ test, live, canary, only }: { readonly test: string | null; readonly live: string | null; readonly canary?: { readonly version: string; readonly share: number } | undefined; readonly only?: string }) {
  const showTest = test !== null && (only === undefined || only === test);
  const showLive = live !== null && (only === undefined || only === live);
  return (
    <span className="wf-badges">
      {showTest && <Pill tone="unverified" icon="flow">{messages.envTest(formatVersion(test))}</Pill>}
      {showLive && <Pill tone="verified">{messages.envLive(formatVersion(live))}</Pill>}
      {canary && (only === undefined || only === canary.version) && <Pill tone="warning">{messages.envCanary(formatVersion(canary.version), canary.share)}</Pill>}
      {only === undefined && test === null && <Pill tone="unverified" icon="minus">{messages.noTest}</Pill>}
      {only === undefined && live === null && <Pill tone="unverified" icon="minus">{messages.noLive}</Pill>}
    </span>
  );
}
