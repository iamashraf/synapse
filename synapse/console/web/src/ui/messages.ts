/** Strings that belong to ui/ itself. */
const capital = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);

export const messages = {
  /** "{What} needs {needed}. You are signed in as {yours}. Ask an administrator if you need access." */
  forbidden: (what: string, needed: string, yours: string) =>
    `${capital(what)} needs ${needed}. You are signed in as ${yours}. Ask an administrator if you need access.`,
};
