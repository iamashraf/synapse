import { useCallback, useEffect, useRef, useState } from 'react';
import {
  demoHash, formatTime, keyAction, loadPrefs, savePrefs, slugOf, SPEEDS, targetKind,
  type KeyAction, type Prefs,
} from './logic.ts';
import type { Demo, Manifest } from './types.ts';

const CODEC = 'video/mp4; codecs="avc1.42E01E, opus"';

let autoplayNext = false;

type Problem = null | 'missing' | 'codec';

/** `embedded`: inside the review page, without the page header, the next-demo link and autoplay. */
export function Player({ manifest, demo, startAt, embedded = false }: { manifest: Manifest; demo: Demo; startAt: number | null; embedded?: boolean }) {
  const video = useRef<HTMLVideoElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs);
  const [time, setTime] = useState(startAt ?? 0);
  const [duration, setDuration] = useState(demo.duration ?? 0);
  const [playing, setPlaying] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [problem, setProblem] = useState<Problem>(() => (document.createElement('video').canPlayType(CODEC) === '' ? 'codec' : null));

  const all = manifest.demos;
  const next = all[(all.findIndex((d) => d.file === demo.file) + 1) % Math.max(1, all.length)];
  const nextDemo = next && next.file !== demo.file ? next : undefined;

  const update = (p: Partial<Prefs>) => { setPrefs((old) => { const n = { ...old, ...p }; savePrefs(n); return n; }); };

  useEffect(() => {
    const v = video.current;
    if (!v) return;
    v.volume = prefs.volume;
    v.muted = prefs.muted;
    v.playbackRate = prefs.rate;
  }, [prefs.volume, prefs.muted, prefs.rate, problem]);

  useEffect(() => {
    const on = () => { setFullscreen(document.fullscreenElement === stage.current); };
    document.addEventListener('fullscreenchange', on);
    return () => { document.removeEventListener('fullscreenchange', on); };
  }, []);

  const seekTo = useCallback((t: number) => {
    const v = video.current;
    if (!v) return;
    const end = Number.isFinite(v.duration) && v.duration > 0 ? v.duration : duration;
    v.currentTime = Math.min(Math.max(0, t), end || t);
    setTime(v.currentTime);
  }, [duration]);

  // A new ?t= on the same demo (hash change, no reload) seeks the loaded video.
  useEffect(() => {
    if (startAt !== null && (video.current?.readyState ?? 0) >= 1) seekTo(startAt);
  }, [startAt, seekTo]);

  const toggle = useCallback(() => {
    const v = video.current;
    if (!v) return;
    if (v.paused) v.play().catch(() => { /* blocked or failed: the error event reports a real failure */ });
    else v.pause();
  }, []);

  const toggleFullscreen = useCallback(() => {
    if (document.fullscreenElement) { document.exitFullscreen().catch(() => undefined); return; }
    stage.current?.requestFullscreen().catch(() => undefined);
  }, []);

  const act = useCallback((a: KeyAction) => {
    const v = video.current;
    switch (a.kind) {
      case 'toggle': toggle(); break;
      case 'seek': if (v) seekTo(v.currentTime + a.by); break;
      case 'volume': setPrefs((old) => { const n = { ...old, muted: false, volume: Math.round(Math.min(1, Math.max(0, old.volume + a.by)) * 10) / 10 }; savePrefs(n); return n; }); break;
      case 'fullscreen': toggleFullscreen(); break;
      case 'mute': setPrefs((old) => { const n = { ...old, muted: !old.muted }; savePrefs(n); return n; }); break;
    }
  }, [seekTo, toggle, toggleFullscreen]);

  useEffect(() => {
    if (problem) return;
    const on = (e: KeyboardEvent) => {
      const a = keyAction(e, targetKind(e.target));
      if (!a) return;
      e.preventDefault();
      act(a);
    };
    document.addEventListener('keydown', on);
    return () => { document.removeEventListener('keydown', on); };
  }, [act, problem]);

  const onLoaded = () => {
    const v = video.current;
    if (!v) return;
    if (Number.isFinite(v.duration)) setDuration(v.duration);
    if (startAt !== null) seekTo(startAt);
    if (autoplayNext) { autoplayNext = false; v.play().catch(() => undefined); }
  };

  const onEnded = () => {
    setPlaying(false);
    if (!embedded && prefs.autoNext && nextDemo) { autoplayNext = true; window.location.hash = demoHash(slugOf(nextDemo.file)); }
  };

  const Wrap = embedded ? 'div' : 'main';
  return (
    <Wrap className={embedded ? 'player-embedded' : 'page player-page'}>
      {!embedded && (
        <>
          <nav className="crumbs" aria-label="Breadcrumb"><a href="#/">All demos</a></nav>
          <header className="page-head">
            <h1>{demo.title}</h1>
          </header>
        </>
      )}

      {problem === 'codec' && (
        <div className="notice" role="alert">
          <strong>This browser cannot play the video.</strong> It is H.264 video with Opus audio in an MP4 file. Safari and QuickTime may not play Opus in MP4: try Chrome, Firefox or Edge, or open the file in VLC ({demo.file}).
        </div>
      )}
      {problem === 'missing' && (
        <div className="notice" role="alert">
          <strong>The video did not load.</strong> The file {demo.file} is missing or unreadable in this copy of the repo.
        </div>
      )}

      {problem !== 'codec' && (
        <section className="player" aria-label="Video player">
          <div ref={stage} className={`stage${fullscreen ? ' is-fullscreen' : ''}`}>
            <video
              ref={video}
              src={demo.file}
              controls
              playsInline
              preload="metadata"
              aria-label={`${demo.title} video`}
              onLoadedMetadata={onLoaded}
              onTimeUpdate={(e) => { setTime(e.currentTarget.currentTime); }}
              onSeeked={(e) => { setTime(e.currentTarget.currentTime); }}
              onPlay={() => { setPlaying(true); }}
              onPause={() => { setPlaying(false); }}
              onEnded={onEnded}
              onError={() => { setProblem('missing'); }}
            />
          </div>

          <div className="controls" role="group" aria-label="Player controls">
            <div className="seek">
              <input
                type="range" aria-label="Seek" min={0} max={duration || 0} step={0.1} value={Math.min(time, duration || 0)}
                aria-valuetext={`${formatTime(time)} of ${formatTime(duration)}`}
                onChange={(e) => { seekTo(Number(e.currentTarget.value)); }}
              />
            </div>
            <div className="bar">
              <button type="button" className="btn btn-primary" onClick={toggle} aria-label={playing ? 'Pause (k)' : 'Play (k)'}>
                {playing ? <IconPause /> : <IconPlay />}<span className="btn-text">{playing ? 'Pause' : 'Play'}</span>
              </button>
              <span className="time" aria-live="off">{formatTime(time)} / {formatTime(duration)}</span>
              <span className="spacer" />
              <button type="button" className="btn" onClick={() => { update({ muted: !prefs.muted }); }} aria-pressed={prefs.muted} aria-label="Mute (m)">
                {prefs.muted ? <IconMuted /> : <IconVolume />}
              </button>
              <input type="range" className="volume" aria-label="Volume" min={0} max={1} step={0.05} value={prefs.muted ? 0 : prefs.volume}
                aria-valuetext={prefs.muted ? 'Muted' : `${String(Math.round(prefs.volume * 100))} percent`}
                onChange={(e) => { update({ volume: Number(e.currentTarget.value), muted: false }); }} />
              <label className="speed">
                <span>Speed</span>
                <select value={prefs.rate} onChange={(e) => { update({ rate: Number(e.currentTarget.value) }); }}>
                  {SPEEDS.map((s) => <option key={s} value={s}>{s}x</option>)}
                </select>
              </label>
              <button type="button" className="btn" onClick={toggleFullscreen} aria-label={fullscreen ? 'Exit full screen (f)' : 'Full screen (f)'}>
                <IconFullscreen />
              </button>
            </div>
            <div className="bar bar-sub">
              {!embedded && (
                <label className="check">
                  <input type="checkbox" checked={prefs.autoNext} onChange={(e) => { update({ autoNext: e.currentTarget.checked }); }} />
                  <span>Play the next demo when this one ends{nextDemo ? `: ${nextDemo.title}` : ''}</span>
                </label>
              )}
              <span className="keys">Keys: Space or k play, j and l 10 s, arrows 5 s and volume, f full screen, m mute</span>
            </div>
          </div>
        </section>
      )}

      {nextDemo && !embedded && <p className="next"><a href={demoHash(slugOf(nextDemo.file))}>Next demo: {nextDemo.title}</a></p>}
    </Wrap>
  );
}

const svg = { width: 16, height: 16, viewBox: '0 0 16 16', 'aria-hidden': true, focusable: false, fill: 'currentColor' } as const;
const IconPlay = () => <svg {...svg}><path d="M4 2.5v11l9-5.5z" /></svg>;
const IconPause = () => <svg {...svg}><path d="M4 2.5h3v11H4zM9 2.5h3v11H9z" /></svg>;
const IconVolume = () => <svg {...svg}><path d="M2 6h3l4-3.5v11L5 10H2zM11 5.2a4 4 0 0 1 0 5.6l-.8-.8a2.9 2.9 0 0 0 0-4z" /></svg>;
const IconMuted = () => <svg {...svg}><path d="M2 6h3l4-3.5v11L5 10H2zM10.5 5.5l1 -1 1.5 1.5 1.5-1.5 1 1L14 7l1.5 1.5-1 1L13 8l-1.5 1.5-1-1L12 7z" /></svg>;
const IconFullscreen = () => <svg {...svg}><path d="M2 2h4v1.5H3.5V6H2zM10 2h4v4h-1.5V3.5H10zM2 10h1.5v2.5H6V14H2zM12.5 10H14v4h-4v-1.5h2.5z" /></svg>;
