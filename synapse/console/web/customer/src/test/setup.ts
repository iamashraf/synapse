import { cleanup } from '@testing-library/react';
import './matchers';
import { afterEach } from 'vitest';

// jsdom has no layout: scrolling a log is a no-op there.
Element.prototype.scrollTo = function scrollTo() {
  /* inert */
};

afterEach(() => {
  cleanup();
});
