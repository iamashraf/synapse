import type { Scenario } from '@/api';
import { Can } from '@/auth';
import { Button, PageHeader, PanelErrorBoundary } from '@/ui';
import { FlowsPanel } from './components/FlowsPanel';
import { messages } from './messages';
import './FlowsScreen.css';

/** `scenario` is for tests and the fixture demo only; the route renders it with none. */
export default function FlowsScreen({ scenario }: { readonly scenario?: Scenario }) {
  return (
    <>
      <PageHeader
        title={messages.title}
        actions={
          <Can action="flows.draft">
            <Button variant="primary" disabledReason={messages.newDraftReason}>
              {messages.newDraft}
            </Button>
          </Can>
        }
      >
        {messages.intro}
      </PageHeader>
      <PanelErrorBoundary what="call flows">
        <FlowsPanel {...(scenario === undefined ? {} : { scenario })} />
      </PanelErrorBoundary>
    </>
  );
}
