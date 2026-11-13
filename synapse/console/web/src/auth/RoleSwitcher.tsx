import { useQueryClient } from '@tanstack/react-query';
import { useSyncExternalStore } from 'react';
import { fixtureMode } from '@/api';
import {
  fixtureUserKeys,
  getFixtureUser,
  setFixtureUser,
  subscribeFixtureUser,
  type FixtureUserKey,
} from '@/api/fixtures/control';
import { Select } from '@/ui';

function isUserKey(value: string): value is FixtureUserKey {
  return fixtureUserKeys.some((key) => key === value);
}

/**
 * Switches the fake signed-in user. It exists ONLY in fixture mode: outside it, it renders nothing,
 * and the shell does not even load it in a normal build.
 */
export function RoleSwitcher() {
  const queryClient = useQueryClient();
  const current = useSyncExternalStore(subscribeFixtureUser, getFixtureUser);
  if (!fixtureMode) return null;

  return (
    <label className="row sm">
      <span>Fixture user</span>
      <Select
        value={current}
        onChange={(event) => {
          const next = event.target.value;
          if (!isUserKey(next)) return;
          setFixtureUser(next);
          // A different user means different permissions and data: drop everything cached.
          void queryClient.resetQueries();
        }}
      >
        {fixtureUserKeys.map((key) => (
          <option key={key} value={key}>
            {key}
          </option>
        ))}
      </Select>
    </label>
  );
}
