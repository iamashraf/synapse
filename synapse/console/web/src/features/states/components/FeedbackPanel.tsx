import { useState } from 'react';
import { Banner, Button, ConfirmDialog, Panel, useToast } from '@/ui';

/** A dangerous action behind a typed confirmation, plus alerts and a toast (design language 9.3 and 10.4). */
export function FeedbackPanel() {
  const [confirming, setConfirming] = useState(false);
  const { push } = useToast();

  return (
    <Panel title="Dangerous action and feedback">
      <div className="col g3">
        <div className="row wrap">
          <Button
            variant="danger"
            onClick={() => {
              setConfirming(true);
            }}
          >
            Take Lost-card specialist out of service&hellip;
          </Button>
          <Button
            onClick={() => {
              push({ tone: 'success', title: 'Published.', body: 'Cards line v7 is active.' });
            }}
          >
            Show a toast
          </Button>
        </div>
        <Banner tone="verified" title="Freeze requested.">
          Waiting for the guard check.
        </Banner>
        <Banner tone="warning" title="Prompt is over budget.">
          2,610 of 2,500 tokens.
        </Banner>
      </div>
      <ConfirmDialog
        open={confirming}
        tone="danger"
        title="Take Lost-card specialist out of service?"
        consequence="This affects 2 entry points and 6 calls that are live now. Live calls finish on the current version. New calls go to the human queue."
        requireText="lost-card-specialist"
        confirmLabel="Take out of service"
        onCancel={() => {
          setConfirming(false);
        }}
        onConfirm={() => {
          setConfirming(false);
          push({ tone: 'info', title: 'Out of service.', body: 'Lost-card specialist takes no new calls.' });
        }}
      />
    </Panel>
  );
}
