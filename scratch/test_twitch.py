"""Offline checks for browser/twitch.py: the player-worker code runs in node against a fake Twitch.

    python scratch/test_twitch.py

The fake serves a master playlist, a media playlist with stitched ad clips, access tokens
for the backup player types, and backup playlists with or without ads - no network.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, ROOT)
from browser import filters, privacy, twitch  # noqa: E402

failures = 0


def check(name, ok, detail=''):
    global failures
    failures += not ok
    print(f'{"PASS" if ok else "FAIL"}  {name}' + ('' if ok else f'\n      {detail}'))


HARNESS = r"""
const W = 'https://video-weaver.fra05.hls.ttvnw.net/v1/playlist/';
const master = (prefix, fps) => '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=8000000,RESOLUTION=1920x1080,FRAME-RATE=' + (fps || '60.000') + '\n'
  + W + prefix + '1080.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=1400000,RESOLUTION=852x480\n' + W + prefix + '480.m3u8\n';
const live = (n) => `#EXT-X-PROGRAM-DATE-TIME:2026-10-16T12:00:0${n}Z\n#EXTINF:2.000,live\nhttps://edge.ttvnw.net/live${n}.ts\n`;
const ad = (n) => `#EXT-X-PROGRAM-DATE-TIME:2026-10-16T12:00:0${n}Z\n#EXTINF:2.000,Amazon|12345\nhttps://edge.ttvnw.net/ad${n}.ts\n`;
const head = '#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:100\n';
const ADTAG = '#EXT-X-DATERANGE:ID="stitched-ad-1",CLASS="twitch-stitched-ad",START-DATE="2026-10-16T12:00:00Z",DURATION=30\n';
// The spare copy's clips: filmed at the same moments, under numbers and names of their own.
const sp = (n) => live(n).replace('/live', '/spare');
const list = (seq, ...c) => '#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:' + seq + '\n' + c.join('');
const PRE = (u) => '#EXT-X-TWITCH-PREFETCH:https://edge.ttvnw.net/' + u + '.ts\n';
let main = '', copy = '', gone = false;
let stage = 'back', backupHasAds = false, backupFps = '60.000', requests = [];
const routes = (url, init) => {
  requests.push(url);
  if (url.startsWith('https://gql.twitch.tv/gql')) {
    const body = JSON.parse(init.body);
    if (init.headers['Client-ID'] !== CLIENT || body.variables.login !== 'somechannel' || body.variables.playerType !== 'embed') return {status: 400, text: '{}'};
    return {status: 200, text: JSON.stringify({data: {streamPlaybackAccessToken: {value: 'tok-' + body.variables.playerType, signature: 'sig-' + body.variables.playerType}}})};
  }
  if (url.includes('usher.ttvnw.net')) {
    const sig = new URL(url).searchParams.get('sig');
    return {status: 200, text: sig === 'orig' || sig === 'second' ? master(sig) : master(sig.replace('sig-', ''), backupFps)};
  }
  if (url === W + 'second1080.m3u8') return {status: 200, text: list(0, ADTAG, ad(1), ad(2))};
  if (url === W + 'orig1080.m3u8' && main) return {status: 200, text: main};
  if (url === W + 'orig1080.m3u8') return {status: 200, text: head + ADTAG + ad(1) + ad(2) + '#EXT-X-TWITCH-PREFETCH:https://edge.ttvnw.net/ad3.ts\n' + (stage === 'resuming' ? live(3) : stage === 'ads' ? '' : live(3) + live(4) + live(5))};
  if (url.startsWith(W)) return {status: gone ? 403 : 200, text: backupHasAds ? head + ADTAG + ad(1) : copy};
  return {status: 404, text: ''};
};
globalThis.self = globalThis;
self.fetch = async (input, init) => {
  const url = typeof input === 'string' ? input : input.url;
  const r = routes(url, init || {});
  return new Response(r.text, {status: r.status, headers: {'content-type': 'application/vnd.apple.mpegurl', 'content-length': String(r.text.length)}});
};
const told = [], channels = [];
globalThis.BroadcastChannel = class { constructor(name) { this.name = name; channels.push(this); } postMessage(m) { told.push(m); } };
const CLIENT = CLIENT_ID_VALUE;
(WORKER)({clientId: CLIENT, deviceId: 'dev1', channel: 'lite-twitch-test'});
// The page's "stop swapping" message (sent after a video error), as the worker's channel gets it.
const stop = () => { for (const c of channels) if (c.onmessage) c.onmessage({data: 'stop'}); };

