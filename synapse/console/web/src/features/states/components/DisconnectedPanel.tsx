import { Banner, Panel, Pill, Table, type Column } from '@/ui';

interface Row {
  readonly id: string;
  readonly caller: string;
  readonly handler: string;
  readonly time: string;
}

const rows: readonly Row[] = [
  { id: 'a210', caller: 'Caller 1001', handler: 'Lost-card AI', time: '01:48' },
  { id: 'b7c4', caller: 'Caller 1004', handler: 'Payments AI', time: '02:31' },
];

const columns: readonly Column<Row>[] = [
  { id: 'id', header: 'Call', cell: (row) => <span className="mono">{row.id}</span> },
  { id: 'caller', header: 'Caller', cell: (row) => row.caller },
  { id: 'handler', header: 'Handled by', cell: (row) => row.handler },
  { id: 'time', header: 'Time', align: 'end', cell: (row) => <span className="mono">{row.time}</span> },
];

/** The stream is down: data dims and is timestamped. Real screens get this from useLiveState() and LiveBanner. */
export function DisconnectedPanel() {
  return (
    <Panel title="Recent calls" body="flat" actions={<Pill tone="unverified" icon="layers">Disconnected</Pill>}>
      <div className="states-banner">
        <Banner tone="warning" title="Live updates paused.">
          Reconnecting in 8 s. Showing data from 14:02:11.
        </Banner>
      </div>
      <Table label="Recent calls, last known" columns={columns} rows={rows} getRowId={(row) => row.id} stale empty={null} />
    </Panel>
  );
}
