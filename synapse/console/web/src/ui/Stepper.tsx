import { Icon } from './Icon';
import './Stepper.css';

interface StepperProps {
  readonly label: string;
  readonly steps: readonly string[];
  /** Index of the step in progress. Earlier steps are done, later ones wait. */
  readonly current: number;
  readonly words: { readonly done: string; readonly doing: string; readonly waiting: string };
}

/** Named progress steps. State is an icon and a word, never colour alone. */
export function Stepper({ label, steps, current, words }: StepperProps) {
  return (
    <ol className="stepper" aria-label={label}>
      {steps.map((step, i) => (
        <li key={step} aria-current={i === current ? 'step' : undefined}>
          {i < current ? <Icon name="check" size="sm" /> : <span className={i === current ? 'dot now' : 'dot'} aria-hidden="true" />}
          {step} <span className="sr">({i < current ? words.done : i === current ? words.doing : words.waiting})</span>
        </li>
      ))}
    </ol>
  );
}
