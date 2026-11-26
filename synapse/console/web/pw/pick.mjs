// Picks an option in a ui/ Select (Base UI): open the trigger, click the option whose data-value matches, wait for the list to close.
// The list is portaled, so the option is looked up on the page. A closed Select keeps its list mounted and hidden, so only the visible list counts.
export async function pickOption(page, trigger, value) {
  await trigger.click();
  const option = page.locator(`[role="listbox"]:visible [role="option"][data-value="${value}"]`);
  await option.click();
  await option.waitFor({ state: 'hidden' });
}

/** The fixture user lives in memory: switch it in the top bar, then navigate client-side. */
export const pickFixtureUser = (page, role) => pickOption(page, page.getByRole('combobox', { name: 'Fixture user' }), role);
