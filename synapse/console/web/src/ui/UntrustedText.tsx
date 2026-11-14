import './UntrustedText.css';

interface UntrustedTextProps {
  /** Anything a caller, a model, a document or a staff note wrote. */
  readonly text: string;
  /** What screen readers hear first. Default says "Untrusted text"; a heading passes a shorter phrase that still says untrusted. */
  readonly srLabel?: string;
}

/**
 * The only way caller or model text reaches the screen (spec 6.4).
 * It is a React text child: markup shows as characters, a URL is not a link, nothing is parsed.
 * Screen readers hear "untrusted text" first (design language 12).
 */
export function UntrustedText({ text, srLabel = 'Untrusted text: ' }: UntrustedTextProps) {
  return (
    <span className="untrusted">
      <span className="sr">{srLabel}</span>
      {text}
    </span>
  );
}
