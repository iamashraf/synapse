import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';

export type ThemeChoice = 'system' | 'light' | 'dark';
export type Density = 'comfortable' | 'compact';

const THEMES: readonly ThemeChoice[] = ['system', 'light', 'dark'];

/**
 * localStorage holds the theme and nothing else. The key is per user, so two people on
 * one machine keep their own choice. Storage can be missing or throw (private window), so every
 * access is guarded and the app works without it.
 */
export function themeStorageKey(userId: string): string {
  return `synapse.theme.${userId}`;
}

function readTheme(key: string): ThemeChoice {
  try {
    const stored = window.localStorage.getItem(key);
    return THEMES.find((theme) => theme === stored) ?? 'system';
  } catch {
    return 'system';
  }
}

function writeTheme(key: string, theme: ThemeChoice): void {
  try {
    window.localStorage.setItem(key, theme);
  } catch {
    // Not persisted. The choice still applies for this page.
  }
}

function systemPrefersDark(): boolean {
  return window.matchMedia('(prefers-color-scheme: dark)').matches;
}

interface ThemeApi {
  readonly theme: ThemeChoice;
  readonly resolved: 'light' | 'dark';
  readonly setTheme: (theme: ThemeChoice) => void;
  /** Density is kept for the session only, never stored in the browser. */
  readonly density: Density;
  readonly setDensity: (density: Density) => void;
}

const ThemeContext = createContext<ThemeApi | null>(null);

export function ThemeProvider({ userId, children }: { readonly userId: string; readonly children: ReactNode }) {
  const key = themeStorageKey(userId);
  const [theme, setThemeState] = useState<ThemeChoice>(() => readTheme(key));
  const [density, setDensity] = useState<Density>('comfortable');

  // "system" removes the attribute so tokens.css follows prefers-color-scheme.
  useEffect(() => {
    const root = document.documentElement;
    if (theme === 'system') root.removeAttribute('data-theme');
    else root.setAttribute('data-theme', theme);
    return () => { root.removeAttribute('data-theme'); };
  }, [theme]);

  const [prefersDark, setPrefersDark] = useState(systemPrefersDark);
  useEffect(() => {
    const query = window.matchMedia('(prefers-color-scheme: dark)');
    const sync = () => { setPrefersDark(query.matches); };
    query.addEventListener('change', sync);
    return () => { query.removeEventListener('change', sync); };
  }, []);

  useEffect(() => {
    const root = document.documentElement;
    if (density === 'comfortable') root.removeAttribute('data-density');
    else root.setAttribute('data-density', density);
  }, [density]);

  const api = useMemo<ThemeApi>(
    () => ({
      theme,
      resolved: theme === 'system' ? (prefersDark ? 'dark' : 'light') : theme,
      setTheme: (next) => {
        setThemeState(next);
        writeTheme(key, next);
      },
      density,
      setDensity,
    }),
    [theme, density, key, prefersDark],
  );

  return <ThemeContext value={api}>{children}</ThemeContext>;
}

export function useTheme(): ThemeApi {
  const api = useContext(ThemeContext);
  if (!api) throw new Error('useTheme needs a ThemeProvider');
  return api;
}
