import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './styles/tokens.css';
import '../fonts/plex.css';
import './styles/base.css';
import './styles/app.css';
import { addFixtureLayer } from './api';
import { App } from './app/App';

const container = document.getElementById('root');
if (!container) throw new Error('index.html has no #root element');

// Registered here, not by Workflows: the Specialist agents screen reads the same fixture studio.
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./features/workflows/fixtureApi')).workflowsLayer(r));

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
