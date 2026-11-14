import { RoleSwitcher } from '@/auth/RoleSwitcher';
import { dropFixtureStream } from '@/live/fixtureSource';
import { Button } from '@/ui';

/** Developer tools for fixture mode: switch the fake user, simulate a live-stream outage. Never in a normal build. */
export default function FixtureTools() {
  return (
    <div className="row g3">
      <RoleSwitcher />
      <Button size="sm" onClick={dropFixtureStream}>
        Drop live stream
      </Button>
    </div>
  );
}
