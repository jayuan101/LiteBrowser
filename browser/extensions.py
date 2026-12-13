"""Chrome extensions - FrankerFaceZ, BetterTTV, Dark Reader... - from the Chrome Web Store.

Lite fetches an extension's .crx from Google's update service, the same place Chrome gets
it, and checks the developer's signature first: the archive must be signed with the key
the extension's ID is made from, so what gets installed is that extension and nothing
else. It is unpacked into the profile, one folder per version (WebView2 drops an
extension whose files change), and handed to WebView2, which runs it in every normal tab -
not in private tabs. WebView2 draws no toolbar buttons for extensions, so an extension's
pop-up and options page open as tabs. Once a day Lite asks for newer versions.

Opt-in, the extensions already installed in Google Chrome on this PC can be used too:
find_chrome_extensions() lists them (read-only) and copy_chrome() copies the ones picked.

This module is plain Python (download, verify, unpack, remember); app.py does the WebView2 part.
"""
import base64
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import struct
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

UPDATE_SERVICE = 'https://clients2.google.com/service/update2/crx'
ID = re.compile(r'(?<![a-p])[a-p]{32}(?![a-p])')
MAX_CRX = 64 * 1024 * 1024
DAY = 24 * 3600
_SHA256_DIGEST_INFO = bytes.fromhex('3031300d060960864801650304020105000420')  # PKCS#1 v1.5, SHA-256
_RSA_OID = bytes.fromhex('2a864886f70d010101')


def parse_id(text: str) -> str:
    """The extension ID in a Chrome Web Store link, or a bare ID; '' when there is none."""
    found = ID.findall((text or '').strip().lower())
    return found[-1] if found else ''  # .../detail/<name>/<id>: the ID comes last


def id_of_key(public_key: bytes) -> str:
    """Chrome's extension ID: the first 128 bits of SHA-256 of the key, written with the letters a-p."""
    return ''.join(chr(ord('a') + int(c, 16)) for c in hashlib.sha256(public_key).hexdigest()[:32])


def _version(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r'\d+', v or '')[:4]) or (0,)


