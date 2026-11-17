import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import NotBuilt from './screens/NotBuilt';

describe('NotBuilt', () => {
  it('says the page is planned, in plain words', () => {
    render(<NotBuilt />);
    expect(screen.getByText('This page is not built yet')).toBeTruthy();
    expect(screen.getByText(/It is planned/)).toBeTruthy();
  });
});
