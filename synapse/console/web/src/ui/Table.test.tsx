import { act, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { ConfirmDialog } from './ConfirmDialog';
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
  it('names the table itself and keeps the scroll wrapper focusable', () => {
    render(<Table label="Calls" columns={columns} rows={rows} getRowId={(row) => row.id} />);
    const table = screen.getByRole('table', { name: 'Calls' });
    expect(table.parentElement?.getAttribute('tabindex')).toBe('0');
    expect(table.parentElement?.getAttribute('aria-label')).toBeNull();
  });

  it('says so in a caption when the data is stale', () => {
    const { rerender } = render(<Table label="Calls" columns={columns} rows={rows} getRowId={(row) => row.id} stale />);
    expect(screen.getByText(/may be out of date/)).toBeTruthy();
    rerender(<Table label="Calls" columns={columns} rows={rows} getRowId={(row) => row.id} />);
    expect(screen.queryByText(/may be out of date/)).toBeNull();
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

  describe('with onActivate', () => {
    const setup = (extra: Partial<{ selectedId: string }> = {}) => {
      const onActivate = vi.fn();
      render(<Table label="Calls" columns={columns} rows={rows} getRowId={(row) => row.id} onActivate={onActivate} {...extra} />);
      return { onActivate, bodyRows: () => screen.getAllByRole('row').slice(1) };
    };

    it('makes one row a tab stop and moves it with focus', () => {
      const { bodyRows } = setup();
      expect(bodyRows().map((row) => row.getAttribute('tabindex'))).toEqual(['0', '-1', '-1']);
      act(() => { bodyRows()[2]?.focus(); });
      expect(bodyRows().map((row) => row.getAttribute('tabindex'))).toEqual(['-1', '-1', '0']);
    });

    it('starts the tab stop on the selected row', () => {
      const { bodyRows } = setup({ selectedId: 'c' });
      expect(bodyRows().map((row) => row.getAttribute('tabindex'))).toEqual(['-1', '-1', '0']);
    });

    it('moves with Home and End', async () => {
      const { bodyRows } = setup();
      bodyRows()[1]?.focus();
      await userEvent.keyboard('{End}');
      expect(document.activeElement).toBe(bodyRows()[2]);
      await userEvent.keyboard('{Home}');
      expect(document.activeElement).toBe(bodyRows()[0]);
    });

    it('opens a row once on a single click', async () => {
      const { onActivate } = setup();
      await userEvent.click(screen.getByRole('row', { name: /Alpha/ }));
      expect(onActivate).toHaveBeenCalledTimes(1);
      expect(onActivate).toHaveBeenCalledWith(rows[1]);
    });

    it('does not open twice on a double-click', async () => {
      const { onActivate } = setup();
      await userEvent.dblClick(screen.getByRole('row', { name: /Beta/ }));
      expect(onActivate).toHaveBeenCalledTimes(1);
    });

    it('opens once on Enter and on Space', async () => {
      const { onActivate, bodyRows } = setup();
      bodyRows()[0]?.focus();
      await userEvent.keyboard('{Enter}');
      expect(onActivate).toHaveBeenCalledTimes(1);
      await userEvent.keyboard(' ');
      expect(onActivate).toHaveBeenCalledTimes(2);
    });

    it('leaves a click on a control inside a cell to that control', async () => {
      const onActivate = vi.fn();
      const withButton: readonly Column<Row>[] = [{ id: 'n', header: 'N', cell: (row) => <button type="button">{row.name}</button> }];
      render(<Table label="Calls" columns={withButton} rows={rows} getRowId={(row) => row.id} onActivate={onActivate} />);
      await userEvent.click(screen.getByRole('button', { name: 'Beta' }));
      expect(onActivate).not.toHaveBeenCalled();
    });

    it('does not open the row for clicks and keys inside a dialog rendered in its cell', async () => {
      const onActivate = vi.fn();
      const withDialog: readonly Column<Row>[] = [{ id: 'n', header: 'N', cell: (row) => <ConfirmDialog open title="Sure" consequence={`Consequence ${row.id}`} confirmLabel="Yes" onConfirm={vi.fn()} onCancel={vi.fn()} /> }];
      render(<Table label="Calls" columns={withDialog} rows={rows.slice(0, 1)} getRowId={(row) => row.id} onActivate={onActivate} />);
      await userEvent.click(screen.getByText('Consequence b'));
      await userEvent.keyboard('{ArrowDown}{Home}{End}');
      expect(onActivate).not.toHaveBeenCalled();
      fireEvent.keyDown(screen.getByText('Consequence b'), { key: 'Enter' });
      expect(onActivate).not.toHaveBeenCalled();
    });
  });

  it('marks a nowrap column on its header and cells only', () => {
    const marked = columns.map((c) => (c.id === 'name' ? { ...c, nowrap: true } : c));
    const { container } = render(<Table label="T" columns={marked} rows={rows} getRowId={(r) => r.id} />);
    expect(container.querySelectorAll('th.nowrap, td.nowrap')).toHaveLength(rows.length + 1);
  });

  it('makes the first column sticky only when asked', () => {
    const { container, rerender } = render(<Table label="T" columns={columns} rows={rows} getRowId={(r) => r.id} />);
    expect(container.querySelector('.tblwrap')?.classList.contains('sticky-first')).toBe(false);
    rerender(<Table label="T" columns={columns} rows={rows} getRowId={(r) => r.id} stickyFirstColumn />);
    expect(container.querySelector('.tblwrap')?.classList.contains('sticky-first')).toBe(true);
  });

  it('shows a row\'s detail full width right under that row, and arrow keys skip it', async () => {
    const user = userEvent.setup();
    render(<Table label="T" columns={columns} rows={rows} getRowId={(r) => r.id} onActivate={vi.fn()} detail={(r) => (r.id === 'b' ? <p>History of Beta</p> : undefined)} />);
    const all = screen.getAllByRole('row');
    expect(all.map((r) => r.textContent)).toEqual(['NameSeconds', 'Beta30', 'History of Beta', 'Alpha90', 'Gamma60']);
    expect(screen.getByText('History of Beta').closest('td')?.getAttribute('colspan')).toBe('2');
    screen.getByText('Beta').closest('tr')?.focus();
    await user.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(all[3]);
    await user.keyboard('{ArrowUp}');
    expect(document.activeElement).toBe(all[1]);
  });
});
