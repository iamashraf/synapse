import { Fragment, useState, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react';
import { cx } from './cx';
import { Icon } from './Icon';
import { messages } from './messages';
import './Table.css';

export interface Column<Row> {
  readonly id: string;
  readonly header: string;
  readonly cell: (row: Row) => ReactNode;
  /** Numbers and times align to the end. */
  readonly align?: 'start' | 'end';
  /** Short values (status words, ids, durations, dates) that must stay on one line; the table scrolls instead. */
  readonly nowrap?: boolean;
  /** Present means the header sorts by this value. */
  readonly sortValue?: (row: Row) => string | number;
}

export interface SortState {
  readonly columnId: string;
  readonly direction: 'asc' | 'desc';
}

/** Who owns the row: the 3 px spine on its first cell (never the only cue; pair it with a pill). */
export type Spine = 'ai' | 'human' | 'locked';

/** Returns a sorted copy. Live feeds must not call this on every update: sort only when the user asks. */
export function sortRows<Row>(rows: readonly Row[], columns: readonly Column<Row>[], sort: SortState): Row[] {
  const value = columns.find((column) => column.id === sort.columnId)?.sortValue;
  if (!value) return [...rows];
  const sign = sort.direction === 'asc' ? 1 : -1;
  return [...rows].sort((a, b) => {
    const x = value(a);
    const y = value(b);
    return (x < y ? -1 : x > y ? 1 : 0) * sign;
  });
}

interface TableProps<Row> {
  /** Names the table for screen readers. */
  readonly label: string;
  readonly columns: readonly Column<Row>[];
  readonly rows: readonly Row[];
  readonly getRowId: (row: Row) => string;
  /** Shown in place of the table when there are no rows. */
  readonly empty?: ReactNode;
  readonly sorting?: { readonly state: SortState | null; readonly onChange: (next: SortState) => void };
  readonly selectedId?: string;
  /**
   * Makes rows focusable and opens one on a click or Enter or Space. Rows are one tab stop (roving tabindex):
   * ArrowUp, ArrowDown, Home and End move between them.
   * The selected row carries aria-current="true", not aria-selected: this is a plain table, and aria-selected
   * is only valid on grid, listbox and tree rows. It marks the row whose detail is open, which is what "current" means.
   */
  readonly onActivate?: (row: Row) => void;
  readonly spine?: (row: Row) => Spine | undefined;
  /** Extra attributes for a row, such as `data-testid`. */
  readonly rowAttrs?: (row: Row) => Readonly<Record<`data-${string}`, string>>;
  /** Disconnected: data dims to 60 percent. */
  readonly stale?: boolean;
  /** Keeps the first column in view while the table scrolls sideways. Default false. */
  readonly stickyFirstColumn?: boolean;
  /** A row's expanded detail, shown full width right under it; undefined keeps the row closed. */
  readonly detail?: (row: Row) => ReactNode;
}

// A dialog opened from a cell renders inside its <td> (no portal), so its clicks and keys bubble to the row.
const IN_DIALOG = 'dialog, [role="dialog"]';
// A control inside a cell keeps its own click, Enter and Space.
const OWN_INPUT = `a, button, input, select, textarea, ${IN_DIALOG}`;

export function Table<Row>({
  label,
  columns,
  rows,
  getRowId,
  empty = null,
  sorting,
  selectedId,
  onActivate,
  spine,
  rowAttrs,
  stale = false,
  stickyFirstColumn = false,
  detail,
}: TableProps<Row>) {
  // The row that holds the one tab stop: the last focused, else the selected, else the first.
  const [focusedId, setFocusedId] = useState<string>();
  if (rows.length === 0) return <>{empty}</>;

  const shown = sorting?.state ? sortRows(rows, columns, sorting.state) : rows;
  const firstId = shown[0] ? getRowId(shown[0]) : undefined;
  const ids = shown.map(getRowId);
  const tabbable = [focusedId, selectedId].find((id) => id !== undefined && ids.includes(id)) ?? firstId;

  const onRowKey = (event: KeyboardEvent<HTMLTableRowElement>, row: Row) => {
    if (event.target instanceof Element && event.target.closest(IN_DIALOG)) return;
    if ((event.key === 'Enter' || event.key === ' ') && onActivate && !(event.target instanceof Element && event.target.closest(OWN_INPUT))) {  // a control inside the row keeps its own Enter and Space
      event.preventDefault();
      onActivate(row);
      return;
    }
    const rowEl = event.currentTarget;
    // An open detail row is not a row stop.
    const step = (el: Element | null | undefined, next: boolean): Element | null | undefined => (el?.classList.contains('tbl-detail') ? step(next ? el.nextElementSibling : el.previousElementSibling, next) : el);
    const target =
      event.key === 'ArrowDown' ? step(rowEl.nextElementSibling, true)
      : event.key === 'ArrowUp' ? step(rowEl.previousElementSibling, false)
      : event.key === 'Home' ? rowEl.parentElement?.firstElementChild
      : event.key === 'End' ? step(rowEl.parentElement?.lastElementChild, false)
      : null;
    if (target instanceof HTMLElement) {
      event.preventDefault();
      target.focus();
    }
  };

  // One click opens the row. A second click of a double-click (detail 2) must not open it again,
  // and a click on a link or button inside a cell belongs to that control.
  const onRowClick = (event: MouseEvent<HTMLTableRowElement>, row: Row) => {
    if (event.detail > 1 || (event.target instanceof Element && event.target.closest(OWN_INPUT))) return;
    onActivate?.(row);
  };

  return (
    // Scroll wrapper: focusable so keyboard users can scroll it. The table carries the name.
    <div className={cx('tblwrap', stale && 'stale', stickyFirstColumn && 'sticky-first')} tabIndex={0}>
      <table className="tbl" aria-label={label}>
        {stale && <caption className="tbl-stale">{messages.stale}</caption>}
        <thead>
          <tr>
            {columns.map((column) => {
              const active = sorting?.state?.columnId === column.id ? sorting.state : null;
              const sortable = column.sortValue !== undefined && sorting !== undefined;
              return (
                <th
                  key={column.id}
                  scope="col"
                  className={cx(column.align === 'end' && 'num', column.nowrap && 'nowrap')}
                  aria-sort={sortable ? (active ? (active.direction === 'asc' ? 'ascending' : 'descending') : 'none') : undefined}
                >
                  {sortable ? (
                    <button
                      type="button"
                      onClick={() => {
                        sorting.onChange({ columnId: column.id, direction: active?.direction === 'asc' ? 'desc' : 'asc' });
                      }}
                    >
                      {column.header}
                      {active && <Icon name={active.direction === 'asc' ? 'chevron-up' : 'chevron-down'} size="sm" />}
                    </button>
                  ) : (
                    column.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {shown.map((row) => {
            const id = getRowId(row);
            const owner = spine?.(row);
            const more = detail?.(row);
            return (
              <Fragment key={id}>
              <tr
                {...rowAttrs?.(row)}
                className={cx(owner && `spine spine-${owner}`)}
                aria-current={id === selectedId ? 'true' : undefined}
                tabIndex={onActivate ? (id === tabbable ? 0 : -1) : undefined}
                onFocus={onActivate ? () => { setFocusedId(id); } : undefined}
                onKeyDown={onActivate ? (event) => { onRowKey(event, row); } : undefined}
                onClick={onActivate ? (event) => { onRowClick(event, row); } : undefined}
              >
                {columns.map((column) => (
                  <td key={column.id} className={cx(column.align === 'end' && 'num', column.nowrap && 'nowrap')}>
                    {column.cell(row)}
                  </td>
                ))}
              </tr>
              {more !== undefined && (
                <tr className="tbl-detail">
                  <td colSpan={columns.length}>{more}</td>
                </tr>
              )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
