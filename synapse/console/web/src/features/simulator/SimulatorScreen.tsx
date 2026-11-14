import { isApiError, type Line } from '@/api';
import {
  Banner,
  EmptyState,
  ErrorState,
  ExternalLink,
  ForbiddenState,
  Link,
  PageHeader,
  PanelErrorBoundary,
  Pill,
  SkeletonRows,
  Table,
  UntrustedText,
  type Column,
} from '@/ui';
import { callerUrl, messages } from './messages';
import { useLines } from './queries';

const columns: readonly Column<Line>[] = [
  {
    id: 'line',
    header: messages.columns.line,
    cell: (line) => (
      <span className="row">
        <UntrustedText text={line.label} />
        {line.testOnly && <Pill tone="warning">{messages.testOnly}</Pill>}
      </span>
    ),
  },
  { id: 'number', header: messages.columns.number, cell: (line) => <UntrustedText text={line.number ?? messages.noNumber} /> },
  { id: 'flow', header: messages.columns.flow, cell: (line) => <span className="mono"><UntrustedText text={`${line.flow}@${line.version}`} /></span> },
  {
    id: 'action',
    header: messages.columns.action,
    cell: (line) => <ExternalLink href={callerUrl(line.id)}>{messages.open}</ExternalLink>,
  },
];

export default function SimulatorScreen() {
  const query = useLines();
  return (
    <>
      <PageHeader title={messages.title} />
      <Banner tone="warning" title={messages.banner}>
        {messages.explainer} <Link to="/wall">{messages.wall}</Link>.
      </Banner>
      <PanelErrorBoundary what="the lines">
        {query.data ? (
          <Table
            label={messages.tableLabel}
            columns={columns}
            rows={query.data.items}
            getRowId={(line) => line.id}
            empty={<EmptyState title={messages.empty.title}>{messages.empty.body}</EmptyState>}
          />
        ) : query.isError ? (
          isApiError(query.error) && query.error.forbidden ? (
            <ForbiddenState>{messages.forbidden}</ForbiddenState>
          ) : (
            <ErrorState
              title={messages.error.title}
              onRetry={() => { void query.refetch(); }}
              reference={isApiError(query.error) ? query.error.ref : undefined}
            >
              {messages.error.body}
            </ErrorState>
          )
        ) : (
          <SkeletonRows label={messages.loading} />
        )}
      </PanelErrorBoundary>
    </>
  );
}
