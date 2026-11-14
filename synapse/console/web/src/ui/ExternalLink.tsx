import type { ComponentProps } from 'react';

/** The only way to link off the console. It always sets rel="noopener noreferrer". */
export function ExternalLink(props: Omit<ComponentProps<'a'>, 'target' | 'rel'>) {
  return <a {...props} target="_blank" rel="noopener noreferrer" />;
}
