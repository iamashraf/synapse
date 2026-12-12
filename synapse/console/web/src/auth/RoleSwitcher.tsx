import { useQueryClient } from '@tanstack/react-query';
import { useSyncExternalStore } from 'react';
import {
  fixtureUserKeys,
  getFixtureUser,
  isUserKey,
  setFixtureUser,
  subscribeFixtureUser,
} from '@/api/fixtures/control';
import { Select } from '@/ui';

/**
 * Switches the fake signed-in user. Only FixtureTools renders it, and the shell loads that only in fixture mode.
 */
export function RoleSwitcher() {
  const queryClient = useQueryClient();
  const current = useSyncExternalStore(subscribeFixtureUser, getFixtureUser);

  return (
    <div className="row sm">
      <Select
        aria-label="Fixture user"
        value={current}
        options={fixtureUserKeys.map((key) => ({ value: key, label: key }))}
        onValueChange={(next) => {
          if (!isUserKey(next)) return;
          setFixtureUser(next);
          void queryClient.resetQueries();
        }}
      />
    </div>
  );
}
