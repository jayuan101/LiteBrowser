"""Twitch's video ads, which the filter lists cannot reach.

Twitch stitches its ads into the stream itself: the playlist the player downloads every
two seconds lists ad clips from the same servers as the stream, so there is no ad server
to block. TWITCH_JS runs in twitch.tv pages (with Shields up) and wraps the player's
worker. When a playlist has ad clips, the worker quietly fetches the same stream as
Twitch's embedded or pop-out player sees it - which usually has no ads - and plays that
until the break is over. The backup must match the stream being played (same height and
frame rate). If no copy without ads matches (most pre-rolls now), Lite cuts the ad clips
out of the playlist: the player gets no new video, waits out the break (blank before a
stream, its last frame in the middle of one) with a short message over it, then carries on with the
stream - no ad, and no rendition switch for the decoder to choke on. If the video element ever fails to decode while Lite is swapping, the page tells
the worker to stop swapping (Twitch's Error #3000 / #4000); from then on breaks are cut.

The wrapped Worker is a Proxy of the real one, so to the page it still reads as native
code: Twitch's bot check at sign-in must not see a tampered browser. It shares one toString
wrapper with the fingerprinting script - two stacked wrappers failed that check.
"""
import json

from . import privacy

CLIENT_ID = 'kimne78kx3ncx6brgo4mv6wki5h1ko'  # the public client id twitch.tv itself uses

