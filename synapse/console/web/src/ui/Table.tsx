import type { KeyboardEvent, ReactNode } from 'react';
import { cx } from './cx';
import { Icon } from './Icon';
import './Table.css';

export interface Column<Row> {
  readonly id: string;
  readonly header: string;
  readonly cell: (row: Row) => ReactNode;
  /** Numbers and times align to the end. */
  readonly align?: 'start' | 'end';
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
  /** Makes rows focusable. Enter opens the row, arrow keys move between rows. */
  readonly onActivate?: (row: Row) => void;
  readonly spine?: (row: Row) => Spine | undefined;
  /** Extra attributes for a row, such as `data-testid`. */
  readonly rowAttrs?: (row: Row) => Readonly<Record<`data-${string}`, string>>;
  /** Disconnected: data dims to 60 percent. */
  readonly stale?: boolean;
}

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
}: TableProps<Row>) {
  if (rows.length === 0) return <>{empty}</>;

  const shown = sorting?.state ? sortRows(rows, columns, sorting.state) : rows;

  const onRowKey = (event: KeyboardEvent<HTMLTableRowElement>, row: Row) => {
    if (event.key === 'Enter' && onActivate) {
      onActivate(row);
      return;
    }
    const step = event.key === 'ArrowDown' ? 'nextElementSibling' : event.key === 'ArrowUp' ? 'previousElementSibling' : null;
    if (step) {
      const sibling = event.currentTarget[step];
      if (sibling instanceof HTMLElement) {
        event.preventDefault();
        sibling.focus();
      }
    }
  };

  return (
    // Scrollable region: focusable so keyboard users can scroll it.
    <div className={cx('tblwrap', stale && 'stale')} role="region" aria-label={label} tabIndex={0}>
      <table className="tbl">
        <thead>
          <tr>
            {columns.map((column) => {
              const active = sorting?.state?.columnId === column.id ? sorting.state : null;
              const sortable = column.sortValue !== undefined && sorting !== undefined;
              return (
                <th
                  key={column.id}
                  scope="col"
                  className={cx(column.align === 'end' && 'num')}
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
                      {active && <Icon name={active.direction === 'asc' ? 'chevron-down' : 'chevron-right'} size="sm" />}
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
            return (
              <tr
                key={id}
                {...rowAttrs?.(row)}
                className={cx(owner && `spine spine-${owner}`)}
                aria-current={id === selectedId ? 'true' : undefined}
                tabIndex={onActivate ? 0 : undefined}
                onKeyDown={onActivate ? (event) => { onRowKey(event, row); } : undefined}
                onDoubleClick={onActivate ? () => { onActivate(row); } : undefined}
              >
                {columns.map((column) => (
                  <td key={column.id} className={cx(column.align === 'end' && 'num')}>
                    {column.cell(row)}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
