import type { ReactNode } from 'react';
import './PageHeader.css';

interface PageHeaderProps {
  /** The page's one h1. */
  readonly title: string;
  /** One sentence under the title. */
  readonly children?: ReactNode;
  /** Right side: page-level buttons. */
  readonly actions?: ReactNode;
}

export function PageHeader({ title, children, actions }: PageHeaderProps) {
  return (
    <div className="page-h">
      <div className="grow">
        <h1>{title}</h1>
        {children !== undefined && <p className="sm muted">{children}</p>}
      </div>
      {actions !== undefined && <div className="row">{actions}</div>}
    </div>
  );
}
