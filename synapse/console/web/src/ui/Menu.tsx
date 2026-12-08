import { Menu as Base } from '@base-ui/react/menu';
import { Fragment, useId } from 'react';
import { cx } from './cx';
import { Icon } from './Icon';
import type { IconName } from './icons';
import { POSITIONER, usePopupContainer } from './popupLayer';
import { Tooltip } from './Tooltip';
import './Button.css';
import './Popup.css';

export interface MenuItem {
  readonly label: string;
  readonly onSelect: () => void;
  /** The action is allowed for the role but not now: the item stays focusable, does nothing and shows this reason. */
  readonly blocked?: string | undefined;
  readonly danger?: boolean;
}

interface MenuProps {
  /** The trigger's accessible name, its tooltip and the menu's name. */
  readonly label: string;
  readonly icon?: IconName;
  /** A visible label ("More"): the trigger becomes a labelled button with the icon after the text. */
  readonly text?: string;
  /** The labelled trigger is the page's main action ("New"). */
  readonly primary?: boolean;
  readonly items: readonly MenuItem[];
}

/** An icon button that opens a menu of actions (arrows, Home, End, typeahead, Escape returns focus). Portaled, so it never clips inside a panel or the canvas. */
export function Menu({ label, icon = 'chevron-down', text, primary = false, items }: MenuProps) {
  const container = usePopupContainer();
  const id = useId();
  // Destructive items go last, below a divider, so the first item (which takes focus) is never one of them.
  const ordered = [...items.filter((item) => item.danger !== true), ...items.filter((item) => item.danger === true)];
  const firstDanger = ordered.findIndex((item) => item.danger === true);
  const trigger = text === undefined
    ? <Base.Trigger className="btn icon quiet" aria-label={label}><Icon name={icon} /></Base.Trigger>
    : <Base.Trigger className={cx('btn', primary && 'primary')} aria-label={label}>{text}<Icon name={icon} /></Base.Trigger>;
  return (
    <Base.Root>
      {text === undefined ? <Tooltip text={label}>{trigger}</Tooltip> : trigger}
      <Base.Portal {...(container ? { container } : {})}>
        <Base.Positioner {...POSITIONER} align="end">
          <Base.Popup className="pop pop-menu" aria-label={label}>
            {ordered.map((item, i) => (
              <Fragment key={item.label}>
                {i === firstDanger && i > 0 && <div role="separator" className="pop-sep" />}
                <Base.Item
                  className={cx('item', item.danger === true && 'danger')}
                  disabled={item.blocked !== undefined}
                  aria-describedby={item.blocked === undefined ? undefined : `${id}-${i}`}
                  onClick={item.onSelect}
                >
                  {item.label}
                </Base.Item>
                {item.blocked !== undefined && (
                  <span id={`${id}-${i}`} className="item-reason">
                    <Icon name="lock" size="sm" /> {item.blocked}
                  </span>
                )}
              </Fragment>
            ))}
          </Base.Popup>
        </Base.Positioner>
      </Base.Portal>
    </Base.Root>
  );
}
