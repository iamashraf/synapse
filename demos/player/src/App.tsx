import { useEffect, useState } from 'react';
import { Library } from './Library.tsx';
import { parseHash, type Route } from './logic.ts';
import { Player } from './Player.tsx';
import type { Manifest } from './types.ts';

function useRoute(): Route {
  const [route, setRoute] = useState(() => parseHash(window.location.hash));
  useEffect(() => {
    const on = () => { setRoute(parseHash(window.location.hash)); };
    window.addEventListener('hashchange', on);
    return () => { window.removeEventListener('hashchange', on); };
  }, []);
  return route;
}

export function App({ manifest }: { manifest: Manifest | undefined }) {
  const route = useRoute();
  const demo = route.view === 'demo' ? manifest?.demos.find((d) => d.slug === route.slug) : undefined;

  useEffect(() => {
    document.title = demo ? `${demo.title}: Synapse demos` : 'Synapse demos';
    window.scrollTo(0, 0);
  }, [demo]);

  if (!manifest) {
    return <main className="page"><h1>Synapse demos</h1><p className="notice" role="alert">The demo list did not load: player/assets/manifest.js is missing. Run npm run player:build in demos/player.</p></main>;
  }
  if (route.view === 'demo' && demo) {
    return <Player key={demo.slug} manifest={manifest} demo={demo} startAt={route.t} tab={route.tab} />;
  }
  return (
    <>
      {route.view === 'demo' && <p className="notice page-notice" role="alert">No demo is named {route.slug}. Pick one below.</p>}
      <Library manifest={manifest} />
    </>
  );
}
