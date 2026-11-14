import { PageHeader, PanelErrorBoundary } from '@/ui';
import { DisconnectedPanel } from './components/DisconnectedPanel';
import { FeedbackPanel } from './components/FeedbackPanel';
import { MaskedValuePanel } from './components/MaskedValuePanel';
import { PermissionPanel } from './components/PermissionPanel';
import { RecentCallsPanel } from './components/RecentCallsPanel';
import './StatesScreen.css';

/**
 * The reference feature: `mockups/console/states.html` built from the real components, routed by
 * app/routes.ts, reading the Query cache through queries.ts, served by the fixture API.
 * Copy this folder's shape for a new feature: screen, components/, queries.ts, tests.
 * Every panel sits in its own PanelErrorBoundary, so one failing panel never takes the page down.
 */
export default function StatesScreen() {
  return (
    <>
      <PageHeader title="Panel states">One panel, every state. Each state says what happened and what to do next.</PageHeader>
      <div className="states-grid">
        <PanelErrorBoundary what="the loading panel">
          <RecentCallsPanel stateLabel="Loading" scenario="hang" />
        </PanelErrorBoundary>
        <PanelErrorBoundary what="the empty panel">
          <RecentCallsPanel stateLabel="Empty" scenario="empty" />
        </PanelErrorBoundary>
        <PanelErrorBoundary what="the error panel">
          <RecentCallsPanel stateLabel="Error" scenario="error" />
        </PanelErrorBoundary>
        <PanelErrorBoundary what="the disconnected panel">
          <DisconnectedPanel />
        </PanelErrorBoundary>
        <PanelErrorBoundary what="the permission denied panel">
          <RecentCallsPanel stateLabel="Permission denied" scenario="forbidden" />
        </PanelErrorBoundary>
        <PanelErrorBoundary what="the live data panel">
          <RecentCallsPanel stateLabel="Live data, depends on your role" />
        </PanelErrorBoundary>
        <PanelErrorBoundary what="the permissions panel">
          <PermissionPanel />
        </PanelErrorBoundary>
        <PanelErrorBoundary what="the masked value panel">
          <MaskedValuePanel />
        </PanelErrorBoundary>
        <PanelErrorBoundary what="the feedback panel">
          <FeedbackPanel />
        </PanelErrorBoundary>
      </div>
    </>
  );
}
