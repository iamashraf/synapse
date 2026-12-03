const W = 88;
const H = 24;
const PAD = 3;

interface SparklineProps {
  /** One value per day, null where there is none (drawn as a gap). */
  readonly values: readonly (number | null)[];
  /** The top of the shared scale, so rows compare. */
  readonly scale: number;
  readonly label: string;
}

/** A 2 px line on a 0 baseline. The last point is a dot with a ring. A day without a value breaks the line. */
export function Sparkline({ values, scale, label }: SparklineProps) {
  const x = (i: number) => (values.length < 2 ? W / 2 : PAD + (i * (W - 2 * PAD)) / (values.length - 1));
  const y = (v: number) => H - 1 - (Math.min(v, scale) / scale) * (H - 4);
  const segments: string[] = [];
  let open = false;
  values.forEach((v, i) => {
    if (v === null) { open = false; return; }
    segments.push(`${open ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`);
    open = true;
  });
  const lastAt = values.findLastIndex((v) => v !== null);
  const last = lastAt < 0 ? null : values[lastAt];
  return (
    <svg className="hl-spark" viewBox={`0 0 ${String(W)} ${String(H)}`} width={W} height={H} role="img" aria-label={label}>
      <line className="base" x1="0" x2={W} y1={H - 0.5} y2={H - 0.5} />
      <path className="ln" d={segments.join('')} />
      {last !== null && last !== undefined && <circle className="pt" cx={x(lastAt)} cy={y(last)} r="2.5" />}
    </svg>
  );
}