# ---- the .crx file: CRX3 = "Cr24", version 3, a protobuf header, then the zip -------------
def _varint(buf: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if i >= len(buf) or shift > 63:
            raise ValueError('damaged extension header')
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        if b < 0x80:
            return value, i
        shift += 7


def _fields(buf: bytes):
    """The length-delimited fields of a protobuf message: (field number, bytes)."""
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            _, i = _varint(buf, i)
        elif wire == 1:
            i += 8
        elif wire == 5:
            i += 4
        elif wire == 2:
            n, i = _varint(buf, i)
            if i + n > len(buf):
                raise ValueError('damaged extension header')
            yield field, buf[i:i + n]
            i += n
        else:
            raise ValueError('damaged extension header')


def _der(buf: bytes, i: int) -> tuple[int, bytes, int]:
    if i + 2 > len(buf):
        raise ValueError('damaged key')
    tag, length, i = buf[i], buf[i + 1], i + 2
    if length & 0x80:
        n = length & 0x7F
        length, i = int.from_bytes(buf[i:i + n], 'big'), i + n
    if i + length > len(buf):
        raise ValueError('damaged key')
    return tag, buf[i:i + length], i + length


def _rsa_key(spki: bytes) -> tuple[int, int]:
    """(n, e) of a DER SubjectPublicKeyInfo RSA key."""
    tag, info, _ = _der(spki, 0)
    tag_a, algorithm, j = _der(info, 0)
    if tag != 0x30 or tag_a != 0x30 or _RSA_OID not in algorithm:
        raise ValueError('not an RSA key')
    tag, bits, _ = _der(info, j)
    tag_k, key, _ = _der(bits[1:], 0)  # the BIT STRING's first byte counts unused bits
    tag_n, n, k = _der(key, 0)
    tag_e, e, _ = _der(key, k)
    if (tag, tag_k, tag_n, tag_e) != (0x03, 0x30, 0x02, 0x02):
        raise ValueError('not an RSA key')
    return int.from_bytes(n, 'big'), int.from_bytes(e, 'big')


def _rsa_verified(spki: bytes, signature: bytes, data: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256, the signature Chrome checks on a .crx."""
    try:
        n, e = _rsa_key(spki)
    except ValueError:
        return False
    k = (n.bit_length() + 7) // 8
    if len(signature) != k or n < 2 ** 1023:
        return False
    em = pow(int.from_bytes(signature, 'big'), e, n).to_bytes(k, 'big')
    digest = _SHA256_DIGEST_INFO + hashlib.sha256(data).digest()
    return hmac.compare_digest(em, b'\x00\x01' + b'\xff' * (k - len(digest) - 3) + b'\x00' + digest)


def open_crx(data: bytes, expected_id: str) -> tuple[bytes, bytes]:
    """(the zip, the developer's public key) of a .crx whose signature checks out for expected_id."""
    if len(data) < 12 or data[:4] != b'Cr24':
        raise ValueError('the download is not a Chrome extension')
    version, size = struct.unpack('<II', data[4:12])
    if version != 3:
        raise ValueError(f'unsupported extension format (CRX{version})')
    header, archive = data[12:12 + size], data[12 + size:]
    proofs, signed = [], b''
    for field, value in _fields(header):
        if field == 2:  # sha256_with_rsa: the developer's key and signature
            proofs.append(dict(_fields(value)))
        elif field == 10000:  # signed_header_data: SignedData {crx_id}
            signed = value
    crx_id = dict(_fields(signed)).get(1, b'')
    ext_id = ''.join(chr(ord('a') + (b >> 4)) + chr(ord('a') + (b & 15)) for b in crx_id)
    if len(crx_id) != 16 or ext_id != expected_id:
        raise ValueError('the download is not the extension that was asked for')
    signing = b'CRX3 SignedData\x00' + struct.pack('<I', len(signed)) + signed + archive
    for proof in proofs:
        key, signature = proof.get(1, b''), proof.get(2, b'')
        if id_of_key(key) == ext_id and _rsa_verified(key, signature, signing):
            return archive, key
    raise ValueError("the extension's signature does not check out")


# ---- the unpacked extension ------------------------------------------------------------
def _read_manifest(folder: str) -> dict:
    with open(os.path.join(folder, 'manifest.json'), encoding='utf-8-sig') as f:
        manifest = json.load(f)
    if not isinstance(manifest, dict):
        raise ValueError('the extension has no manifest')
    return manifest


def describe(folder: str, manifest: dict) -> dict:
    """Name, version, pop-up and options page, as the settings page shows them."""
    name = str(manifest.get('name') or 'Extension')
    m = re.fullmatch(r'__MSG_(\w+)__', name)
    if m:  # a localized name: look it up in the extension's own messages
        for locale in (manifest.get('default_locale'), 'en', 'en_US'):
            if not isinstance(locale, str) or not re.fullmatch(r'[a-zA-Z0-9_@-]+', locale):
                continue
            try:
                with open(os.path.join(folder, '_locales', str(locale), 'messages.json'), encoding='utf-8-sig') as f:
                    messages = {k.lower(): v for k, v in json.load(f).items()}
                name = str(messages[m.group(1).lower()]['message'])
                break
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
    action = manifest.get('action') or manifest.get('browser_action') or manifest.get('page_action') or {}
    options = (manifest.get('options_ui') or {}).get('page') if isinstance(manifest.get('options_ui'), dict) else None
    return {'name': name[:80], 'version': str(manifest.get('version') or ''),
            'popup': str(action.get('default_popup') or '') if isinstance(action, dict) else '',
            'options': str(options or manifest.get('options_page') or '')}


def unpack(archive: bytes, folder: str, key: bytes | None = None) -> dict:
    """Extract the zip into `folder` (a new one) and return describe(); with the store's key in the
    manifest, WebView2 gives the extension its Chrome Web Store ID."""
    part = folder + '.part'
    shutil.rmtree(part, ignore_errors=True)
    root = os.path.realpath(part)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        for info in z.infolist():
            target = os.path.realpath(os.path.join(root, info.filename))
            if os.path.commonpath([root, target]) != root:
                raise ValueError('the extension tries to write outside its folder')
        z.extractall(part)
    try:
        manifest = _read_manifest(part)
        if key:
            manifest['key'] = base64.b64encode(key).decode('ascii')
            with open(os.path.join(part, 'manifest.json'), 'w', encoding='utf-8') as f:
                json.dump(manifest, f, ensure_ascii=False, indent=1)
        info = describe(part, manifest)
        shutil.rmtree(folder, ignore_errors=True)
        os.replace(part, folder)
    except Exception:
        shutil.rmtree(part, ignore_errors=True)
        raise
    return info


# ---- Google's update service -----------------------------------------------------------
def _get(url: str, timeout: float, limit: int) -> tuple[int, bytes]:
    with urllib.request.urlopen(urllib.request.Request(url), timeout=timeout) as r:
        data = r.read(limit + 1)
        if len(data) > limit:
            raise ValueError('the extension is too large')
        return r.status, data


def download(ext_id: str, browser_version: str, timeout: float = 60.0) -> bytes:
    url = (f'{UPDATE_SERVICE}?response=redirect&prodversion={browser_version}&acceptformat=crx2,crx3'
           f'&x=id%3D{ext_id}%26installsource%3Dondemand%26uc')
    status, data = _get(url, timeout, MAX_CRX)
    if status == 204 or not data:
        raise ValueError('the Chrome Web Store has no extension with that ID (or not for this browser)')
    return data


def latest_version(ext_id: str, current: str, browser_version: str, timeout: float = 20.0) -> str:
    """The newer version the store has, or '' when `current` is the newest."""
    url = (f'{UPDATE_SERVICE}?response=updatecheck&prodversion={browser_version}&acceptformat=crx2,crx3'
           f'&x=id%3D{ext_id}%26v%3D{current}%26uc')
    _, data = _get(url, timeout, 1 << 20)
    m = re.search(r'<updatecheck\b[^>]*>', data.decode('utf-8', 'replace'))
    tag = m.group(0) if m else ''
    v = re.search(r'\bversion="([^"]+)"', tag)
    ok = re.search(r'\bstatus="ok"', tag)
    return v.group(1) if ok and v and _version(v.group(1)) > _version(current) else ''


def explain(error: BaseException) -> str:
    """A short, plain reason for the settings page."""
    if isinstance(error, urllib.error.HTTPError):
        if error.code == 404:
            return 'the Chrome Web Store has no extension with that ID'
        return f'the Chrome Web Store answered with error {error.code}'
    if isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return 'no connection to the Chrome Web Store'
    if isinstance(error, zipfile.BadZipFile):
        return 'the download was damaged'
    if isinstance(error, json.JSONDecodeError):
        return "its manifest.json can't be read"
    if isinstance(error, FileNotFoundError):
        return 'there is no manifest.json in it' if 'manifest' in str(error) else (error.strerror or str(error))
    if isinstance(error, ValueError):
        return str(error)
    if isinstance(error, OSError):
        return error.strerror or str(error)
    return str(error) or type(error).__name__


# ---- extensions already installed in Google Chrome on this PC ---------------------------
# Chrome keeps each one unpacked at <User Data>\<profile>\Extensions\<id>\<version>_0, with the
# Web Store key in its manifest, so a copy keeps the extension's store ID in Lite too. Lite only
# reads from there (opt-in: the "Use extensions installed in Chrome" setting) and copies what the
# user picks; Chrome's own files are never changed. Chrome updates a folder by adding a new
# version beside it, which Lite picks up in its daily check.
CHROME_ROOTS = [  # label, User Data folder under %LOCALAPPDATA%
    ('Chrome', os.path.join('Google', 'Chrome', 'User Data')),
    ('Chrome Beta', os.path.join('Google', 'Chrome Beta', 'User Data')),
    ('Chrome Dev', os.path.join('Google', 'Chrome Dev', 'User Data')),
    ('Chrome Canary', os.path.join('Google', 'Chrome SxS', 'User Data')),
]


def unsupported_reason(manifest: dict, browser_version: str = '', chrome_id: str = '') -> str:
    """Why WebView2 cannot run this, in plain words; '' when it should load."""
    if 'theme' in manifest:
        return 'it is a Chrome theme, and Lite has its own look'
    if 'app' in manifest:
        return 'it is a Chrome app, not an extension'
    mv = manifest.get('manifest_version')
    if mv not in (2, 3):
        return f'it uses manifest version {mv}, which WebView2 does not load'
    if not isinstance(manifest.get('name'), str) or not manifest['name'].strip():
        return 'manifest.json has no extension name'
    if not re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,5}){0,3}', str(manifest.get('version') or '')):
        return 'manifest.json has an invalid extension version'
    # WebView2 replaces an existing extension with the same key. Never let a
    # manifest claim a different installed extension's ID.
    if chrome_id and 'key' in manifest:
        try:
            public_key = base64.b64decode(''.join(manifest['key'].split()), validate=True)
        except (AttributeError, ValueError, TypeError):
            return 'the extension key in manifest.json is invalid'
        if id_of_key(public_key) != chrome_id:
            return 'the extension key does not match its Chrome ID'
    wanted = str(manifest.get('minimum_chrome_version') or '')
    if wanted and not re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,5}){0,3}', wanted):
        return 'manifest.json has an invalid minimum Chrome version'
    if wanted and browser_version and _version(wanted) > _version(browser_version):
        return f'it needs Chrome {wanted} or newer (this WebView2 is {browser_version.split(".")[0]})'
    return ''


