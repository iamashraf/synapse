import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { Offer } from '@/api';
import { OfferCard } from './OfferCard';

const offer: Offer = { eid: 'a1b2c3d4e5f6', callId: 'c-1', priority: 'high', trigger: 'policy', reason: '<b>fraud</b>', offerExpires: 1000, summary: 'Lost <img onerror=x> card', kind: 'chat' };

describe('OfferCard', () => {
  it('shows the countdown, priority and untrusted text as characters', () => {
    render(<OfferCard offer={offer} now={940_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.getByText('Offer ends in 01:00')).toBeTruthy();
    expect(screen.getByText('High priority')).toBeTruthy();
    expect(screen.getByText('<b>fraud</b>')).toBeTruthy();
    expect(document.querySelector('img')).toBeNull();
  });
  it('names the channel: Chat for a chat offer, Voice call for a voice one', () => {
    const { rerender } = render(<OfferCard offer={offer} now={940_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.getByText('Chat')).toBeTruthy();
    expect(screen.queryByText('Voice call')).toBeNull();
    rerender(<OfferCard offer={{ ...offer, kind: 'voice' }} now={940_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.getByText('Voice call')).toBeTruthy();
  });
  it('shows the caller tier as a badge, verified or not', () => {
    const { rerender } = render(<OfferCard offer={{ ...offer, verification: 'not verified' }} now={940_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.getByText('not verified')).toBeTruthy();
    rerender(<OfferCard offer={{ ...offer, verification: 'verified: keypad' }} now={940_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.getByText('verified: keypad')).toBeTruthy();
    rerender(<OfferCard offer={{ ...offer, verification: 'Keypad misses: account locked' }} now={940_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.getByText('Keypad misses: account locked')).toBeTruthy();
  });
  it('calls accept and decline with the offer', async () => {
    const onAccept = vi.fn();
    const onDecline = vi.fn();
    render(<OfferCard offer={offer} now={940_000} busy={false} onAccept={onAccept} onDecline={onDecline} />);
    await userEvent.click(screen.getByRole('button', { name: 'Accept' }));
    await userEvent.click(screen.getByRole('button', { name: 'Decline' }));
    expect(onAccept).toHaveBeenCalledWith(offer);
    expect(onDecline).toHaveBeenCalledWith(offer);
  });
  it('blocks accept once the offer has ended and says why', async () => {
    const onAccept = vi.fn();
    render(<OfferCard offer={offer} now={1_000_000} busy={false} onAccept={onAccept} onDecline={() => undefined} />);
    expect(screen.getByText('This offer has ended')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: /Accept/ }));
    expect(onAccept).not.toHaveBeenCalled();
  });
  it('shows busy on accept', () => {
    render(<OfferCard offer={offer} now={940_000} busy onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.getByRole('button', { name: 'Accept' }).getAttribute('aria-busy')).toBe('true');
  });
  it('says who transferred the call, and shows nothing extra without it', () => {
    const { rerender } = render(<OfferCard offer={{ ...offer, trigger: 'transfer', transferredFrom: 'General' }} now={940_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.getByText('Transferred from General')).toBeTruthy();
    rerender(<OfferCard offer={offer} now={940_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.queryByText(/Transferred from/)).toBeNull();
  });
  it('writes the transfer trigger in words, with the raw key beside it', () => {
    render(<OfferCard offer={{ ...offer, trigger: 'transfer', transferredFrom: 'General' }} now={940_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} />);
    expect(screen.getByText('Transferred', { selector: 'dd *, dd' }).getAttribute('title')).toBe('transfer');
    expect(screen.queryByText('transfer')).toBeNull();
  });
});
