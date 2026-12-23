import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './styles/tokens.css';
import '../fonts/plex.css';
import './styles/base.css';
import './styles/app.css';
import './ui/motion.css';
import { addFixtureLayer } from './api';
import { App } from './app/App';

const container = document.getElementById('root');
if (!container) throw new Error('index.html has no #root element');

// New agent runs before the Workflows chunk registers its fixture studio. Only agent paths: the shared fixtures own the rest.
if (import.meta.env.VITE_FIXTURES === '1') {
  addFixtureLayer(async (r) => (r.url.startsWith('/api/studio/blocks/agent/') ? (await import('./features/workflows/fixtureApi')).workflowsLayer(r) : undefined));
}

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
