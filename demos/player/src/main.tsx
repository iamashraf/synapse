import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import '../../../synapse/console/web/src/styles/tokens.css';
import './player.css';
import { App } from './App.tsx';
import { Review } from './Review.tsx';

const root = document.getElementById('root');
if (root) createRoot(root).render(<StrictMode>{window.DEMO_REVIEW ? <Review manifest={window.DEMO_MANIFEST} /> : <App manifest={window.DEMO_MANIFEST} />}</StrictMode>);
