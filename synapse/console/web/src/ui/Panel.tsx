import { useId, type ReactNode } from 'react';
import { cx } from './cx';
import './Panel.css';

interface PanelProps {
  readonly title: ReactNode;
  /** Heading level inside the page. The page title is h1, so panels default to h3 under an h2. */
  readonly headingLevel?: 2 | 3 | 4;
  /** Right side of the header: a status pill, a button or a count. */
  readonly actions?: ReactNode;
  readonly footer?: ReactNode;
  /** `flat` removes body padding so a table can sit edge to edge. */
  readonly body?: 'padded' | 'flat';
  /**
   * The body takes the remaining height and scrolls inside (keyboard-focusable, named by the title).
   * The parent must be a flex or grid item with `min-height: 0` and supply the height.
   */
  readonly fill?: boolean;
  readonly children: ReactNode;
}

/** The one container. Panels never nest inside panels. */
export function Panel({ title, headingLevel = 3, actions, footer, body = 'padded', fill = false, children }: PanelProps) {
  const titleId = useId();
  const Heading = `h${headingLevel}` as const;
  return (
    <section className={cx('panel', fill && 'fill')} aria-labelledby={titleId}>
      <header>
        <Heading id={titleId}>{title}</Heading>
        {actions !== undefined && <div className="right row">{actions}</div>}
      </header>
      <div
        className={cx('body', body === 'flat' && 'flat')}
        {...(fill ? { tabIndex: 0, role: 'group', 'aria-labelledby': titleId } : {})}
      >
        {children}
      </div>
      {footer !== undefined && <footer>{footer}</footer>}
    </section>
  );
}
