import { lazy, Suspense, useState, type ComponentProps } from 'react';
import './Field.css';

// shortcut: only the sign-in screen needs a combobox before any route loads; it fetches the chunk instead of preloading ~18 KB gz for everyone. Use Autocomplete everywhere else.
const Real = lazy(() => import('./Autocomplete').then((m) => ({ default: m.Autocomplete })));

type Props = ComponentProps<typeof Real>;

/** Autocomplete for the first screen: an identical plain input until the chunk arrives, then the combobox, keeping focus if the input had it. */
export function LazyAutocomplete(props: Props) {
  const [focused, setFocused] = useState(false);
  const { items: _items, inline: _inline, onPick: _onPick, groups: _groups, listLabel: _listLabel, emptyText: _emptyText, icon: _icon, onValueChange, ...input } = props;
  const fallback = (
    <input
      {...input}
      className="in"
      onChange={(event) => { onValueChange(event.target.value); }}
      onFocus={(event) => { setFocused(true); input.onFocus?.(event); }}
      onBlur={(event) => { setFocused(false); input.onBlur?.(event); }}
    />
  );
  return (
    <Suspense fallback={fallback}>
      <Real {...props} autoFocus={props.autoFocus === true || focused} />
    </Suspense>
  );
}
