import { cleanup } from '@testing-library/react';
import './matchers';
import { afterEach } from 'vitest';

Element.prototype.scrollTo = function scrollTo() {
  /* inert */
};

afterEach(() => {
  cleanup();
});