# Runs first inside the player's worker; cfg = {clientId, deviceId, channel}.
_WORKER_JS = r"""
((cfg) => {
  const realFetch = self.fetch.bind(self);
  const AD = 'stitched';  // CLASS="twitch-stitched-ad" / ID="stitched-ad-..." mark the ad clips
  const TYPES = ['embed', 'popout', 'autoplay'];  // players that often get the stream without ads
  const streams = new Map();  // media playlist URL -> {channel, usher, height, fps}
  const backups = new Map();  // channel|type -> {at, variants}
  let inAd = false, mode = '', off = false;  // off: the page saw a video error - cut, never swap
  let bc = null;
  try {
    bc = new BroadcastChannel(cfg.channel);
    bc.onmessage = (e) => { if (e.data === 'stop') off = true; };
  } catch (e) {}
  const tell = (what) => { try { if (bc) bc.postMessage(what); } catch (e) {} };
  const debug = (...what) => { if (cfg.debug) tell({debug: what.map(String).join(' ')}); };

  const variants = (text, base) => {
    const out = [], lines = text.split('\n');
    for (let i = 0; i < lines.length - 1; i++) {
      if (!lines[i].startsWith('#EXT-X-STREAM-INF')) continue;
      const res = (lines[i].match(/RESOLUTION=\d+x(\d+)/) || [])[1];
      const fps = (lines[i].match(/FRAME-RATE=([\d.]+)/) || [])[1];
      const url = lines[i + 1].trim();
      if (url && !url.startsWith('#')) {
        out.push({height: Number(res || 0), fps: Math.round(Number(fps || 30)), url: new URL(url, base).href});
      }
    }
    return out;
  };
  // Only the same rendition: a different height or frame rate mid-stream is what the
  // decoder could not take (Error #3000 / #4000), and a cut break is better than a broken video.
  const pick = (list, info) => list.find((v) => v.height === info.height && v.fps === info.fps) || null;

  // No copy without ads: take the ad clips out. Stream clips are titled "live" (#EXTINF:2.000,live),
  // ad clips are not. Three things keep the player alive through a break in the middle of a stream:
  // - a list with no clips at all makes a playing player stop asking for good, so while only ads
  //   are on offer it gets the last list it had again (as if the stream were late);
  // - it starts again only once READY clips are there: with a single one it ran dry and froze;
  // - clips are numbered from #EXT-X-MEDIA-SEQUENCE, so dropping the first ones moves that number on.
  const READY = 3;
  let last = '';  // the last playlist with stream clips this player was given
  const cut = (text) => {
    const head = [], clips = [];
    let tags = [], map = '';
    for (const raw of text.split('\n')) {
      const l = raw.trim();
      if (!l || l.startsWith('#EXT-X-TWITCH-PREFETCH') || (l.startsWith('#EXT-X-DATERANGE') && l.includes(AD))) continue;
      if (l.startsWith('#EXT-X-MAP')) map = l;
      else if (/^#(EXTINF|EXT-X-(PROGRAM-DATE-TIME|BYTERANGE|KEY|GAP|DISCONTINUITY$))/.test(l)) tags.push(l);
      else if (l.startsWith('#')) head.push(l);
      else { clips.push({live: tags.some((t) => /^#EXTINF.*,live$/.test(t)), tags, map, url: l}); tags = []; }
    }
    const lastAd = clips.map((c) => c.live).lastIndexOf(false), firstAd = clips.findIndex((c) => !c.live);
    let from = lastAd + 1;  // the stream is back: go on from there
    let keep = clips.slice(from);
    if (from && keep.length < READY) keep = [];
    if (!keep.length && firstAd > 0) { from = 0; keep = clips.slice(0, firstAd); }  // the break is just starting
    if (!keep.length && last) return last;
    const gone = keep.length ? clips.slice(0, from) : [];
    const breaks = gone.reduce((n, c) => n + c.tags.filter((t) => t === '#EXT-X-DISCONTINUITY').length, 0);
    const out = head.map((l) => l.replace(/^(#EXT-X-MEDIA-SEQUENCE:)(\d+)/, (m, t, n) => t + (Number(n) + gone.length))
      .replace(/^(#EXT-X-DISCONTINUITY-SEQUENCE:)(\d+)/, (m, t, n) => t + (Number(n) + breaks)));
    if (gone.length && !keep[0].tags.includes('#EXT-X-DISCONTINUITY')) keep[0].tags.unshift('#EXT-X-DISCONTINUITY');
    map = '';
    for (const c of keep) {  // the MAP goes after the DISCONTINUITY, as Twitch sends it: before it, the video froze
      const start = c.tags.filter((t) => t === '#EXT-X-DISCONTINUITY');
      out.push(...start);
      if (c.map !== map || (start.length && c.map)) { map = c.map; out.push(map); }
      out.push(...c.tags.filter((t) => t !== '#EXT-X-DISCONTINUITY'), c.url);
    }
    const list = out.join('\n') + '\n';
    if (keep.length) last = list;
    return list;
  };

  const token = async (channel, type) => {
    // No Device-ID: a pre-roll belongs to the device that is watching, and the backup is nobody's.
    const headers = {'Client-ID': cfg.clientId, 'Content-Type': 'text/plain;charset=UTF-8'};
    if (cfg.deviceId && cfg.sendDevice) headers['Device-ID'] = cfg.deviceId;
    const r = await realFetch('https://gql.twitch.tv/gql', {method: 'POST', headers, body: JSON.stringify({
      operationName: 'PlaybackAccessToken_Template',
      query: 'query PlaybackAccessToken_Template($login: String!, $isLive: Boolean!, $vodID: ID!, $isVod: Boolean!, $playerType: String!) {  streamPlaybackAccessToken(channelName: $login, params: {platform: "web", playerBackend: "mediaplayer", playerType: $playerType}) @include(if: $isLive) {    value    signature    __typename  }  videoPlaybackAccessToken(id: $vodID, params: {platform: "web", playerBackend: "mediaplayer", playerType: $playerType}) @include(if: $isVod) {    value    signature    __typename  }}',
      variables: {isLive: true, login: channel, isVod: false, vodID: '', playerType: type}})});
    const t = ((await r.json()).data || {}).streamPlaybackAccessToken;
    return t && t.value && t.signature ? t : null;
  };

  let retryAt = 0;  // every copy had ads: look again in a few seconds, not on every playlist refresh
  const backup = async (info) => {
    if (Date.now() < retryAt) return null;
    const found = await tryBackups(info);
    if (!found) retryAt = Date.now() + 8000;
    return found;
  };
  const tryBackups = async (info) => {
    for (const type of TYPES) {
      const key = info.channel + '|' + type;
      try {
        let b = backups.get(key);
        if (!b || Date.now() - b.at > 5 * 60 * 1000) {
          const t = await token(info.channel, type);
          if (!t) { debug('no token', type); continue; }
          const u = new URL(info.usher);
          u.searchParams.set('sig', t.signature);
          u.searchParams.set('token', t.value);
          const r = await realFetch(u.href);
          if (!r.ok) { debug('usher', r.status, type); continue; }
          b = {at: Date.now(), variants: variants(await r.text(), u.href)};
          backups.set(key, b);
        }
        const v = pick(b.variants, info);
        if (!v) { debug('no matching variant', type, info.height, info.fps); continue; }
        const r = await realFetch(v.url);
        const text = r.ok ? await r.text() : '';
        if (text.startsWith('#EXTM3U') && !text.includes(AD)) { debug('backup', type, v.height); return text; }
        debug('backup has ads too', type, r.status);
      } catch (e) { debug('backup failed', type, e); }
    }
    return null;
  };

  self.fetch = async function (input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || String(input);
    if (!/\.m3u8(\?|$)/.test(url) || !/\.ttvnw\.net\//.test(url)) return realFetch(input, init);
    const response = await realFetch(input, init);
    if (!response.ok) return response;
    const text = await response.text();
    const headers = new Headers(response.headers);
    headers.delete('content-length');
    headers.delete('content-encoding');
    const answer = (body) => new Response(body, {status: response.status, statusText: response.statusText, headers});
    const master = url.match(/usher\.ttvnw\.net\/api\/(?:v\d+\/)?channel\/hls\/([^/?]+)\.m3u8/);
    if (master) {
      last = '';
      for (const v of variants(text, url)) {
        streams.set(v.url, {channel: decodeURIComponent(master[1]).toLowerCase(), usher: url, height: v.height, fps: v.fps});
      }
      debug('master', master[1], streams.size);
      return answer(text);
    }
    if (cfg.debug && !self.__liteSeen) { self.__liteSeen = true; debug('media', url.slice(0, 140), 'known:', streams.has(url)); }
    if (!text.includes(AD)) {
      if (inAd) { inAd = false; mode = ''; tell('end'); }
      last = text;
      return answer(text);
    }
    if (!inAd) { inAd = true; tell('ad'); }
    const info = streams.get(url);
    if (!info) debug('unknown playlist', url.slice(0, 120), [...streams.keys()].map((k) => k.slice(0, 120)).join(' , '));
    const clean = !off && info && await backup(info);
    const now = clean ? 'swap' : 'cut';  // cut: no matching copy without ads - drop the ad clips
    if (now !== mode) { mode = now; tell(now); debug(now); }
    const before = last, list = clean || cut(text);
    if (clean) last = clean;
    // Nothing new to play: without a pause here the player asks again some 50 times a second.
    else if (list === before || !list.includes('#EXTINF')) {
      tell('wait');
      await new Promise((r) => setTimeout(r, 1000));
    }
    return answer(list);
  };
})
"""

