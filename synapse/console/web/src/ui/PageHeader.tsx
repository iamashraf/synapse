import type { ReactNode, Ref } from 'react';
import './PageHeader.css';

interface PageHeaderProps {
  /** The page's one h1: text, or an id in mono / untrusted text. */
  readonly title: ReactNode;
  /** One sentence under the title. */
  readonly children?: ReactNode;
  /** Right side: page-level buttons. */
  readonly actions?: ReactNode;
  /** Above the title: the link back to the list. */
  readonly back?: ReactNode;
  /** Next to the title: status pills and short meta (state, audience, time). */
  readonly status?: ReactNode;
  /** Makes the h1 a focus target (tabIndex -1) for screens that move focus to the title. */
  readonly headingRef?: Ref<HTMLHeadingElement>;
}

/** Every page's header: the one place the title, back link, status and actions sit, so the 24 px gap under it holds by construction. */
export function PageHeader({ title, children, actions, back, status, headingRef }: PageHeaderProps) {
  return (
    <div className="page-h">
      <div className="grow">
        {back !== undefined && <div className="page-h-back sm">{back}</div>}
        <div className="page-h-title">
          <h1 {...(headingRef === undefined ? {} : { ref: headingRef, tabIndex: -1 })}>{title}</h1>
          {status !== undefined && <div className="page-h-status">{status}</div>}
        </div>
        {children !== undefined && <p className="sm muted">{children}</p>}
      </div>
      {actions !== undefined && <div className="row">{actions}</div>}
    </div>
  );
}
