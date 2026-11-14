import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { createTransport, loadDemoPhone } from './transport';
import { ErrorBoundary } from './ui/ErrorBoundary';

async function boot() {
  const root = document.getElementById('root');
  if (!root) return;
  const [transport, demoPhone] = await Promise.all([createTransport(), loadDemoPhone()]);
  createRoot(root).render(
    <StrictMode>
      <ErrorBoundary>
        <App transport={transport} demoPhone={demoPhone} />
      </ErrorBoundary>
    </StrictMode>,
  );
}

void boot();
