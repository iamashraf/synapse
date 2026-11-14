import { useEffect, useRef } from 'react';
import { useMe } from '@/auth';
import { Icon } from '@/ui';
import { installPasswordFixtures } from './fixtureApi';
import { messages } from './messages';
import { PasswordForm } from './PasswordForm';
import './SettingsScreen.css';

if (import.meta.env.VITE_FIXTURES === '1') installPasswordFixtures();

/**
 * "Set your password" for an account that must change it (first superuser, or a reset). The same form as
 * Settings on the public card. The app shows it instead of the shell while /api/me says must_change_password.
 */
export default function SetPasswordScreen({ onSignOut }: { readonly onSignOut: () => void }) {
  const me = useMe();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, []);
  return (
    <>
      <a className="skip" href="#main">{messages.skip}</a>
      <main id="main" className="set-page">
        <div className="panel set-card">
          <div className="set-brand"><Icon name="sliders" /><span>Synapse</span></div>
          <h1 ref={heading} tabIndex={-1}>{messages.mustTitle}</h1>
          <p className="set-lead">{messages.mustLead}</p>
          <p className="hint">{messages.signedInAs} <span className="mono">{me.name}</span></p>
          <PasswordForm username={me.name} onSignOut={onSignOut} />
        </div>
      </main>
    </>
  );
}
