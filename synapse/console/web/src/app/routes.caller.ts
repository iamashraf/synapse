import { lazy } from 'react';
import type { RouteDef } from './routes';


export const callerRoutes = [
  { path: '/simulator', title: 'Caller simulator', permission: 'sim.run', component: lazy(() => import('@/features/simulator/SimulatorScreen')) },
] as const satisfies readonly RouteDef[];
