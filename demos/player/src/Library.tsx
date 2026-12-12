import { demoHash, formatTime, slugOf } from './logic.ts';
import type { Manifest } from './types.ts';

export function Library({ manifest }: { manifest: Manifest }) {
  return (
    <main className="page">
      <header className="page-head">
        <h1>Synapse demos</h1>
        <p className="lede">
          Short narrated videos of an AI voice and chat contact centre for a made-up company. {manifest.demos.length === 0 ? 'No video is published yet.' : `${String(manifest.demos.length)} videos.`}
        </p>
      </header>
      <ul className="grid">
        {manifest.demos.map((d) => (
          <li key={d.file}>
            <a className="card" href={demoHash(slugOf(d.file))}>
              <span className="card-title">{d.title}</span>
              <span className="card-meta">
                <span className="tag tag-video">Video{d.duration ? `, ${formatTime(d.duration)}` : ''}</span>
              </span>
            </a>
          </li>
        ))}
      </ul>
      <footer className="foot">Demo data only: the company, its customers and its staff are made up.</footer>
    </main>
  );
}
