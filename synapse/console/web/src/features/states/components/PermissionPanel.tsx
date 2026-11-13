import { Can } from '@/auth';
import { Button, Panel } from '@/ui';

/**
 * Hide when the role never allows it. Disable, with the reason beside it, when the role allows it
 * and the state does not (design language 10.3).
 */
export function PermissionPanel() {
  return (
    <Panel title="Hidden or disabled">
      <div className="col g3">
        <p className="sm">
          Hide an action when the role never allows it. Disable it, with the reason beside it, when the role allows
          it and the state does not.
        </p>
        <div className="row wrap">
          <Button disabledReason="Needs level 2. Caller is level 1.">Order replacement</Button>
        </div>
        <Can
          action="call.takeover"
          fallback={<p className="xs muted">Take over is not shown. It needs a supervisor role.</p>}
        >
          <div className="row wrap">
            <Button variant="sensitive" icon="barge">
              Take over
            </Button>
          </div>
        </Can>
      </div>
    </Panel>
  );
}
