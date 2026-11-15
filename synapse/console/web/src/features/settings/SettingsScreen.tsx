import { useRef } from 'react';
import { useCan, useMe } from '@/auth';
import { Panel, Segmented } from '@/ui';
import { installPasswordFixtures } from './fixtureApi';
import { messages } from './messages';
import { PasswordForm } from './PasswordForm';
import { RoutingPanel } from './RoutingPanel';
import './SettingsScreen.css';

// Fixture mode only. Spelled out so a normal build drops the fake rules.
if (import.meta.env.VITE_FIXTURES === '1') installPasswordFixtures();

export type ThemeChoice = 'system' | 'light' | 'dark';

interface SettingsScreenProps {
  readonly theme: ThemeChoice;
  readonly onThemeChange: (theme: ThemeChoice) => void;
}

const options = (['system', 'light', 'dark'] as const).map((value) => ({ value, label: messages.themes[value] }));

/** Personal settings: change your password, pick a theme. The app passes the theme in (features never import app/). */
export default function SettingsScreen({ theme, onThemeChange }: SettingsScreenProps) {
  const me = useMe();
  const canRoute = useCan()('routing.mode');
  const heading = useRef<HTMLHeadingElement>(null);
  return (
    <div className="set-page">
      <div className="page-h">
        <div className="grow">
          <h1 ref={heading} tabIndex={-1}>{messages.title}</h1>
          <p className="sm muted">{messages.lead}</p>
        </div>
      </div>
      <Panel title={messages.passwordPanel} headingLevel={2}>
        <PasswordForm username={me.name} onChanged={() => { heading.current?.focus(); }} />
      </Panel>
      {canRoute && <RoutingPanel />}
      <Panel title={messages.appearance} headingLevel={2}>
        <div className="set-form">
          <span className="hint" id="theme-hint">{messages.theme}. {messages.themeHint}</span>
          <Segmented label={messages.theme} value={theme} options={options} onChange={onThemeChange} />
        </div>
      </Panel>
    </div>
  );
}
