"""Twitch's video ads, which the filter lists cannot reach.

Twitch stitches its ads into the stream itself: the playlist the player downloads every
two seconds lists ad clips from the same servers as the stream, so there is no ad server
to block. TWITCH_JS runs in twitch.tv pages (with Shields up) and wraps the player's worker.

The worker keeps a spare copy of the stream ready, the one Twitch's embedded player gets.
When a break starts, the spare's clips go where the ad clips are, so the stream plays on.
The spare must match the stream being played (same height and frame rate), and it must not
have the ad itself: for that the page asks for the stream without its device id (_FETCH_JS).

Sometimes the spare has an ad too, mostly when a channel is opened. Then Lite cuts the ad
clips out: the player gets no new video and waits (blank before a stream, its last frame in
the middle of one) with a short message over it, then carries on with the stream. If the
video ever fails to decode while the spare plays, the page tells the worker to stop using it
(Twitch's Error #3000 / #4000); from then on breaks are cut.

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
  const streams = new Map();  // media playlist URL -> {channel, usher, height, fps}
  let off = false;  // the page saw a video error - cut, never swap
  // One worker can play two viewings at once: during a break Twitch's page opens a small second player.
  // Each has its own clip numbers, so each has its own state here; mixed up, the big one froze for good.
  const views = new Map();  // master playlist URL -> its viewing
  const view = (usher) => {
    if (!views.has(usher)) {
      views.set(usher, {
        last: '',  // the last playlist with stream clips this player was given
        inAd: false, mode: '',
        placed: new Map(),  // clip number -> when the spare clip put there was filmed
        kept: new Map(),  // playlist URL|clip number -> that clip
      });
      if (views.size > 6) views.delete(views.keys().next().value);
    }
    return views.get(usher);
  };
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
  const parse = (text) => {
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
    return {head, clips};
  };
  const write = (head, clips) => {
    const out = [...head];
    let map = '';
    for (const c of clips) {  // the MAP goes after the DISCONTINUITY, as Twitch sends it: before it, the video froze
      const start = c.tags.filter((t) => t === '#EXT-X-DISCONTINUITY');
      out.push(...start);
      if (c.map !== map || (start.length && c.map)) { map = c.map; out.push(map); }
      out.push(...c.tags.filter((t) => t !== '#EXT-X-DISCONTINUITY'), c.url);
    }
    return out.join('\n') + '\n';
  };
  const cut = (text, me) => {
    const {head, clips} = parse(text);
    const lastAd = clips.map((c) => c.live).lastIndexOf(false), firstAd = clips.findIndex((c) => !c.live);
    let from = lastAd + 1;  // the stream is back: go on from there
    let keep = clips.slice(from);
    if (from && keep.length < READY) keep = [];
    if (!keep.length && firstAd > 0) { from = 0; keep = clips.slice(0, firstAd); }  // the break is just starting
    if (!keep.length && me.last) return me.last;
    const gone = keep.length ? clips.slice(0, from) : [];
    const breaks = gone.reduce((n, c) => n + c.tags.filter((t) => t === '#EXT-X-DISCONTINUITY').length, 0);
    const out = head.map((l) => l.replace(/^(#EXT-X-MEDIA-SEQUENCE:)(\d+)/, (m, t, n) => t + (Number(n) + gone.length))
      .replace(/^(#EXT-X-DISCONTINUITY-SEQUENCE:)(\d+)/, (m, t, n) => t + (Number(n) + breaks)));
    if (gone.length && !keep[0].tags.includes('#EXT-X-DISCONTINUITY')) keep[0].tags.unshift('#EXT-X-DISCONTINUITY');
    const list = write(out, keep);
    if (keep.length) me.last = list;
    return list;
  };

  // Put the clips of the spare copy where the ad clips are, one for one. The list keeps Twitch's own clip
  // numbers, so for the player a break is only a new section at its start and another at its end.
  const when = (c) => Date.parse((c.tags.find((t) => t.startsWith('#EXT-X-PROGRAM-DATE-TIME:')) || '').slice(25)) || 0;
  const tail = (text) => {  // the stream clips after the last ad
    const clips = parse(text).clips;
    return clips.slice(clips.map((c) => c.live).lastIndexOf(false) + 1);
  };
  const fill = (text, copy, url, {placed, kept}) => {
    const {head, clips} = parse(text), spare = tail(copy);
    const first = Number((text.match(/#EXT-X-MEDIA-SEQUENCE:(\d+)/) || [])[1] || 0);
    for (const n of placed.keys()) if (n < first) placed.delete(n);
    for (const [k, v] of kept) if (v.n < first) kept.delete(k);
    const at = (n) => {
      const key = url + '|' + n, t = placed.get(n);
      if (t && !kept.has(key)) {
        const c = spare.find((s) => Math.abs(when(s) - t) < 1000);
        if (c) kept.set(key, {n, c});
      }
      return t && kept.has(key) ? kept.get(key).c : null;
    };
    const slots = clips.map((c, i) => c.live ? c : at(first + i));
    // Fill the open places at the end of the break, up to the stream's own clips if it is back already.
    const back = tail(text), stop = slots.length - back.length, until = back.length ? when(back[0]) - 500 : Infinity;
    let from = stop;
    while (from && !slots[from - 1]) from--;
    if (from || back.length < READY) {
      const t = from ? when(slots[from - 1]) : 0;
      let next = spare.filter((c) => when(c) > t + 500 && when(c) < until);
      if (!from) next = next.slice(-stop);
      // Far behind (the copy had an ad of its own): go on at the newest clips instead.
      if (stop - from > next.length + 2) from = stop - next.length;
      for (let i = from; i < stop && i - from < next.length; i++) {
        placed.set(first + i, when(next[i - from]));
        slots[i] = at(first + i);
      }
    }
    // The newest run of clips without an open place in it: the ones after it are not ready yet.
    let end = slots.length, start = 0;
    for (; end; end = start) {
      while (end && !slots[end - 1]) end--;
      start = slots.slice(0, end).lastIndexOf(null) + 1;
      if (end - start >= READY) break;
    }
    if (!end) return null;
    const out = [];
    for (let i = start; i < end; i++) {
      const c = slots[i], tags = c.tags.filter((t) => t !== '#EXT-X-DISCONTINUITY');
      const fresh = i > start ? clips[i].live !== clips[i - 1].live : start > 0;
      if (fresh || (clips[i].live && tags.length !== c.tags.length)) tags.unshift('#EXT-X-DISCONTINUITY');
      out.push({...c, tags});
    }
    let list = write(head.map((l) => l.replace(/^(#EXT-X-MEDIA-SEQUENCE:)\d+/, (m, t) => t + (first + start))), out);
    // The clips about to come, which a low-latency player fetches ahead: without them it stops for a moment.
    if (end === slots.length) {
      const last = clips[end - 1].live, newest = when(slots[end - 1]) === when(spare[spare.length - 1]);
      // After a live clip they are the stream's own, unless the break is only starting: then they are ads.
      const next = last ? (clips.some((c) => !c.live) ? text : '') : newest ? copy : '';
      list += next.split('\n').filter((l) => l.startsWith('#EXT-X-TWITCH-PREFETCH')).map((l) => l.trim() + '\n').join('');
    }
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

  // The spare copy: the same stream as Twitch's embedded player gets it. Breaks in the middle of a stream
  // are not in it, but like any new viewing it may open with an ad of its own. So it is opened as soon as
  // the stream is, and asked for now and then: by the time of a break that ad is long over.
  // (2026-12-18, 12 channels: clean through 6 of 6 breaks; the popout and autoplay copies had all 6.)
  let spare = null;  // {channel, list: variants}
  let askAt = 0;
  const backup = async (info) => {
    askAt = Date.now() + 8000;
    try {
      if (!spare || spare.channel !== info.channel) {
        const t = await token(info.channel, 'embed');
        if (!t) { debug('no token'); return null; }
        const u = new URL(info.usher);
        u.searchParams.delete('play_session_id');  // a viewing of its own
        u.searchParams.set('sig', t.signature);
        u.searchParams.set('token', t.value);
        const r = await realFetch(u.href);
        if (!r.ok) { debug('usher', r.status); return null; }
        spare = {channel: info.channel, list: variants(await r.text(), u.href)};
      }
      const v = pick(spare.list, info);
      if (!v) { debug('no matching variant', info.height, info.fps); return null; }
      const r = await realFetch(v.url);
      if (!r.ok) { debug('spare copy ran out', r.status); spare = null; return null; }
      const text = await r.text();
      if (text.startsWith('#EXTM3U') && tail(text).length >= READY) { debug('spare', v.height); return text; }
      debug('spare has ads');
    } catch (e) { debug('spare failed', e); }
    return null;
  };

  const mini = (url) => {
    try { return JSON.parse(new URL(url).searchParams.get('token')).player_type === 'picture-by-picture'; } catch (e) { return false; }
  };

  self.fetch = async function (input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || String(input);
    if (!/\.m3u8(\?|$)/.test(url) || !/\.ttvnw\.net\//.test(url)) return realFetch(input, init);
    // Twitch's page opens a small second player seconds before a break, to show the stream beside the
    // ad. With the stream still playing nobody needs it, and it is one more viewing for Twitch to count.
    if (!off && url.includes('usher.ttvnw.net') && mini(url)) { debug('mini player refused'); return new Response('', {status: 404}); }
    const response = await realFetch(input, init);
    if (!response.ok) return response;
    const text = await response.text();
    const headers = new Headers(response.headers);
    headers.delete('content-length');
    headers.delete('content-encoding');
    const answer = (body) => new Response(body, {status: response.status, statusText: response.statusText, headers});
    const master = url.match(/usher\.ttvnw\.net\/api\/(?:v\d+\/)?channel\/hls\/([^/?]+)\.m3u8/);
    if (master) {
      views.delete(url);
      for (const v of variants(text, url)) {
        streams.set(v.url, {channel: decodeURIComponent(master[1]).toLowerCase(), usher: url, height: v.height, fps: v.fps});
      }
      debug('master', master[1], streams.size);
      return answer(text);
    }
    if (cfg.debug && !self.__liteSeen) { self.__liteSeen = true; debug('media', url.slice(0, 140), 'known:', streams.has(url)); }
    const me = view((streams.get(url) || {}).usher || '');
    if (!text.includes(AD)) {
      if (me.inAd) { me.inAd = false; me.mode = ''; tell('end'); }
      me.last = text;
      if (!off && streams.has(url) && Date.now() > askAt) backup(streams.get(url));
      return answer(text);
    }
    if (!me.inAd) { me.inAd = true; tell('ad'); }
    const info = streams.get(url);
    if (!info) debug('unknown playlist', url.slice(0, 120), [...streams.keys()].map((k) => k.slice(0, 120)).join(' , '));
    const copy = !off && info && await backup(info);
    const clean = copy && fill(text, copy, url, me);
    const now = clean ? 'swap' : 'cut';  // cut: no copy without ads - drop the ad clips
    if (now !== me.mode) { me.mode = now; tell(now); debug(now); }
    const before = me.last, list = clean || cut(text, me);
    if (clean) me.last = clean;
    // Nothing new to play: without a pause here the player asks again some 50 times a second.
    else if (list === before || !list.includes('#EXTINF')) {
      tell('wait');
      await new Promise((r) => setTimeout(r, 1000));
    }
    return answer(list);
  };
})
"""

