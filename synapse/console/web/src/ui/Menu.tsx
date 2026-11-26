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
  readonly items: readonly MenuItem[];
}

/** An icon button that opens a menu of actions (arrows, Home, End, typeahead, Escape returns focus). Portaled, so it never clips inside a panel or the canvas. */
export function Menu({ label, icon = 'chevron-down', items }: MenuProps) {
  const container = usePopupContainer();
  const id = useId();
  return (
    <Base.Root>
      <Tooltip text={label}>
        <Base.Trigger className="btn icon quiet" aria-label={label}>
          <Icon name={icon} />
        </Base.Trigger>
      </Tooltip>
      <Base.Portal {...(container ? { container } : {})}>
        <Base.Positioner {...POSITIONER} align="end">
          <Base.Popup className="pop pop-menu" aria-label={label}>
            {items.map((item, i) => (
              <Fragment key={item.label}>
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
