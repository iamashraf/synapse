import type { ReactNode } from 'react';
import type { Permission } from '@/api';
import { useCan } from './AuthProvider';
import type { Resource } from './permissions';

interface CanProps {
  readonly action: Permission;
  readonly resource?: Resource;
  /** What to show instead. Leave it out to hide the control completely (the role never allows it). */
  readonly fallback?: ReactNode;
  readonly children: ReactNode;
}

/**
 * Renders its children only if `can(action, resource)`. A hidden control is absent from the DOM.
 * For "the role allows it but the state does not", render the control disabled with a reason instead.
 */
export function Can({ action, resource, fallback = null, children }: CanProps) {
  const can = useCan();
  return <>{can(action, resource) ? children : fallback}</>;
}
