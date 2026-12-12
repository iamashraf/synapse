/**
 * The small router runtime: History API, typed params, no library.
 * The route TABLE, guards and lazy chunks live in app/routes.ts and app/RouteOutlet.tsx.
 * The runtime lives here so features can link and read params without importing app/.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ComponentProps,
  type MouseEvent,
  type ReactNode,
} from 'react';

type ParamNames<P extends string> = P extends `${string}:${infer Name}/${infer Rest}`
  ? Name | ParamNames<`/${Rest}`>
  : P extends `${string}:${infer Name}`
    ? Name
    : never;

/** `RouteParams<'/desk/call/:cid'>` is `{ cid: string }`. */
export type RouteParams<P extends string> = Readonly<Record<ParamNames<P>, string>>;

/** Matches `/desk/call/:cid` against `/desk/call/3f9a`. Returns the params or null. */
export function matchPath(pattern: string, path: string): Record<string, string> | null {
  const want = pattern.split('/').filter(Boolean);
  const have = path.split('/').filter(Boolean);
  if (want.length !== have.length) return null;
  const params: Record<string, string> = {};
  for (const [index, part] of want.entries()) {
    const actual = have[index];
    if (actual === undefined) return null;
    if (part.startsWith(':')) {
      try { params[part.slice(1)] = decodeURIComponent(actual); } catch { return null; } // a truncated %-escape in the URL is no route, not a crash
    }
    else if (part !== actual) return null;
  }
  return params;
}

/** Builds a URL from a pattern and its params. Params are encoded. */
export function href<P extends string>(pattern: P, params: RouteParams<P>): string {
  const values: Record<string, string> = params;
  return pattern.replace(/:(\w+)/g, (_, name: string) => encodeURIComponent(values[name] ?? ''));
}

interface RouterApi {
  readonly path: string;
  readonly navigate: (to: string, options?: { readonly replace?: boolean }) => void;
}

const RouterContext = createContext<RouterApi | null>(null);
const ParamsContext = createContext<{ readonly pattern: string; readonly params: Record<string, string> } | null>(null);

// shortcut: one warning at a time, make it a set if two forms can be open on one page
let leaveWarning: string | null = null;
const mayLeave = (from: string, to: string) => from === to || leaveWarning === null || window.confirm(leaveWarning);

/** While `message` is set, leaving the page (link, back button, reload, close) asks first. */
export function useLeaveWarning(message: string | null) {
  useEffect(() => {
    if (message === null) return;
    leaveWarning = message;
    const onUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener('beforeunload', onUnload);
    return () => {
      leaveWarning = null;
      window.removeEventListener('beforeunload', onUnload);
    };
  }, [message]);
}

export function RouterProvider({ children }: { readonly children: ReactNode }) {
  const [path, setPath] = useState(() => window.location.pathname);

  const shown = useRef(path);
  useEffect(() => {
    shown.current = path;
  }, [path]);

  useEffect(() => {
    const onPop = () => {
      // the URL has already moved, so staying means putting it back
      if (!mayLeave(shown.current, window.location.pathname)) window.history.pushState(null, '', shown.current);
      setPath(window.location.pathname);
    };
    window.addEventListener('popstate', onPop);
    return () => {
      window.removeEventListener('popstate', onPop);
    };
  }, []);

  const navigate = useCallback((to: string, options?: { readonly replace?: boolean }) => {
    if (!mayLeave(window.location.pathname, new URL(to, window.location.href).pathname)) return;
    if (options?.replace) window.history.replaceState(null, '', to);
    else window.history.pushState(null, '', to);
    setPath(window.location.pathname);
  }, []);

  const api = useMemo(() => ({ path, navigate }), [path, navigate]);
  return <RouterContext value={api}>{children}</RouterContext>;
}

export function useRouter(): RouterApi {
  const api = useContext(RouterContext);
  if (!api) throw new Error('useRouter needs a RouterProvider');
  return api;
}

/** Wraps a routed screen so it can read its params. Used by app/RouteOutlet. */
export function ParamsProvider({
  pattern,
  params,
  children,
}: {
  readonly pattern: string;
  readonly params: Record<string, string>;
  readonly children: ReactNode;
}) {
  const value = useMemo(() => ({ pattern, params }), [pattern, params]);
  return <ParamsContext value={value}>{children}</ParamsContext>;
}

/**
 * Params of the current route. Pass the pattern the screen was registered under; a mismatch throws,
 * so a screen cannot read params it was not given.
 */
export function useParams<P extends string>(pattern: P): RouteParams<P> {
  const scope = useContext(ParamsContext);
  if (scope?.pattern !== pattern) throw new Error(`useParams('${pattern}') used outside that route`);
  // The shape is guaranteed by matchPath for this pattern.
  return scope.params as RouteParams<P>;
}

type LinkProps = Omit<ComponentProps<'a'>, 'href'> & { readonly to: string; readonly current?: boolean };

/** In-app link. Marks itself `aria-current="page"` on its own page and on pages below it, unless `current` decides. */
export function Link({ to, onClick, current, ...rest }: LinkProps) {
  const { path, navigate } = useRouter();
  const active = current ?? (path === to || path.startsWith(`${to}/`));
  const handle = (event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event);
    const plain = event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
    if (event.defaultPrevented || !plain) return;
    event.preventDefault();
    navigate(to);
  };
  return <a {...rest} href={to} aria-current={active ? 'page' : undefined} onClick={handle} />;
}
