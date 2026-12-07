import type { Scenario } from '@/api';
import { PageHeader, PanelErrorBoundary } from '@/ui';
import { FlowsPanel } from './components/FlowsPanel';
import { messages } from './messages';
import { StudioFlows } from './StudioFlows';
import './FlowsScreen.css';

/** `scenario` is for tests and the fixture demo only; the route renders it with none. */
export default function FlowsScreen({ scenario }: { readonly scenario?: Scenario }) {
  return (
    <>
      <PageHeader title={messages.title}>
        {messages.intro}
      </PageHeader>
      <PanelErrorBoundary what="call flows">
        <FlowsPanel {...(scenario === undefined ? {} : { scenario })} />
      </PanelErrorBoundary>
      <PanelErrorBoundary what="studio flows">
        <StudioFlows />
      </PanelErrorBoundary>
    </>
  );
}
