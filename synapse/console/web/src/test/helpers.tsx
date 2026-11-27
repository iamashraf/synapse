import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render } from '@testing-library/react';
import type { ReactElement } from 'react';
import { App } from '@/app/App';
import type { SourceFactory } from '@/live';
import { PrimitivesProvider, RouterProvider, ToastProvider } from '@/ui';

/** A query client for tests: no retries, no cache between tests. */
export function testQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } });
}

/** Renders the whole app on a path, served by the fixture API. */
export function renderApp(path: string, options: { readonly createSource?: SourceFactory; readonly queryClient?: QueryClient } = {}) {
  window.history.replaceState(null, '', path);
  return render(<App queryClient={options.queryClient ?? testQueryClient()} createSource={options.createSource ?? (() => idleSource)} />);
}

/** A stream that never connects or speaks. Tests that care about live events pass their own. */
export const idleSource = { addEventListener: () => undefined, close: () => undefined };

/** For component tests that need a router, toasts and a query client but not the session. */
export function renderWithProviders(ui: ReactElement) {
  return render(
    <PrimitivesProvider>
      <QueryClientProvider client={testQueryClient()}>
        <RouterProvider>
          <ToastProvider>{ui}</ToastProvider>
        </RouterProvider>
      </QueryClientProvider>
    </PrimitivesProvider>,
  );
}
