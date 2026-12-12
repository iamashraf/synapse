import { Component, type ErrorInfo, type ReactNode } from 'react';
import { Banner, Button } from '@/ui';

interface State { readonly failed: boolean }

/** The last stop for a render error in the shell itself (nav, bell, profile menu): a message and a way home, never a white page. */
export class AppErrorBoundary extends Component<{ readonly children: ReactNode }, State> {
  override state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  override componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('App crashed', error, info.componentStack);
  }

  override render(): ReactNode {
    if (!this.state.failed) return this.props.children;
    return (
      <main>
        <Banner tone="danger" title="Something went wrong on this page." action={<Button size="sm" onClick={() => { window.location.assign('/'); }}>Go home</Button>}>
          Nothing was changed. Go home to carry on.
        </Banner>
      </main>
    );
  }
}
