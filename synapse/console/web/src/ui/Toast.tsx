import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Icon } from './Icon';
import { IconButton } from './IconButton';
import type { IconName } from './icons';
import './Toast.css';

export type ToastTone = 'success' | 'info' | 'warning' | 'danger';

const toastIcon: Readonly<Record<ToastTone, IconName>> = {
  success: 'check',
  info: 'info',
  warning: 'alert',
  danger: 'x',
};

export interface ToastInput {
  readonly tone: ToastTone;
  /** Bold lead: "Published." */
  readonly title: string;
  readonly body?: string;
}

interface ToastItem extends ToastInput {
  readonly id: number;
}

const AUTO_DISMISS_MS = 6000;

/** One toast. Errors are an alert and stay until dismissed; the rest are a polite status. Dismiss closes it by pointer; Escape by keyboard. */
export function Toast({ tone, title, body, onDismiss }: ToastInput & { readonly onDismiss?: () => void }) {
  return (
    <div className="toast" role={tone === 'danger' ? 'alert' : 'status'}>
      <Icon name={toastIcon[tone]} />
      <span className="grow">
        <b>{title}</b> {body}
      </span>
      {onDismiss && <IconButton icon="x" label="Dismiss" onClick={onDismiss} />}
    </div>
  );
}

interface ToastApi {
  /** Never put the only copy of a result in a toast. */
  readonly push: (toast: ToastInput) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

export function useToast(): ToastApi {
  const api = useContext(ToastContext);
  if (!api) throw new Error('useToast needs a ToastProvider');
  return api;
}

export function ToastProvider({ children }: { readonly children: ReactNode }) {
  const [items, setItems] = useState<readonly ToastItem[]>([]);
  const nextId = useRef(0);

  const dismiss = useCallback((id: number) => {
    setItems((current) => current.filter((item) => item.id !== id));
  }, []);

  const push = useCallback(
    (toast: ToastInput) => {
      const id = nextId.current++;
      // The newest replaces the last, so a run of steps never stacks over the page. A danger toast stays until dismissed: a quieter one waits under it.
      setItems((current) => [...(toast.tone === 'danger' ? [] : current.filter((item) => item.tone === 'danger')), { ...toast, id }]);
      if (toast.tone !== 'danger') setTimeout(() => { dismiss(id); }, AUTO_DISMISS_MS);
    },
    [dismiss],
  );

  // A modal dialog makes the rest of the page inert, top layer included: toasts move into the open dialog.
  const [host, setHost] = useState<Element | null>(null);
  useEffect(() => {
    // Escape dismisses the toast. A dialog that handled Escape has prevented it: do not also clear a toast.
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape' && !event.defaultPrevented) setItems([]); };
    const pick = () => { setHost(document.querySelector('dialog[open]')); };
    const watch = new MutationObserver(pick);
    // childList too: a dialog that unmounts while open must hand its toasts back to the page.
    watch.observe(document.body, { subtree: true, childList: true, attributeFilter: ['open'] });
    pick();
    document.addEventListener('keydown', onKey);
    return () => { watch.disconnect(); document.removeEventListener('keydown', onKey); };
  }, []);

  const api = useMemo(() => ({ push }), [push]);
  const region = (
    <div className="toasts" role="region" aria-label="Notifications">
      {items.map(({ id, ...toast }) => (
        <Toast key={id} {...toast} onDismiss={() => { dismiss(id); }} />
      ))}
    </div>
  );

  return (
    <ToastContext value={api}>
      {children}
      {host ? createPortal(region, host) : region}
    </ToastContext>
  );
}
