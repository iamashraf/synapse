import { useRef } from 'react';
import { t, type MsgKey } from '../../messages';
import { useTilt } from '../../ui/motion/pointerFx';
import type { LineInfo } from '../../transport/types';

/** The hint under each line, from the catalogue. A line the catalogue does not know shows its label only. */
const hint = (key: string): string => (`line_${key}` in { line_main: 1, line_lost_card: 1, line_product: 1, line_chat_to_call: 1 } ? t(`line_${key}` as MsgKey) : '');

/** The catalogue calls the general line "Main line", which is staff wording. */
export const lineName = (line: LineInfo): string => (line.key === 'main' ? t('line_main_name') : line.label);

function LineOption({ line, checked, onChange }: { line: LineInfo; checked: boolean; onChange: (key: string) => void }) {
  const card = useRef<HTMLLabelElement>(null);
  useTilt(card);
  return (
    <label ref={card}>
      <input type="radio" name="line" value={line.key} checked={checked} onChange={() => { onChange(line.key); }} />
      <span>
        {lineName(line)}
        {hint(line.key) ? <small>{hint(line.key)}</small> : null}
      </span>
    </label>
  );
}

export function LineChooser({ lines, value, onChange }: { lines: readonly LineInfo[]; value: string; onChange: (key: string) => void }) {
  return (
    <fieldset className="lines">
      <legend className="sr">{t('line_legend')}</legend>
      <p className="lines-q" aria-hidden="true">{t('line_legend')}</p>
      {lines.map((line) => <LineOption key={line.key} line={line} checked={line.key === value} onChange={onChange} />)}
    </fieldset>
  );
}