def _profile_names(user_data: str) -> dict[str, str]:
    """Profile folder -> the name Chrome shows for it ('Default' -> 'Jay')."""
    try:
        with open(os.path.join(user_data, 'Local State'), encoding='utf-8') as f:
            cache = json.load(f).get('profile', {}).get('info_cache', {})
        return {k: str(v.get('name') or k) for k, v in cache.items() if isinstance(v, dict)}
    except (OSError, ValueError, AttributeError):
        return {}


def _linked(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _newest_version_folder(ext_dir: str) -> str:
    """The newest <version>_N folder Chrome keeps for one extension; '' when there is none."""
    best, best_v = '', None
    try:
        names = os.listdir(ext_dir)
    except OSError:
        return ''
    for name in names:
        match = re.fullmatch(r'([0-9]{1,5}(?:\.[0-9]{1,5}){0,3})(?:_([0-9]+))?', name)
        if not match:
            continue
        folder = os.path.join(ext_dir, name)
        manifest = os.path.join(folder, 'manifest.json')
        if _linked(folder) or _linked(manifest) or not os.path.isfile(manifest):
            continue
        v = (_version(match[1]), int(match[2] or 0))
        if best_v is None or v > best_v:
            best, best_v = folder, v
    return best


def find_chrome_extensions(local_appdata: str | None = None, browser_version: str = '') -> list[dict]:
    """Every extension installed in Chrome on this PC, newest version only, one per profile:
    {'key', 'id', 'name', 'version', 'folder', 'browser', 'profile', 'problem'}."""
    base = local_appdata if local_appdata is not None else os.environ.get('LOCALAPPDATA', '')
    out = []
    if not base:
        return out
    for label, root_name in CHROME_ROOTS:
        user_data = os.path.join(base, root_name)
        if not os.path.isdir(user_data) or _linked(user_data):
            continue
        names = _profile_names(user_data)
        for profile in sorted(os.listdir(user_data)):
            ext_root = os.path.join(user_data, profile, 'Extensions')
            if (_linked(os.path.join(user_data, profile)) or _linked(ext_root)
                    or not os.path.isdir(ext_root)):
                continue
            for ext_id in sorted(os.listdir(ext_root)):
                if not ID.fullmatch(ext_id) or _linked(os.path.join(ext_root, ext_id)):
                    continue
                folder = _newest_version_folder(os.path.join(ext_root, ext_id))
                if not folder:
                    continue
                try:
                    manifest = _read_manifest(folder)
                    info = describe(folder, manifest)
                    problem = unsupported_reason(manifest, browser_version, ext_id)
                except (OSError, ValueError) as e:
                    info, problem = {'name': ext_id, 'version': ''}, explain(e)
                out.append({'key': f'{label}/{profile}/{ext_id}', 'id': ext_id, 'name': info['name'],
                            'version': info['version'], 'folder': folder, 'browser': label,
                            'profile': names.get(profile, profile), 'problem': problem})
    return out


def _chrome_ignore(top: str):
    """For copytree: leave out Chrome's own bookkeeping in an installed extension. Top-level names
    starting with '_' are reserved (only _locales is the extension's), and WebView2 refuses to
    load a folder with Chrome's _metadata in it."""
    top = os.path.realpath(top)

    def ignore(src: str, names: list[str]) -> list[str]:
        skipped = [n for n in names if n.startswith('_') and n != '_locales'] if os.path.realpath(src) == top else []
        if any(_linked(os.path.join(src, n)) for n in names if n not in skipped):
            raise ValueError('the extension contains a linked file or folder')
        return skipped
    return ignore


class Extensions:
    """What Lite installed: extensions.json plus one folder per extension version under `folder`."""

    def __init__(self, folder: str):
        self.folder = folder
        self.path = os.path.join(folder, 'extensions.json')
        self.items: dict[str, dict] = {}  # WebView2's extension ID -> entry
        self.checked = 0.0  # the last update check
        # Folders to delete at the next start, before WebView2 runs: a removed extension (WebView2
        # drops one whose files are gone) and the version an update replaced. Lite never calls
        # WebView2's RemoveAsync - after it, the WebView2 browser process outlives Lite (measured).
        self.trash: list[str] = []
        try:
            with open(self.path, encoding='utf-8') as f:
                data = json.load(f)
            items = data.get('items', {})
            self.items = {k: v for k, v in items.items() if isinstance(v, dict) and isinstance(v.get('folder'), str)}
            self.checked = float(data.get('checked', 0))
            self.trash = [t for t in data.get('trash', []) if isinstance(t, str)]
        except (OSError, ValueError, AttributeError, TypeError):
            pass

    def save(self) -> None:
        os.makedirs(self.folder, exist_ok=True)
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'items': self.items, 'checked': self.checked, 'trash': self.trash}, f, indent=1)
        os.replace(tmp, self.path)

    def throw_away(self, folder: str) -> None:
        """Delete this folder at the next start (WebView2 may still be running it now)."""
        if folder not in self.trash and not any(e.get('folder') == folder for e in self.items.values()):
            self.trash.append(folder)
            self.save()

    def keep(self, folder: str) -> None:
        """A folder that is in use again (the same version added back) must not be deleted."""
        if folder in self.trash:
            self.trash.remove(folder)
            self.save()

    def empty_trash(self) -> None:
        """At start-up, before WebView2 runs."""
        if not self.trash:
            return
        for folder in self.trash:
            self.discard(folder)
        self.trash = [f for f in self.trash if os.path.isdir(f)]  # still locked: try again next time
        self.save()

    def fetch(self, ext_id: str, browser_version: str) -> dict:
        """Worker thread: download, verify and unpack a Web Store extension. The entry is not saved yet."""
        archive, key = open_crx(download(ext_id, browser_version), ext_id)
        staging = os.path.join(self.folder, ext_id, f'new-{int(time.time() * 1000)}')
        info = unpack(archive, staging, key)
        folder = os.path.join(self.folder, ext_id, re.sub(r'[^\w.]', '_', info['version']) or 'unknown')
        if os.path.abspath(folder) != os.path.abspath(staging):
            if os.path.isdir(folder):
                folder = staging  # that version's folder exists (in use, or removed this session): keep this copy beside it
            else:
                os.replace(staging, folder)
        return dict(info, folder=folder, store_id=ext_id, source='store', enabled=True)

    def copy_folder(self, path: str) -> dict:
        """An unpacked extension folder the user picked: copied in, so editing the original does not
        make WebView2 drop it."""
        info = describe(path, _read_manifest(path))
        tag = hashlib.sha256(os.path.abspath(path).lower().encode('utf-8')).hexdigest()[:12]
        folder = os.path.join(self.folder, f'folder-{tag}', f'{re.sub(r"[^\w.]", "_", info["version"])}-{int(time.time())}')
        shutil.copytree(path, folder)
        return dict(info, folder=folder, source='folder', origin=os.path.abspath(path), enabled=True)

    def copy_chrome(self, found: dict, browser_version: str = '') -> dict:
        """One of find_chrome_extensions()'s results, copied in (Chrome updates its folder in place
        of the old one, and WebView2 drops an extension whose files change or vanish)."""
        src, chrome_id = found['folder'], found['id']
        if (not ID.fullmatch(chrome_id) or os.path.basename(os.path.dirname(src)) != chrome_id
                or _linked(src) or _linked(os.path.dirname(src)) or _linked(os.path.join(src, 'manifest.json'))):
            raise ValueError('the Chrome folder changed. Choose Look again')
        manifest = _read_manifest(src)
        problem = unsupported_reason(manifest, browser_version, chrome_id)
        if problem:
            raise ValueError(problem)
        parent = os.path.join(self.folder, f'chrome-{chrome_id}')
        os.makedirs(parent, exist_ok=True)
        folder = tempfile.mkdtemp(prefix=f"{manifest['version']}-", dir=parent)
        try:
            shutil.copytree(src, folder, ignore=_chrome_ignore(src), dirs_exist_ok=True)
            if _read_manifest(folder) != manifest:
                raise ValueError('Chrome updated this extension during the copy. Choose Look again')
            info = describe(folder, manifest)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return dict(info, folder=folder, source='chrome', origin=src, chrome_id=chrome_id,
                    chrome_from=f'{found.get("browser", "Chrome")} - {found.get("profile", "")}'.rstrip(' -'),
                    has_key='key' in manifest, enabled=True)

    def chrome_update(self, entry: dict, browser_version: str = '') -> dict | None:
        """Worker thread: Chrome has a newer version of an extension copied from it -> its copy
        (not saved yet); None when Chrome's is not newer, or is gone."""
        origin = entry.get('origin') or ''
        newest = _newest_version_folder(os.path.dirname(origin)) if origin else ''
        if not newest:
            return None
        try:
            manifest = _read_manifest(newest)
        except (OSError, ValueError):
            return None
        if entry.get('has_key') and not manifest.get('key'):
            raise ValueError('the update has lost its Chrome key')
        if _version(str(manifest.get('version') or '')) <= _version(entry.get('version', '')):
            return None
        found = {'id': entry.get('chrome_id', ''), 'folder': newest}
        new = self.copy_chrome(found, browser_version)
        new['chrome_from'] = entry.get('chrome_from', new['chrome_from'])
        return new

    def chrome_entry(self, chrome_id: str) -> tuple[str, dict] | None:
        """(Lite's ID, entry) of an installed extension that is this Chrome one - copied from Chrome,
        or the same extension added from the Web Store."""
        for ext_id, e in self.items.items():
            if chrome_id in (ext_id, e.get('chrome_id'), e.get('store_id')):
                return ext_id, e
        return None

    def forget(self, ext_id: str) -> dict | None:
        """Drop an entry; its files go at the next start."""
        entry = self.items.pop(ext_id, None)
        if entry:
            self.save()
            self.throw_away(entry['folder'])
        return entry

    def discard(self, folder: str) -> None:
        """Delete an extension version folder - only ever one inside self.folder."""
        root = os.path.realpath(self.folder)
        target = os.path.realpath(folder)
        if target != root and os.path.commonpath([root, target]) == root:
            shutil.rmtree(target, ignore_errors=True)
            parent = os.path.dirname(target)
            if parent != root and os.path.isdir(parent) and not os.listdir(parent):
                os.rmdir(parent)

    def due_for_update_check(self) -> bool:
        return time.time() - self.checked > DAY
