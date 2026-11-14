import { lazy } from 'react';
import type { RouteDef } from './routes';


/** Caller lane (U3). */
export const callerRoutes = [
  { path: '/simulator', title: 'Caller simulator', permission: 'lines.read', component: lazy(() => import('@/features/simulator/SimulatorScreen')) },
] as const satisfies readonly RouteDef[];
