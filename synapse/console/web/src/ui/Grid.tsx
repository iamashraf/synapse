import './Grid.css';
import type { ReactNode } from 'react';

interface GridProps {
  /** Smallest column: sm 12rem, md 16rem, lg 22rem. Columns shrink to the container, never force overflow. */
  readonly min?: 'sm' | 'md' | 'lg';
  readonly children: ReactNode;
}

export function Grid({ min = 'md', children }: GridProps) {
  return <div className={`grid-auto ${min}`}>{children}</div>;
}
