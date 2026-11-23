// Reads one persona's keypad values from the seeded callers file (rows are `key<TAB>name<TAB>value`). The values are never printed.
// The first card-last4 row of a persona is its debit card (demo_seed.py lists it first).
export function keypadPersona(text, name) {
  const v = {};
  for (const line of text.split('\n')) {
    const [key, who, value] = line.split('\t');
    if (who === name && value) v[key] ??= value.trim();
  }
  if (!v['customer-id'] || !v.pin || !v['card-last4']) throw new Error(`persona "${name}" has no customer-id, pin and card-last4 in the callers file`);
  return { id: v['customer-id'], pin: v.pin, last4: v['card-last4'] };
}
