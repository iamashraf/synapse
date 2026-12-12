import { useEffect } from 'react';
import { useMe } from '@/auth';
import { useRouter } from '@/ui';

/** Alt+1 to Alt+9 go to the navigation entries in order. Not inside a text field, so typing never fires one. */
export function useNavShortcuts(): void {
  const me = useMe();
  const { navigate } = useRouter();
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!event.altKey || event.ctrlKey || event.metaKey) return;
      // On macOS Option+digit types a symbol (£, ™, •): inside a field the key is typing, not navigation.
      if (event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) return;
      // event.code, not key: on macOS Alt+1 types a symbol.
      const digit = /^Digit([1-9])$/.exec(event.code)?.[1];
      const entry = digit === undefined ? undefined : me.nav[Number(digit) - 1];
      if (entry) {
        event.preventDefault();
        navigate(entry.path);
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
    };
  }, [me.nav, navigate]);
}
