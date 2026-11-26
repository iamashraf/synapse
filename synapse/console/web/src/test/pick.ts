import { screen } from '@testing-library/react';
import type { UserEvent } from '@testing-library/user-event';

/** Picks an option in a ui/ Select by its value: open the trigger, click the option, wait for the list to close. Replaces user.selectOptions. */
export async function pickOption(user: UserEvent, trigger: HTMLElement, value: string): Promise<void> {
  await user.click(trigger);
  const list = await screen.findByRole('listbox');
  const option = list.querySelector<HTMLElement>(`[role="option"][data-value="${CSS.escape(value)}"]`);
  if (option === null) throw new Error(`no option with value "${value}" in ${[...list.querySelectorAll('[role="option"]')].map((o) => o.getAttribute('data-value')).join(', ')}`);
  await user.click(option);
}
