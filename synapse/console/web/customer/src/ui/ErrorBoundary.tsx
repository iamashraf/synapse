import { Component, type ReactNode } from 'react';
import { t } from '../messages';

/** Shows one fixed line. The error text is never shown, logged or stored. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  override render() {
    return this.state.failed ? (
      <main className="boundary" role="alert">
        <p>{t('boundary')}</p>
      </main>
    ) : (
      this.props.children
    );
  }
}