(async () => {
  const out = {};
  await self.fetch('https://usher.ttvnw.net/api/v2/channel/hls/somechannel.m3u8?sig=orig&token=t&allow_source=true');
  const ask = async () => (await self.fetch(W + 'orig1080.m3u8')).text();
  main = head + live(1) + live(2);
  out.clean = await ask();
  await new Promise((r) => setTimeout(r, 200));
  out.early = requests.slice();  // the spare is opened while the stream plays, before any break
  requests = [];
  copy = list(900, sp(1), sp(2), sp(3), sp(4), PRE('spare5'));
  main = list(100, live(1), live(2), live(3), ADTAG, ad(4), PRE('ad5'));
  out.start = await ask();
  out.startRequests = requests.slice();
  copy = list(901, sp(2), sp(3), sp(4), sp(5), sp(6), PRE('spare7'));
  main = list(102, live(3), ADTAG, ad(4), ad(5), ad(6), PRE('ad7'));
  out.middle = await ask();
  copy = list(902, sp(3), sp(4), sp(5), sp(6));  // the spare is a clip behind
  main = list(103, ADTAG, ad(4), ad(5), ad(6), ad(7));
  out.behind = await ask();
  // Twitch's small second player starts up in the middle of the break, with an ad of its own
  await self.fetch('https://usher.ttvnw.net/api/v2/channel/hls/somechannel.m3u8?sig=second&token=t&allow_source=true');
  out.second = await (await self.fetch(W + 'second1080.m3u8')).text();
  out.behind2 = await ask();
  main = list(104, ADTAG, ad(5), ad(6), ad(7), live(8));  // the stream is back, and the spare still behind
  out.gap = await ask();
  copy = list(904, sp(5), sp(6), sp(7), sp(8));
  main = list(104, ADTAG, ad(5), ad(6), ad(7), live(8), PRE('live9'));
  out.over = await ask();
  gone = true; out.ranOut = await ask(); gone = false;
  requests = [];
  out.reopened = await ask();
  out.reopenedRequests = requests.slice();
  // A break already under way when the spare gets clean: its clips go at the end, not in the first places.
  await self.fetch('https://usher.ttvnw.net/api/v2/channel/hls/somechannel.m3u8?sig=orig&token=t&allow_source=true');
  copy = list(905, sp(5), sp(6), sp(7), sp(8));
  main = list(0, ADTAG, ...[1, 2, 3, 4, 5, 6, 7, 8].map(ad));
  out.late = await ask();
  main = '';
  backupHasAds = true;
  out.withAds = await (await self.fetch(W + 'orig1080.m3u8')).text();
  stage = 'ads';
  let t0 = Date.now();
  out.onlyAds = await (await self.fetch(W + 'orig1080.m3u8')).text();
  out.onlyAdsMs = Date.now() - t0;
  stage = 'resuming';
  out.oneClip = await (await self.fetch(W + 'orig1080.m3u8')).text();
  stage = 'back';
  main = head + live(1) + live(2) + ADTAG + ad(3);
  out.starting = await ask();
  main = head + live(1) + live(2);
  out.afterAd = await ask();
  main = '';
  out.other = (await (await self.fetch('https://example.com/x.m3u8')).status);
  out.told = told.slice();
  backupHasAds = false;
  copy = list(1, sp(1), sp(2), sp(3), sp(4));
  stop();
  out.afterStop = await (await self.fetch(W + 'orig1080.m3u8')).text();
  console.log(JSON.stringify(out));
})().catch((e) => { console.log(JSON.stringify({error: String(e && e.stack || e)})); });
"""

NODE = shutil.which('node')
if not NODE:
    print('SKIP  node is not installed')
    sys.exit(0)
path = os.path.join(tempfile.mkdtemp(prefix='lite-twitch-'), 'harness.js')
with open(path, 'w', encoding='utf-8') as f:
    f.write(HARNESS.replace('(WORKER)', twitch._WORKER_JS.strip()).replace('CLIENT_ID_VALUE', json.dumps(twitch.CLIENT_ID)))
r = subprocess.run([NODE, path], capture_output=True, text=True, timeout=60)
try:
    out = json.loads(r.stdout.strip().splitlines()[-1])
except (ValueError, IndexError):
    out = {'error': r.stdout + r.stderr}
check('the worker code runs', 'error' not in out, out.get('error', '')[:600])
if 'error' not in out:
    check('a playlist without ads passes through untouched', out['clean'].count(',live') == 2 and 'Amazon' not in out['clean'])
    check('the spare copy is opened before any break, as the embedded player, at the same quality',
          any('sig=sig-embed' in u for u in out['early']) and any(u.endswith('/embed1080.m3u8') for u in out['early']),
          str(out['early']))

    def shape(text):  # clip names in order, | for a new section, + for a clip announced ahead
        marks = []
        for line in text.splitlines():
            if line == '#EXT-X-DISCONTINUITY':
                marks.append('|')
            elif line.startswith('#EXT-X-TWITCH-PREFETCH:'):
                marks.append('+' + line.rsplit('/', 1)[1][:-3])
            elif line.startswith('https'):
                marks.append(line.rsplit('/', 1)[1][:-3])
        return ' '.join(marks), text.split('SEQUENCE:')[1].split()[0]

    def same(name, key, clips, number):
        check(name, shape(out[key]) == (clips, number), str(shape(out[key])))

    same('a break starts: the spare goes on where the stream stopped, under the next clip number', 'start',
         'live1 live2 live3 | spare4 +spare5', '100')
    check('... with the copy that was already open', not any('gql' in u or 'usher' in u for u in out['startRequests']),
          str(out['startRequests']))
    same('the break goes on, each clip keeping its place', 'middle', 'live3 | spare4 spare5 spare6 +spare7', '102')
    same('a spare that is a clip behind: the list just ends sooner', 'behind', 'spare4 spare5 spare6', '103')
    check('a second player on the page never changes what the first one gets',
          out['behind2'] == out['behind'] and '#EXT-X-MEDIA-SEQUENCE:103' not in out['second'], out['behind2'] + out['second'])
    check('the stream is back but the spare lacks a clip: nothing is skipped, the player just waits for it',
          'live8' not in out['gap'] and '/spare6' in out['gap'], out['gap'])
    same('the stream is back: it follows the spare as a new section, with its own next clip',
         'over', 'spare5 spare6 spare7 | live8 +live9', '104')
    check('a spare that ran out is never an empty list', '.ts' in out['ranOut'], out['ranOut'])
    check('... and a new one is opened', any('gql' in u for u in out['reopenedRequests'])
          and '.ts' in out['reopened'], str(out['reopenedRequests']))
    same('a spare that gets clean late fills the newest places', 'late', '| spare5 spare6 spare7 spare8', '4')
    check('no ad clip, announced or not, gets through in any of these', not any(
        x in out[k] for k in ('start', 'middle', 'behind', 'second', 'gap', 'over', 'ranOut', 'reopened', 'late')
        for x in ('/ad', 'Amazon', 'stitched')))
    wa = out['withAds']
    check('when every copy has ads, the ad clips are cut out and the stream clips stay',
          not any(x in wa for x in ('ad1.ts', 'ad2.ts', 'ad3.ts', 'stitched', 'Amazon')) and wa.count(',live') == 3, wa)
    check('... the clip number moves on past the two ads, marked as a new section',
          '#EXT-X-MEDIA-SEQUENCE:102' in wa and wa.count('#EXT-X-DISCONTINUITY') == 1, wa)
    check('only ads on offer: the player gets its last list again, never an empty one (it would stop for good)',
          out['onlyAds'] == wa, out['onlyAds'])
    check('... after a pause, so it does not ask 50 times a second', out['onlyAdsMs'] >= 900, str(out['onlyAdsMs']))
    check('a single stream clip after the ads is not enough to start again (it ran dry and froze)',
          out['oneClip'] == wa, out['oneClip'])
    check('as a break starts, the stream clips before it still play, numbers unchanged',
          out['starting'].count(',live') == 2 and 'ad3.ts' not in out['starting']
          and '#EXT-X-MEDIA-SEQUENCE:100' in out['starting'], out['starting'])
    check('the page hears about the break once, how it was handled, and its end',
          [t for t in out['told'] if t not in ('wait', 'swap')][-2:] == ['cut', 'end'] and out['told'][:2] == ['ad', 'swap'] and out['told'].count('ad') == 3, str(out['told']))
    check('... and that Lite is waiting, each time there are only ads to offer (the page shows a message)',
          out['told'][-4:] == ['cut', 'wait', 'wait', 'end'], str(out['told']))
    check('after the page says stop (a video error), the ad is cut even though a clean copy exists',
          'ad1.ts' not in out['afterStop'] and 'live3.ts' in out['afterStop'] and 'live7.ts' not in out['afterStop'], out['afterStop'])
    check('other sites\' playlists are left alone', out['other'] == 404)

# A 1080p60 stream whose only ad-free copy is 1080p30: another rendition mid-stream is what
# the decoder could not take (Error #3000 / #4000), so the ad is cut instead.
path2 = os.path.join(os.path.dirname(path), 'harness_fps.js')
with open(path2, 'w', encoding='utf-8') as f:
    f.write(HARNESS.replace("backupFps = '60.000'", "backupFps = '30.000'")
            .replace('(WORKER)', twitch._WORKER_JS.strip()).replace('CLIENT_ID_VALUE', json.dumps(twitch.CLIENT_ID)))
r = subprocess.run([NODE, path2], capture_output=True, text=True, timeout=60)
try:
    out2 = json.loads(r.stdout.strip().splitlines()[-1])
except (ValueError, IndexError):
    out2 = {'error': r.stdout + r.stderr}
check('a backup at another frame rate is not swapped in - the ad is cut',
      'error' not in out2 and 'live3.ts' in out2['start'] and not any('spare' in out2[k] for k in ('start', 'middle', 'over', 'late')),
      str(out2)[:600])

# The page's fetch: the stream is asked for without the device id, anything else is left alone.
FETCH = r"""
(async () => {
  const calls = [], out = {};
  let refuse = false;
  const real = async (input, init) => {
    const h = new Headers((init || {}).headers), bare = !h.get('device-id') && !h.get('x-device-id');
    calls.push({url: String((input && input.url) || input), bare, auth: h.get('authorization'), body: (init || {}).body});
    if (refuse && bare) { if (refuse === 'down') throw new TypeError('offline'); return new Response('{"errors":[{"message":"no"}]}', {status: refuse}); }
    return new Response('{"data":{"streamPlaybackAccessToken":{"value":"v","signature":"s"}}}');
  };
  const f = (FETCH_JS)(real);
  const body = '{"operationName":"PlaybackAccessToken"}';
  const ask = async (url, init) => { calls.length = 0; const r = await f(url, init); return {calls: calls.slice(), text: await r.text()}; };
  const token = (name) => ask('https://gql.twitch.tv/gql', {method: 'POST', body, headers: {[name]: 'abc', Authorization: 'OAuth me'}});
  out.first = await token('Device-ID');
  out.later = await token('X-Device-Id');
  out.other = await ask('https://gql.twitch.tv/gql', {method: 'POST', body: '{"operationName":"ChatList"}', headers: {'Device-ID': 'abc'}});
  out.site = await ask('https://example.com/gql', {method: 'POST', body, headers: {'Device-ID': 'abc'}});
  out.plain = await ask('/relative');
  refuse = 403; out.refused = await token('Device-ID');
  refuse = 200; out.empty = await token('Device-ID');
  refuse = 'down'; out.down = await token('Device-ID').catch((e) => ({error: String(e)}));
  console.log(JSON.stringify(out));
})().catch((e) => { console.log(JSON.stringify({error: String(e && e.stack || e)})); });
"""
path3 = os.path.join(os.path.dirname(path), 'fetch.js')
with open(path3, 'w', encoding='utf-8') as f:
    f.write(FETCH.replace('(FETCH_JS)', twitch._FETCH_JS.strip()))
r = subprocess.run([NODE, path3], capture_output=True, text=True, timeout=60)
try:
    out3 = json.loads(r.stdout.strip().splitlines()[-1])
except (ValueError, IndexError):
    out3 = {'error': r.stdout + r.stderr}
check('the wrapped fetch runs', 'error' not in out3, str(out3)[:400])
if 'error' not in out3:
    check('the stream is asked for without the device id, once, with the sign-in kept',
          all(len(out3[k]['calls']) == 1 and out3[k]['calls'][0]['bare'] and out3[k]['calls'][0]['auth'] == 'OAuth me'
              and '"signature"' in out3[k]['text'] for k in ('first', 'later')), str(out3)[:500])
    check('other requests and other sites keep theirs', not out3['other']['calls'][0]['bare']
          and not out3['site']['calls'][0]['bare'] and len(out3['plain']['calls']) == 1, str(out3)[:900])
    check('refused without it (an error, or no token): asked again with it',
          all([c['bare'] for c in out3[k]['calls']] == [True, False] and '"signature"' in out3[k]['text']
              for k in ('refused', 'empty')), str(out3['refused']) + str(out3['empty']))
    check('no connection: the page gets the error as usual', 'offline' in out3['down'].get('error', ''), str(out3['down']))

check('the page script parses and wraps only the Twitch player worker',
      'new Proxy(RealWorker' in twitch.TWITCH_JS and 'amazon-ivs|wasmworker' in twitch.TWITCH_JS)

# Twitch's sign-in check refused Lite ("Your browser is not currently supported") while this
# script and the fingerprinting one each stacked a toString wrapper on the page. Both real
# scripts run here, in either order, against a stand-in for the page's built-ins.
SHARED = r"""
Error.stackTraceLimit = 100;
const vm = require('vm');
const nativeTS = Function.prototype.toString;
const foreignTS = vm.runInNewContext('Function.prototype.toString');  // another realm's, untouched
const depth = (ts) => { try { ts.call({}); } catch (e) { return e.stack.split('\n').length; } return -1; };
const base = depth(nativeTS);
const put = (name, value) => {
  try { Object.defineProperty(globalThis, name, {value, configurable: true, writable: true}); } catch (e) { globalThis[name] = value; }
};
class HTMLCanvasElement { getContext() { return null; } toDataURL() { return 'data:,'; } toBlob() {} }
class CanvasRenderingContext2D { getImageData() { return {data: new Uint8ClampedArray(4)}; } }
class Navigator { get hardwareConcurrency() { return 8; } }
put('window', globalThis);
put('location', {hostname: 'www.twitch.tv', href: 'https://www.twitch.tv/login', ancestorOrigins: []});
put('HTMLCanvasElement', HTMLCanvasElement);
put('CanvasRenderingContext2D', CanvasRenderingContext2D);
put('Navigator', Navigator);
put('navigator', new Navigator());
put('document', {createElement: () => new HTMLCanvasElement(), querySelector: () => null, cookie: ''});
put('Worker', function Worker() {});
put('fetch', function fetch() {});
put('BroadcastChannel', class { constructor() {} });
const origFetch = fetch, origWorker = Worker, origToDataURL = HTMLCanvasElement.prototype.toDataURL;
const origCores = Object.getOwnPropertyDescriptor(Navigator.prototype, 'hardwareConcurrency').get;
__SCRIPTS__
const ts = Function.prototype.toString;
const cores = Object.getOwnPropertyDescriptor(Navigator.prototype, 'hardwareConcurrency').get;
let constructible = true;
try { Reflect.construct(String, [], ts); } catch (e) { constructible = false; }
const f = function plain() { return 1; }, g = function other() {};
const wrongKey = ts.call(f, 'not-the-key', g);
console.log(JSON.stringify({
  layers: depth(ts) - base,
  worker: String(window.Worker) === nativeTS.call(origWorker) && window.Worker !== origWorker,
  fetch: String(window.fetch) === nativeTS.call(origFetch) && window.fetch !== origFetch
    && window.fetch.name === 'fetch' && window.fetch.length === origFetch.length,
  canvas: String(HTMLCanvasElement.prototype.toDataURL) === nativeTS.call(origToDataURL)
    && HTMLCanvasElement.prototype.toDataURL !== origToDataURL,
  cores: String(cores) === nativeTS.call(origCores) && cores !== origCores,
  self: [ts.name, ts.length, constructible, Object.prototype.hasOwnProperty.call(ts, 'prototype'), String(ts)],
  wrongKey: wrongKey === nativeTS.call(f) && String(f) === nativeTS.call(f),
  keyHidden: !foreignTS.call(ts).includes(__KEY__),
}));
"""
fp_js = privacy.fingerprint_js(privacy.new_session_key())
for order, scripts in (('fingerprinting first', (fp_js, twitch.TWITCH_JS)),
                       ('Twitch script first', (twitch.TWITCH_JS, fp_js))):
    path = os.path.join(tempfile.mkdtemp(prefix='lite-twitch-'), 'shared.js')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(SHARED.replace('__KEY__', json.dumps(privacy._DISGUISE_KEY)).replace('__SCRIPTS__', ';\n'.join(scripts)))
    r = subprocess.run([NODE, path], capture_output=True, text=True, timeout=60)
    try:
        got = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        got = {'error': (r.stdout + r.stderr)[-600:]}
    check(f'{order}: both scripts ran', 'error' not in got, got.get('error', ''))
    if 'error' in got:
        continue
    check(f'{order}: one toString wrapper on the page, not two', got['layers'] == 1, str(got['layers']))
    check(f'{order}: the wrapped Worker, fetch, canvas export and core count all print as the originals',
          got['worker'] and got['fetch'] and got['canvas'] and got['cores'], str(got))
    check(f'{order}: toString itself looks native (name, length, not a constructor)',
          got['self'] == ['toString', 0, False, False, 'function toString() { [native code] }'], str(got['self']))
    check(f'{order}: registering needs the session key, which the wrapper does not show',
          got['wrongKey'] and got['keyHidden'], str(got))
check('fingerprinting protection stays off on Twitch (its sign-in check refuses it) and on elsewhere',
      not privacy.farbles('www.twitch.tv') and not privacy.farbles('twitch.tv') and not privacy.farbles('passport.twitch.tv')
      and privacy.farbles('www.example.com') and privacy.farbles('nottwitch.tv') and privacy.farbles('twitch.tv.evil.example'))
check('it only runs on twitch.tv',twitch.applies('www.twitch.tv') and twitch.applies('player.twitch.tv')
      and not twitch.applies('nottwitch.tv') and not twitch.applies('twitch.tv.evil.example'))
f = filters.Filters.__new__(filters.Filters)  # just the scriptlet part, no engine needed
f._add, f._except, f._names, f._code, f._scripts = {}, {}, {}, [], {}
check('twitch.tv gets the fix as a site script (and it counts as a fix)',
      twitch.TWITCH_JS in f.scriptlet_script('www.twitch.tv') and f.fixes('www.twitch.tv') == 1
      and f.scriptlet_script('www.example.com') == '')

print(f'\n{failures} failure(s)')
sys.exit(1 if failures else 0)
