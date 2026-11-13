import { cleanup } from '@testing-library/react';
import { afterEach, beforeEach } from 'vitest';
import { setFixtureLatency, setFixtureUser } from '@/api/fixtures/control';
import { setCsrfToken, setTransport } from '@/api';

/**
 * jsdom has no modal <dialog> behaviour. This stand-in sets and clears `open`, which is all the
 * components rely on. Real focus trapping and Escape are the browser's job, checked in the
 * Playwright pass (spec 6.7).
 */
function polyfillDialog(): void {
  const proto = HTMLDialogElement.prototype;
  proto.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '');
  };
  proto.close = function close(this: HTMLDialogElement) {
    this.removeAttribute('open');
    this.dispatchEvent(new Event('close'));
  };
}
polyfillDialog();

if (typeof window.matchMedia !== 'function') {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }),
  });
}

beforeEach(() => {
  setFixtureLatency(0);
  setFixtureUser('agent');
  window.history.replaceState(null, '', '/');
  window.localStorage.clear();
  document.documentElement.removeAttribute('data-theme');
  document.documentElement.removeAttribute('data-density');
});

afterEach(() => {
  cleanup();
  setTransport(undefined);
  setCsrfToken(undefined);
});
