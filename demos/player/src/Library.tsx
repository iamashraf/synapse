import { demoHash, formatTime } from './logic.ts';
import type { Manifest } from './types.ts';

export function Library({ manifest }: { manifest: Manifest }) {
  const recorded = manifest.demos.filter((d) => d.video).length;
  return (
    <main className="page">
      <header className="page-head">
        <h1>Synapse demos</h1>
        <p className="lede">
          Short narrated videos of an AI voice and chat contact centre for a made-up company. {recorded} of {manifest.demos.length} are recorded; each one has steps to redo it by hand.
        </p>
      </header>
      {manifest.areas.map((area, ai) => {
        const demos = manifest.demos.filter((d) => d.area === area);
        return (
          <section key={area} className="area" aria-labelledby={`area-${String(ai)}`}>
            <h2 id={`area-${String(ai)}`}>{area}</h2>
            <ul className="grid">
              {demos.map((d) => (
                <li key={d.slug}>
                  <a className="card" href={demoHash(d.slug)}>
                    <span className="card-title">{d.title}</span>
                    <span className="card-promise">{d.promise}</span>
                    <span className="card-meta">
                      {d.video
                        ? <span className="tag tag-video">Video{d.duration ? `, ${formatTime(d.duration)}` : ''}</span>
                        : <span className="tag">Not recorded yet, steps only</span>}
                      {d.chapters.length > 0 && <span className="card-count">{d.chapters.length} chapters</span>}
                    </span>
                  </a>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
      <footer className="foot">Demo data only: the company, its customers and its staff are made up.</footer>
    </main>
  );
}
