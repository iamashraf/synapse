import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { Table, sortRows, type Column, type SortState } from './Table';

interface Row {
  readonly id: string;
  readonly name: string;
  readonly seconds: number;
}

const rows: readonly Row[] = [
  { id: 'b', name: 'Beta', seconds: 30 },
  { id: 'a', name: 'Alpha', seconds: 90 },
  { id: 'c', name: 'Gamma', seconds: 60 },
];

const columns: readonly Column<Row>[] = [
  { id: 'name', header: 'Name', cell: (row) => row.name, sortValue: (row) => row.name },
  { id: 'seconds', header: 'Seconds', align: 'end', cell: (row) => row.seconds, sortValue: (row) => row.seconds },
];

function names(): string[] {
  return screen
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('cell')[0]?.textContent ?? '');
}

function Sortable() {
  const [state, setState] = useState<SortState | null>(null);
  return (
    <Table
      label="Calls"
      columns={columns}
      rows={rows}
      getRowId={(row) => row.id}
      sorting={{ state, onChange: setState }}
    />
  );
}

describe('sortRows', () => {
  it('sorts a copy in both directions and leaves the input alone', () => {
    expect(sortRows(rows, columns, { columnId: 'seconds', direction: 'asc' }).map((r) => r.id)).toEqual(['b', 'c', 'a']);
    expect(sortRows(rows, columns, { columnId: 'seconds', direction: 'desc' }).map((r) => r.id)).toEqual(['a', 'c', 'b']);
    expect(rows.map((r) => r.id)).toEqual(['b', 'a', 'c']);
  });
});

describe('Table', () => {
  it('is a named, keyboard-scrollable region', () => {
    render(<Table label="Calls" columns={columns} rows={rows} getRowId={(row) => row.id} />);
    const region = screen.getByRole('region', { name: 'Calls' });
    expect(region.getAttribute('tabindex')).toBe('0');
  });

  it('keeps the given order until the user sorts, then sorts and reports aria-sort', async () => {
    render(<Sortable />);
    expect(names()).toEqual(['Beta', 'Alpha', 'Gamma']);
    const header = screen.getByRole('columnheader', { name: 'Name' });
    expect(header.getAttribute('aria-sort')).toBe('none');

    await userEvent.click(within(header).getByRole('button'));
    expect(names()).toEqual(['Alpha', 'Beta', 'Gamma']);
    expect(header.getAttribute('aria-sort')).toBe('ascending');

    await userEvent.click(within(header).getByRole('button'));
    expect(names()).toEqual(['Gamma', 'Beta', 'Alpha']);
    expect(header.getAttribute('aria-sort')).toBe('descending');
  });

  it('shows the empty state instead of an empty table', () => {
    render(<Table label="Calls" columns={columns} rows={[]} getRowId={(row: Row) => row.id} empty={<p>No calls</p>} />);
    expect(screen.getByText('No calls')).toBeTruthy();
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('opens a row with Enter and moves between rows with the arrow keys', async () => {
    const onActivate = vi.fn();
    render(<Table label="Calls" columns={columns} rows={rows} getRowId={(row) => row.id} onActivate={onActivate} />);
    const first = screen.getAllByRole('row')[1];
    expect(first).toBeTruthy();
    first?.focus();
    await userEvent.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(screen.getAllByRole('row')[2]);
    await userEvent.keyboard('{Enter}');
    expect(onActivate).toHaveBeenCalledWith(rows[1]);
  });

  it('marks the selected row without changing the order', () => {
    render(<Table label="Calls" columns={columns} rows={rows} getRowId={(row) => row.id} selectedId="a" />);
    expect(screen.getAllByRole('row')[2]?.getAttribute('aria-current')).toBe('true');
  });
});
