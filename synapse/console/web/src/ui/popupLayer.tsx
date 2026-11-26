import { CSPProvider } from '@base-ui/react/csp-provider';
import { createContext, useContext, type ReactNode, type RefObject } from 'react';

/** Base UI must never write a <style> element: the console CSP is style-src 'self' (ADR 0084). Sits once at the app root. */
export function PrimitivesProvider({ children }: { readonly children: ReactNode }) {
  return <CSPProvider disableStyleElements>{children}</CSPProvider>;
}

/** Under showModal() everything outside the dialog is inert, so a popup opened inside a Dialog portals into it, not into body. */
export const PopupContainer = createContext<RefObject<HTMLElement | null> | null>(null);

/** Where a wrapper's Portal mounts: the open Dialog around it, else body. */
export function usePopupContainer(): RefObject<HTMLElement | null> | undefined {
  return useContext(PopupContainer) ?? undefined;
}

/** Positioner props every wrapper shares. `fixed` escapes a dialog's overflow; the padding keeps lists off the viewport edge and docked panels. */
export const POSITIONER = { sideOffset: 4, collisionPadding: 8, positionMethod: 'fixed', className: 'pos' } as const;
