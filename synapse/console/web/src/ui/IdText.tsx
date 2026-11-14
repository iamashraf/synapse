import { IconButton } from './IconButton';
import { useToast } from './Toast';
import { Tooltip } from './Tooltip';
import { UntrustedText } from './UntrustedText';
import './IdText.css';

interface IdTextProps {
  /** An id, ref or checksum. The full value is the tooltip; the line is cut with an ellipsis. */
  readonly value: string;
  /** What it is ("call id"). Names the copy button. */
  readonly label?: string;
  /** Adds a quiet Copy button. */
  readonly copy?: boolean;
}

function CopyButton({ value, label }: { readonly value: string; readonly label: string }) {
  const { push } = useToast();
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
    } catch {
      push({ tone: 'danger', title: 'Could not copy.' });
    }
  };
  return <IconButton icon="copy" label={`Copy ${label}`} onClick={() => void copy()} />;
}

export function IdText({ value, label = 'value', copy = false }: IdTextProps) {
  return (
    <span className="idtext">
      <Tooltip text={value}>
        <span className="idtext-value" tabIndex={0}>
          <UntrustedText text={value} />
        </span>
      </Tooltip>
      {copy && <CopyButton value={value} label={label} />}
    </span>
  );
}
