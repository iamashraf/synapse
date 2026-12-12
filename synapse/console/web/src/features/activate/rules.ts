/** The server's closed reason codes for a refused new password (users.py password_reasons). */
export type Reason = 'length' | 'too_few_distinct' | 'contains_username';
export const reasons: readonly Reason[] = ['length', 'too_few_distinct', 'contains_username'];

/** Same rule as the server: 12 to 256 characters, at least 8 different, not containing the username. The server stays the judge. */
export function checkPassword(username: string, password: string): Readonly<Record<Reason, boolean>> {
  const name = username.trim().toLowerCase();
  const chars = Array.from(password); // code points, as the server counts them
  return {
    length: chars.length >= 12 && chars.length <= 256,
    too_few_distinct: new Set(chars).size >= 8,
    contains_username: password !== '' && !(name !== '' && password.toLowerCase().includes(name)),
  };
}

export const isReason = (value: unknown): value is Reason => reasons.some((reason) => reason === value);
