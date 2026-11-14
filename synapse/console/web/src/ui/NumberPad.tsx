import { Icon } from './Icon';
import './NumberPad.css';

interface NumberPadProps {
  readonly onDigit: (digit: string) => void;
  readonly onDelete: () => void;
  readonly deleteLabel: string;
}

/** An on-screen pad for a secret entered in a password field. It keeps no value of its own. */
export function NumberPad({ onDigit, onDelete, deleteLabel }: NumberPadProps) {
  return (
    <div className="numpad">
      {['1', '2', '3', '4', '5', '6', '7', '8', '9', '0'].map((digit) => (
        <button key={digit} type="button" className="btn" onClick={() => { onDigit(digit); }}>
          {digit}
        </button>
      ))}
      <button type="button" className="btn" aria-label={deleteLabel} onClick={onDelete}>
        <Icon name="undo" />
      </button>
    </div>
  );
}
