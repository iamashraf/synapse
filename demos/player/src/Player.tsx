import { useCallback, useEffect, useRef, useState } from 'react';
import { Markdown } from './Markdown.tsx';
import {
  activeChapter, activeCue, demoHash, formatTime, keyAction, loadPrefs, savePrefs, SPEEDS, targetKind,
  type KeyAction, type Prefs, type Tab,
} from './logic.ts';
import type { Demo, Manifest } from './types.ts';

// Opus audio in MP4 is what the narrated mux writes (scripts/demo_narrated_mux.mjs).
const CODEC = 'video/mp4; codecs="avc1.42E01E, opus"';

let autoplayNext = false; // set just before "Next demo" autoplay changes the route

type Problem = null | 'missing' | 'codec';

/** `embedded`: inside the review page, without the page header, the next-demo link and autoplay. */
export function Player({ manifest, demo, startAt, tab: tabFromRoute, embedded = false }: { manifest: Manifest; demo: Demo; startAt: number | null; tab: Tab | null; embedded?: boolean }) {
  const video = useRef<HTMLVideoElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs);
  const [time, setTime] = useState(startAt ?? 0);
  const [duration, setDuration] = useState(demo.duration ?? 0);
  const [playing, setPlaying] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [problem, setProblem] = useState<Problem>(() => (demo.video && document.createElement('video').canPlayType(CODEC) === '' ? 'codec' : null));
  const tabs: Tab[] = [...(demo.chapters.length > 0 ? ['chapters' as const] : []), ...(demo.captions.length > 0 ? ['transcript' as const] : []), 'guide'];
  const [tab, setTab] = useState<Tab>(tabFromRoute && tabs.includes(tabFromRoute) ? tabFromRoute : demo.video ? (tabs[0] ?? 'guide') : 'guide');

  const recorded = manifest.demos.filter((d) => d.video);
  const next = recorded[(recorded.findIndex((d) => d.slug === demo.slug) + 1) % Math.max(1, recorded.length)];
  const nextDemo = next && next.slug !== demo.slug ? next : undefined;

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
      case 'captions': setPrefs((old) => { const n = { ...old, captions: !old.captions }; savePrefs(n); return n; }); break;
      case 'mute': setPrefs((old) => { const n = { ...old, muted: !old.muted }; savePrefs(n); return n; }); break;
    }
  }, [seekTo, toggle, toggleFullscreen]);

  useEffect(() => {
    if (!demo.video || problem) return;
    const on = (e: KeyboardEvent) => {
      const a = keyAction(e, targetKind(e.target));
      if (!a) return;
      e.preventDefault();
      act(a);
    };
    document.addEventListener('keydown', on);
    return () => { document.removeEventListener('keydown', on); };
  }, [act, demo.video, problem]);

  const onLoaded = () => {
    const v = video.current;
    if (!v) return;
    if (Number.isFinite(v.duration)) setDuration(v.duration);
    if (startAt !== null) seekTo(startAt);
    if (autoplayNext) { autoplayNext = false; v.play().catch(() => undefined); }
  };

  const onEnded = () => {
    setPlaying(false);
    if (!embedded && prefs.autoNext && nextDemo) { autoplayNext = true; window.location.hash = demoHash(nextDemo.slug); }
  };

  const cue = activeCue(demo.captions, time);
  const chapterIdx = activeChapter(demo.chapters, time);
  const guideHref = demoHash(demo.slug, { tab: 'guide' });

  const Wrap = embedded ? 'div' : 'main';
  return (
    <Wrap className={embedded ? 'player-embedded' : 'page player-page'}>
      {!embedded && (
        <>
          <nav className="crumbs" aria-label="Breadcrumb"><a href="#/">All demos</a><span aria-hidden="true"> / </span><span>{demo.area}</span></nav>
          <header className="page-head">
            <h1>{demo.title}</h1>
            <p className="lede">{demo.promise}</p>
          </header>
        </>
      )}

      {!demo.video && (
        <div className="notice" role="status">
          <strong>Not recorded yet.</strong> This demo has no video in this copy of the repo. <a href={guideHref} onClick={() => { setTab('guide'); }}>Redo it yourself with the guide</a>.
        </div>
      )}
      {demo.video && problem === 'codec' && (
        <div className="notice" role="alert">
          <strong>This browser cannot play the video.</strong> It is H.264 video with Opus audio in an MP4 file. Safari and QuickTime may not play Opus in MP4: try Chrome, Firefox or Edge, or open the file in VLC ({demo.video}). <a href={guideHref} onClick={() => { setTab('guide'); }}>Read the guide instead</a>.
        </div>
      )}
      {demo.video && problem === 'missing' && (
        <div className="notice" role="alert">
          <strong>The video did not load.</strong> The file {demo.video} is missing or unreadable in this copy of the repo. <a href={guideHref} onClick={() => { setTab('guide'); }}>Redo it yourself with the guide</a>.
        </div>
      )}

      {demo.video && problem !== 'codec' && (
        <section className="player" aria-label="Video player">
          <div ref={stage} className={`stage${fullscreen ? ' is-fullscreen' : ''}`}>
            <video
              ref={video}
              src={demo.video}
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
            {prefs.captions && <p className="caption" data-testid="caption">{cue?.text ?? ''}</p>}
          </div>

          <div className="controls" role="group" aria-label="Player controls">
            <div className="seek">
              <input
                type="range" aria-label="Seek" min={0} max={duration || 0} step={0.1} value={Math.min(time, duration || 0)}
                aria-valuetext={`${formatTime(time)} of ${formatTime(duration)}${chapterIdx >= 0 ? `, ${demo.chapters[chapterIdx]?.title ?? ''}` : ''}`}
                onChange={(e) => { seekTo(Number(e.currentTarget.value)); }}
              />
              <div className="ticks" aria-hidden="true">
                {duration > 0 && demo.chapters.filter((c) => c.start > 0).map((c) => (
                  <span key={c.start} className="tick" style={{ left: `${String((c.start / duration) * 100)}%` }} title={c.title} />
                ))}
              </div>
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
              <button type="button" className="btn" onClick={() => { update({ captions: !prefs.captions }); }} aria-pressed={prefs.captions}>
                <IconCaptions /><span className="btn-text">Captions</span>
              </button>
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
              <span className="keys">Keys: Space or k play, j and l 10 s, arrows 5 s and volume, f full screen, c captions, m mute</span>
            </div>
            {demo.captionTiming === 'estimated' && prefs.captions && (
              <p className="hint">Caption times are estimated from the length of each line, so a caption can lead or trail the voice by a few seconds. The burned-in captions in the video are exact.</p>
            )}
          </div>
        </section>
      )}

      <section className="tabs-wrap">
        <div role="tablist" aria-label="About this demo" className="tabs">
          {tabs.map((t) => (
            <button key={t} type="button" role="tab" id={`tab-${t}`} aria-controls={`panel-${t}`} aria-selected={tab === t}
              className="tab" onClick={() => { setTab(t); }}>
              {t === 'chapters' ? 'Chapters' : t === 'transcript' ? 'Transcript' : 'Redo it yourself'}
            </button>
          ))}
        </div>
        <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} className="panel" tabIndex={0}>
          {tab === 'chapters' && <p className="chapters-hint">One video. Pick a section to jump to that point in it.</p>}
          {tab === 'chapters' && (
            <ol className="chapters">
              {demo.chapters.map((c, i) => (
                <li key={c.start}>
                  <button type="button" className={`row${i === chapterIdx ? ' is-current' : ''}`} aria-current={i === chapterIdx ? 'true' : undefined}
                    disabled={!demo.video || problem !== null} onClick={() => { seekTo(c.start); }}>
                    <span className="row-time">{formatTime(c.start)}</span><span>{c.title}</span>
                  </button>
                </li>
              ))}
            </ol>
          )}
          {tab === 'transcript' && (
            <ol className="chapters">
              {demo.captions.map((c) => (
                <li key={c.id}>
                  <button type="button" className={`row${cue?.id === c.id ? ' is-current' : ''}`} disabled={problem !== null} onClick={() => { seekTo(c.start); }}>
                    <span className="row-time">{formatTime(c.start)}</span><span>{c.text}</span>
                  </button>
                </li>
              ))}
            </ol>
          )}
          {tab === 'guide' && (demo.guide ? <Markdown source={demo.guide} /> : <p>This demo has no GUIDE.md.</p>)}
        </div>
      </section>

      {nextDemo && !embedded && <p className="next"><a href={demoHash(nextDemo.slug)}>Next demo: {nextDemo.title}</a></p>}
    </Wrap>
  );
}

