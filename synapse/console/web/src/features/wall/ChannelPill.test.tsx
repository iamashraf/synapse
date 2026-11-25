import { render } from '@testing-library/react';
import { expect, it } from 'vitest';
import { ChannelPill } from './ChannelPill';

it.each(['voice', 'chat', 'fax'])('the %s channel pill is neutral: --human means a person holds the call', (channel) => {
  const { container } = render(<ChannelPill channel={channel} />);
  expect(container.querySelector('.pill')?.classList.contains('tone-unverified')).toBe(true);
});