# The page's fetch, wrapped: asks for the stream without saying which device is watching.
# Twitch books a break on the device, and then every copy of the stream here got the ad, the spare
# too. Measured on live channels, 2026-12-18: the spare stayed clean in 6 of 6 breaks that began
# while watching without the id, in 2 of about 12 with it. Everything else goes out untouched.
_FETCH_JS = r"""
((realFetch) => new Proxy(realFetch, {
  apply(target, self, args) {
    const plain = () => Reflect.apply(target, self, args);
    let bare;
    try {
      const [input, init] = args;
      if (!init || typeof init.body !== 'string' || !init.body.includes('PlaybackAccessToken')
          || new URL(String((input && input.url) || input)).hostname !== 'gql.twitch.tv') return plain();
      const headers = new Headers(init.headers);
      for (const name of ['device-id', 'x-device-id']) headers.delete(name);
      bare = [input, {...init, headers}];
    } catch (e) { return plain(); }
    return Reflect.apply(target, self, bare).then(async (r) => {
      // Refused without the id: ask again the way Twitch's page meant to. Better an ad than no stream.
      if (r.ok && (await r.clone().text()).includes('"signature"')) return r;
      return plain();
    });
  },
}))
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
      note.style.cssText = 'position:absolute;left:0;right:0;top:74%%;text-align:center;pointer-events:none;z-index:10';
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
  const pageFetch = window.fetch, liteFetch = %(fetch)s(pageFetch);
  disguise(liteFetch, pageFetch);
  Object.defineProperty(window, 'fetch', {...Object.getOwnPropertyDescriptor(window, 'fetch'), value: liteFetch});
  Object.defineProperty(window, 'Worker', {...Object.getOwnPropertyDescriptor(window, 'Worker'), value: LiteWorker});
})();
"""


def page_js(debug: bool = False) -> str:
    """debug: the worker reports each step of an ad break (scratch tests read them from tab.twitch_log)."""
    return _PAGE_JS % {'worker': json.dumps(_WORKER_JS), 'client': json.dumps(CLIENT_ID),
                       'debug': 'true' if debug else 'false', 'disguise': privacy.disguise_js(),
                       'fetch': _FETCH_JS.strip()}


TWITCH_JS = page_js()


def applies(host: str) -> bool:
    host = (host or '').lower()
    return host == 'twitch.tv' or host.endswith('.twitch.tv')
