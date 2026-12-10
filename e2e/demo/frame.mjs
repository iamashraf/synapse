// Browser frame for demo videos. Playwright's recordVideo films the page content only (no tab strip, no address bar), so the page is
// recorded at the viewport below the frame and the frame is composited on top afterwards: a 1920x1080 video whose top bar shows the
// REAL current URL (every main-frame navigation, SPA route changes included, is logged with its time and drawn from that log).
import { spawnSync } from 'node:child_process';
import { writeFileSync, mkdirSync } from 'node:fs';

export const FRAME_BAR = 96; // video px: 40 tab strip + 56 toolbar
export const viewportOf = (size) => ({ width: size.width, height: size.height - FRAME_BAR });

const esc = (s) => s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);

// the frame's HTML at video width `w` for one URL (pure, for tests)
export function barHtml(url, w = 1920) {
  let host = url, scheme = '', rest = '';
  try { const u = new URL(url); if (u.host) { host = u.host; scheme = `${u.protocol}//`; rest = u.pathname + u.search + u.hash; } } catch { /* not a URL: show as is */ }
  const badge = scheme === 'http://' ? 'Not secure' : scheme === 'https://' ? 'Secure' : '';
  return `<!doctype html><meta charset="utf-8"><style>
*{box-sizing:border-box;margin:0}body{width:${w}px;height:${FRAME_BAR}px;background:#dee1e6;font:20px -apple-system,"Segoe UI",Helvetica,Arial,sans-serif;color:#202124;overflow:hidden;position:relative}
.dots{position:absolute;left:22px;top:12px;display:flex;gap:10px}.dots i{width:16px;height:16px;border-radius:50%;display:block}
.tab{position:absolute;left:130px;top:6px;width:340px;height:34px;background:#fff;border-radius:12px 12px 0 0;padding:6px 16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:17px}
.bar{position:absolute;left:0;right:0;top:40px;height:56px;background:#fff;border-bottom:1px solid #c8cacd;display:flex;align-items:center;gap:22px;padding:0 24px;font-size:26px;color:#5f6368}
.url{flex:1;height:40px;background:#f1f3f4;border-radius:20px;display:flex;align-items:center;padding:0 20px;gap:12px;font-size:21px;color:#202124;white-space:nowrap;overflow:hidden}
.url b{font-weight:400;color:#5f6368;font-size:17px}.dim{color:#5f6368}
</style><div class="dots"><i style="background:#ff5f57"></i><i style="background:#febc2e"></i><i style="background:#28c840"></i></div>
<div class="tab">${esc(host)}</div>
<div class="bar"><span>&#8592;</span><span>&#8594;</span><span>&#8635;</span><div class="url"><b>${badge}</b><span><span class="dim">${esc(scheme)}</span>${esc(host)}<span class="dim">${esc(rest)}</span></span></div></div>`;
}

// merge a navigation log [{ t (s), url }] into consecutive distinct-URL segments [{ start, end|null, url }]
export function segments(log) {
  const out = [];
  for (const { t, url } of [...log].sort((a, b) => a.t - b.t)) {
    if (out.length && out.at(-1).url === url) continue;
    if (out.length) out.at(-1).end = t;
    out.push({ start: out.length ? t : 0, end: null, url });
  }
  return out;
}

// ffmpeg filter graph: pad the content under the bar, then overlay each segment's bar PNG (input k+1) during its time span
export function frameFilter(segs, size) {
  const f = [`[0:v]pad=${size.width}:${size.height}:0:${FRAME_BAR}:color=#ffffff[b0]`];
  segs.forEach((s, k) => {
    const en = s.end === null ? `gte(t,${s.start.toFixed(3)})` : `between(t,${s.start.toFixed(3)},${s.end.toFixed(3)})`;
    f.push(`[b${k}][${k + 1}:v]overlay=0:0:enable='${en}'[b${k + 1}]`);
  });
  return f.join(';');
}

// Renders each segment's bar with `browser` and writes <raw> framed to <out> (.webm). `log` is [{ t: seconds since the video started, url }].
export async function frameVideo({ browser, raw, out, log, size, work }) {
  const segs = segments(log), pngs = [];
  mkdirSync(work, { recursive: true });
  const ctx = await browser.newContext({ viewport: { width: size.width, height: FRAME_BAR } });
  try {
    const p = await ctx.newPage();
    for (const [k, s] of segs.entries()) {
      await p.setContent(barHtml(s.url, size.width));
      const png = `${work}/bar-${k}.png`;
      writeFileSync(png, await p.screenshot());
      pngs.push(png);
    }
  } finally { await ctx.close(); }
  const args = ['-y', '-v', 'error', '-i', raw, ...pngs.flatMap((p) => ['-i', p]), '-filter_complex', frameFilter(segs, size), '-map', `[b${segs.length}]`,
    '-c:v', 'libvpx', '-deadline', 'good', '-cpu-used', '4', '-crf', '10', '-b:v', '6M', '-threads', '1', // threads 1: libvpx's thread pool stalls ~50x on a loaded machine
    '-an', out];
  const r = spawnSync('ffmpeg', args, { encoding: 'utf8' });
  if (r.status !== 0) throw new Error(`frame ffmpeg failed: ${r.stderr}`);
  return segs;
}