const svg = { width: 16, height: 16, viewBox: '0 0 16 16', 'aria-hidden': true, focusable: false, fill: 'currentColor' } as const;
const IconPlay = () => <svg {...svg}><path d="M4 2.5v11l9-5.5z" /></svg>;
const IconPause = () => <svg {...svg}><path d="M4 2.5h3v11H4zM9 2.5h3v11H9z" /></svg>;
const IconVolume = () => <svg {...svg}><path d="M2 6h3l4-3.5v11L5 10H2zM11 5.2a4 4 0 0 1 0 5.6l-.8-.8a2.9 2.9 0 0 0 0-4z" /></svg>;
const IconMuted = () => <svg {...svg}><path d="M2 6h3l4-3.5v11L5 10H2zM10.5 5.5l1 -1 1.5 1.5 1.5-1.5 1 1L14 7l1.5 1.5-1 1L13 8l-1.5 1.5-1-1L12 7z" /></svg>;
const IconCaptions = () => <svg {...svg}><path d="M1.5 3h13v10h-13zM3 4.5v7h10v-7zM4 7h3v1H5v1h2v1H4zM9 7h3v1h-2v1h2v1H9z" /></svg>;
const IconFullscreen = () => <svg {...svg}><path d="M2 2h4v1.5H3.5V6H2zM10 2h4v4h-1.5V3.5H10zM2 10h1.5v2.5H6V14H2zM12.5 10H14v4h-4v-1.5h2.5z" /></svg>;