_PAGE_JS = r"""
(() => {
  const host = location.hostname;
  if (!(host === 'twitch.tv' || host.endsWith('.twitch.tv')) || window.__liteTwitch) return;
  Object.defineProperty(window, '__liteTwitch', {value: true});
  const webview = window.chrome && window.chrome.webview;
  const post = (m) => { try { if (webview) webview.postMessage(m); } catch (e) {} };
  const channel = 'lite-twitch-' + Math.random().toString(36).slice(2);
  let page = null, swapping = false, lastSwap = 0;
  // "Ad break" over the player while Lite waits one out, or it looks broken. The worker says 'wait'
  // every few seconds while it has only ads to offer; the message shows once the picture has really
  // stopped (the player first plays what it had buffered) and goes when it moves again.
  const GRACE = 10000;  // after the last 'wait': time for the stream to start, then give up on it
  let note = null, timer = 0, waitAt = 0, since = 0, video = null, time = -1, movedAt = 0;
  const unshow = () => { if (note) note.remove(); note = null; since = 0; };
  const show = (v) => {
    const box = v.parentElement;
    if (!box) return;
    if (!since) since = Date.now();
    if (!note) {
      note = document.createElement('div');
      note.id = 'lite-ad-break';
      note.setAttribute('role', 'status');
      note.style.cssText = 'position:absolute;left:0;right:0;top:62%%;text-align:center;pointer-events:none;z-index:10';
      const text = document.createElement('span');
      text.style.cssText = 'display:inline-block;padding:10px 18px;border-radius:10px;background:rgba(0,0,0,.8);'
        + 'color:#fff;font:600 15px/1.4 "Segoe UI",sans-serif';
      note.appendChild(text);
    }
    if (note.parentElement !== box) box.appendChild(note);
    const s = Math.floor((Date.now() - since) / 1000);
    note.firstChild.textContent = 'Ad break, waiting for the stream (' + Math.floor(s / 60) + ':' + String(s %% 60).padStart(2, '0') + ')';
  };
  const look = () => {
    const now = Date.now();
    if (now - waitAt > GRACE) { clearInterval(timer); timer = 0; video = null; unshow(); return; }
    const area = (v) => v.clientWidth * v.clientHeight;
    const v = [...document.querySelectorAll('video')].sort((a, b) => area(b) - area(a))[0];
    if (!v || !area(v)) { unshow(); return; }
    if (v !== video) { video = v; time = v.currentTime; movedAt = now; }
    if (v.currentTime !== time) { time = v.currentTime; movedAt = now; unshow(); return; }
    if (v.paused && v.readyState > 2) { unshow(); return; }  // you paused it: there is video to play
    if (now - movedAt >= 1000) show(v);
  };
  const waiting = () => { waitAt = Date.now(); if (!timer) timer = setInterval(look, 500); };
  try {
    page = new BroadcastChannel(channel);
    page.onmessage = (e) => {
      if (e.data === 'ad') post({lite: 'twitchad'});
      else if (e.data === 'wait') waiting();
      else if (e.data === 'swap') swapping = true;
      else if (e.data === 'cut' || e.data === 'end') { if (swapping) lastSwap = Date.now(); swapping = false; }
      else if (e.data && e.data.debug) post({lite: 'twitchad', debug: String(e.data.debug).slice(0, 600)});
    };
  } catch (e) {}
  // A <video> that fails to decode or rejects its source (Twitch's Error #3000 / #4000) while
  // Lite swaps or just after: stop swapping for this page, so later breaks are cut instead.
  try {
    document.addEventListener('error', (e) => {
      const v = e.target;
      if (!v || v.tagName !== 'VIDEO' || !v.error || v.error.code < 3) return;
      if (!swapping && Date.now() - lastSwap > 30000) return;
      try { if (page) page.postMessage('stop'); } catch (err) {}
      post({lite: 'twitchad', debug: 'video error ' + v.error.code + ' while swapping - swapping off for this page'});
    }, true);
  } catch (e) {}
  const cookie = (name) => (document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)')) || [])[1] || '';
  const WORKER = %(worker)s;
  const source = (url) => {  // the player's worker: a small blob that imports the real script
    const xhr = new XMLHttpRequest();
    xhr.open('GET', url, false);
    xhr.send();
    return xhr.responseText;
  };
  const RealWorker = window.Worker;
  if (!RealWorker) return;
  const LiteWorker = new Proxy(RealWorker, {
    construct(target, args, newTarget) {
      try {
        const url = new URL(String(args[0]), location.href);
        const opts = args[1];
        if (url.protocol === 'blob:' && /(^|\.)twitch\.tv$/.test(new URL(url.pathname).hostname)
            && !(opts && opts.type === 'module')) {
          const code = source(url.href);
          if (/amazon-ivs|wasmworker/i.test(code)) {
            const cfg = {clientId: %(client)s, deviceId: decodeURIComponent(cookie('unique_id')), channel, debug: %(debug)s};
            const blob = new Blob([WORKER + '(' + JSON.stringify(cfg) + ');\n' + code], {type: 'text/javascript'});
            const wrapped = Reflect.construct(target, [URL.createObjectURL(blob), opts], newTarget);
            post({lite: 'twitchad', worker: true});
            return wrapped;
          }
        }
      } catch (e) {}
      return Reflect.construct(target, args, newTarget);
    },
  });
  // A Proxy prints as "function () { [native code] }"; the real one says "function Worker() ...".
  // toString answers for the original through Lite's one shared wrapper (privacy.disguise_js):
  // a wrapper of its own on top of the fingerprinting one is what Twitch's sign-in check caught.
  const disguise = %(disguise)s;
  disguise(LiteWorker, RealWorker);
  Object.defineProperty(window, 'Worker', {...Object.getOwnPropertyDescriptor(window, 'Worker'), value: LiteWorker});
})();
"""


def page_js(debug: bool = False) -> str:
    """debug: the worker reports each step of an ad break (scratch tests read them from tab.twitch_log)."""
    return _PAGE_JS % {'worker': json.dumps(_WORKER_JS), 'client': json.dumps(CLIENT_ID),
                       'debug': 'true' if debug else 'false', 'disguise': privacy.disguise_js()}


TWITCH_JS = page_js()


def applies(host: str) -> bool:
    host = (host or '').lower()
    return host == 'twitch.tv' or host.endswith('.twitch.tv')
