import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import '../../../synapse/console/web/src/styles/tokens.css';
import './player.css';
import { App } from './App.tsx';

const root = document.getElementById('root');
if (root) createRoot(root).render(<StrictMode><App manifest={window.DEMO_MANIFEST} /></StrictMode>);
