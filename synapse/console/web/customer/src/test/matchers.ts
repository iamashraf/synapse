/** The few DOM matchers the tests use (jest-dom is not a dependency here). */
import { expect } from 'vitest';

const norm = (s: string | null) => (s ?? '').replace(/\s+/g, ' ').trim();
const fail = (message: string) => ({ pass: false, message: () => message });

expect.extend({
  toBeInTheDocument(received: unknown) {
    const pass = received instanceof Node && document.contains(received);
    return { pass, message: () => (pass ? 'expected the element not to be in the document' : 'expected the element to be in the document') };
  },
  toHaveTextContent(received: unknown, expected: string | RegExp) {
    if (!(received instanceof Element)) return fail('expected an element');
    const text = norm(received.textContent);
    const pass = typeof expected === 'string' ? text.includes(expected) : expected.test(text);
    return { pass, message: () => `expected text "${text}" ${pass ? 'not ' : ''}to match ${String(expected)}` };
  },
  toHaveAttribute(received: unknown, name: string, value?: string) {
    if (!(received instanceof Element)) return fail('expected an element');
    const got = received.getAttribute(name);
    const pass = value === undefined ? got !== null : got === value;
    return { pass, message: () => `expected attribute ${name}=${String(got)} ${pass ? 'not ' : ''}to match ${String(value)}` };
  },
  toHaveFocus(received: unknown) {
    const pass = received === document.activeElement;
    return { pass, message: () => `expected focus ${pass ? 'not ' : ''}on the element` };
  },
  toHaveValue(received: unknown, expected: string) {
    const value = (received as HTMLInputElement).value;
    return { pass: value === expected, message: () => `expected value "${value}" to be "${expected}"` };
  },
});

declare module 'vitest' {
  interface Assertion {
    toBeInTheDocument: () => void;
    toHaveTextContent: (expected: string | RegExp) => void;
    toHaveAttribute: (name: string, value?: string) => void;
    toHaveFocus: () => void;
    toHaveValue: (expected: string) => void;
  }
}
