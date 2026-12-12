import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useEffect } from 'react';
import { describe, expect, it } from 'vitest';
import { ApiError, setTransport } from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { StepUpProvider, useGuard } from './StepUp';

const need = (challenge: string) => new ApiError('http', 'step up', 403, 'step_up_required', undefined, { challenge });

function Two({ done }: { readonly done: (what: string) => void }) {
  const guard = useGuard();
  useEffect(() => {
    for (const what of ['first', 'second']) {
      let tries = 0;
      void guard(() => (tries++ === 0 ? Promise.reject(need(what)) : Promise.resolve(what)), what).then(done);
    }
  }, [guard, done]);
  return null;
}

describe('step-up guard', () => {
  it('asks for each of two guarded actions in turn and finishes both', async () => {
    setTransport((req) => Promise.resolve(new Response(JSON.stringify({ expires_in_seconds: 60 }), { status: req.url === '/api/studio/stepup' ? 200 : 404 })));
    const finished: string[] = [];
    renderWithProviders(<StepUpProvider><Two done={(w) => { finished.push(w); }} /></StepUpProvider>);
    for (const what of ['first', 'second']) {
      await screen.findByRole('dialog', { name: `Confirm it is you to ${what}` });
      await userEvent.type(screen.getByLabelText('Password'), 'pw');
      fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
      await waitFor(() => { expect(finished).toContain(what); });
    }
    expect(finished.sort()).toEqual(['first', 'second']);
  });
});
