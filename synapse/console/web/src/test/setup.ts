import { cleanup, configure } from '@testing-library/react';
import { afterEach, beforeEach } from 'vitest';
import { setFixtureLatency, setFixtureUser } from '@/api/fixtures/control';
import { resetFixtureDrafts } from '@/api/fixtures/data';
import { setCsrfToken, setTransport } from '@/api';

// The lazy canvas chunk is slow to mount on a loaded machine; the 1 s default made findBy* flaky.
configure({ asyncUtilTimeout: 5000 });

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

/**
 * @xyflow/react (the flow canvas) needs ResizeObserver and DOMMatrixReadOnly, which jsdom lacks.
 * Both are inert: jsdom has no layout, so the canvas gets its sizes from the nodes' own width and
 * height and from the container size stubbed below.
 */
if (typeof globalThis.ResizeObserver !== 'function') {
  globalThis.ResizeObserver = class {
    observe = (): undefined => undefined;
    unobserve = (): undefined => undefined;
    disconnect = (): undefined => undefined;
  };
}
if (typeof globalThis.DOMMatrixReadOnly !== 'function') {
  globalThis.DOMMatrixReadOnly = class {
    m22 = 1;
    constructor(transform?: string) {
      const scale = /scale\(([\d.]+)\)/.exec(transform ?? '');
      this.m22 = scale?.[1] ? Number(scale[1]) : 1;
    }
  } as unknown as typeof DOMMatrixReadOnly;
}
Object.defineProperties(HTMLElement.prototype, {
  offsetWidth: { configurable: true, get: () => 800 },
  offsetHeight: { configurable: true, get: () => 600 },
});

beforeEach(() => {
  resetFixtureDrafts();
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
