/** Groups what the person types or pastes as XXXX-XXXX-XXXX-XXXX: letters and numbers only, upper case, 16 at most. */
export function formatInviteCode(raw: string): string {
  const clean = raw.replace(/[^a-z0-9]/gi, '').toUpperCase().slice(0, 16);
  return (clean.match(/.{1,4}/g) ?? []).join('-');
}
