import { Autocomplete as Base } from '@base-ui/react/autocomplete';
import type { ComponentProps, ReactNode, Ref } from 'react';
import { Icon } from './Icon';
import type { IconName } from './icons';
import { POSITIONER, usePopupContainer } from './popupLayer';
import './Field.css';
import './Popup.css';

export interface AutocompleteItem {
  readonly id: string;
  /** The text typed into the input on pick, and the option's accessible name unless `name` is set. */
  readonly label: string;
  readonly name?: string;
  readonly group?: string;
  /** Rich content in place of the label (the palette's icon and description). */
  readonly content?: ReactNode;
}

type InputProps = Omit<ComponentProps<'input'>, 'value' | 'onChange' | 'className' | 'ref' | 'list'>;

interface AutocompleteProps extends InputProps {
  /** Already filtered by the caller (it knows what each item matches on). */
  readonly items: readonly AutocompleteItem[];
  readonly value: string;
  readonly onValueChange: (text: string) => void;
  /** Inline: the list always shows under the input (a search in a dialog or flyout). Otherwise a portaled popup that opens as you type. */
  readonly inline?: boolean;
  readonly onPick?: (item: AutocompleteItem) => void;
  readonly groups?: readonly { readonly id: string; readonly label: string }[];
  readonly listLabel?: string;
  readonly emptyText?: string;
  readonly ref?: Ref<HTMLInputElement>;
  /** A leading icon inside the input (search). */
  readonly icon?: IconName;
}

/** A text input with a listbox of suggestions (ARIA combobox, aria-activedescendant): arrows move, Enter picks, Escape closes; focus stays in the input. */
export function Autocomplete({ items, value, onValueChange, inline = false, onPick, groups, listLabel, emptyText, ref, icon, ...input }: AutocompleteProps) {
  const container = usePopupContainer();
  const option = (item: AutocompleteItem) => (
    <Base.Item key={item.id} value={item.label} className="item" aria-label={item.name} onClick={() => { onPick?.(item); }}>
      {item.content ?? <span className="item-label">{item.label}</span>}
    </Base.Item>
  );
  const body = groups === undefined
    ? items.map(option)
    : groups.map((g) => {
      const mine = items.filter((i) => i.group === g.id);
      return mine.length === 0 ? null : (
        <Base.Group key={g.id} className="pop-group" aria-label={g.label}>
          <Base.GroupLabel className="pop-group-label">{g.label}</Base.GroupLabel>
          {mine.map(option)}
        </Base.Group>
      );
    });
  const list = (
    <>
      {emptyText !== undefined && items.length === 0 && <p className="hint pop-empty">{emptyText}</p>}
      <Base.List className={inline ? 'pop-inline' : undefined} aria-label={listLabel}>{body}</Base.List>
    </>
  );
  return (
    <Base.Root
      mode="none"
      value={value}
      onValueChange={(next) => { onValueChange(next); }}
      autoHighlight={inline ? 'always' : false}
      {...(inline ? { inline: true, open: true } : {})}
    >
      {icon === undefined ? <Base.Input {...input} ref={ref} className="in" /> : (
        <div className="ac-field">
          <Icon name={icon} size="sm" />
          <Base.Input {...input} ref={ref} className="in" />
        </div>
      )}
      {inline ? list : (
        <Base.Portal {...(container ? { container } : {})}>
          <Base.Positioner {...POSITIONER} align="start">
            <Base.Popup className="pop">{list}</Base.Popup>
          </Base.Positioner>
        </Base.Portal>
      )}
    </Base.Root>
  );
}
