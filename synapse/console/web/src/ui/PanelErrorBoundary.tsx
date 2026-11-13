import { Component, type ErrorInfo, type ReactNode } from 'react';
import { ErrorState } from './States';

interface Props {
  /** Names the panel in the message: "recent calls". */
  readonly what: string;
  readonly children: ReactNode;
}

interface State {
  readonly failed: boolean;
}

/**
 * One boundary per panel (spec 6.2): a panel that throws shows its own ErrorState and the rest of
 * the screen keeps working. The error text is logged for developers, never shown to the user.
 */
export class PanelErrorBoundary extends Component<Props, State> {
  override state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  override componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('Panel crashed', error, info.componentStack);
  }

  override render(): ReactNode {
    if (!this.state.failed) return this.props.children;
    return (
      <ErrorState
        title={`Could not show ${this.props.what}.`}
        onRetry={() => {
          this.setState({ failed: false });
        }}
      >
        The rest of this page still works.
      </ErrorState>
    );
  }
}
