"""Windows WebView2 integration check. Run with python scratch/test_chrome_profile.py.

Three isolated Lite sessions, a synthetic Chrome installation and a loopback
page. No installed extensions are read and no real profiles are modified.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class TestPage(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>fixture</title><p>Test tab</p>")

    def log_message(self, *args):
        pass


def exercise(app, stage, url):
    # Yield between WebView2 calls to let the STA process callbacks.
    def wait_for(predicate, description):
        deadline = time.monotonic() + 12
        while not predicate():
            assert time.monotonic() < deadline, (description, app.ext_note)
            yield

    def script(code):
        tab = app.current
        yield from wait_for(lambda: tab.webview.CoreWebView2 is not None, 'WebView2 startup')
        task = tab.webview.CoreWebView2.ExecuteScriptAsync(code)
        yield from wait_for(lambda: task.IsCompleted, 'script')
        return json.loads(str(task.Result))

    def click(selector):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if (yield from script(f'(() => {{const b=document.querySelector({json.dumps(selector)});'
                                  'if (!b || b.disabled) return false; b.click(); return true;})()')):
                return
            yield
        raise AssertionError((selector, app.ext_note))

    def page(enabled, private=False):
        app.new_tab(url, private=private)
        yield from wait_for(lambda: app.current.title == 'fixture' and not app.current.loading, 'fixture')
        assert (yield from script('document.body.dataset.liteTest === "yes"')) is enabled, (enabled, private)

    def state(wanted):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            task = app._profile().GetBrowserExtensionsAsync()
            yield from wait_for(lambda: task.IsCompleted, 'list extensions')
            enabled = [bool(ext.IsEnabled) for ext in task.Result if str(ext.Name) == 'Test marker']
            if enabled == wanted:
                return
            yield
        raise AssertionError((wanted, enabled, app.ext_note))

    yield from wait_for(lambda: app.chrome.CoreWebView2 and app.current.title == 'New tab', 'Lite startup')
    assert app.engine.extensions, 'WebView2 extension support unavailable'
    if stage == 'add':
        assert not app._chrome_on() and app._chrome_data() == [] and app.chrome_found is None
        yield from state([])
        yield from page(False)
        app.show_settings('extensions')
        yield from click('[data-k=chrome_extensions]')
        yield from wait_for(lambda: app.chrome_found, 'Chrome scan')
        assert len(app.chrome_found) == 2
        # Simulate finishing a background copy after the owner switched off.
        generation = app._chrome_generation
        sample = next(f for f in app.chrome_found if f['name'] == 'Test marker')
        copied = app.extensions.copy_chrome(sample)
        app.set_chrome_extensions(False)
        app._load_chrome_copies([copied], [], generation)
        assert not Path(copied['folder']).exists() and not app.extensions.items
        yield from state([])
        print('PASS late import discarded after opt-out', flush=True)
        app.set_chrome_extensions(True)
        yield from wait_for(lambda: app.chrome_found, 'second scan')
        yield from click('[data-ckey$="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"] button')
        yield from wait_for(lambda: "Couldn't add Broken marker" in app.ext_note, 'failed load note')
        assert not app.extensions.items
        yield from wait_for(lambda: app.current.title == 'Settings', 'settings after failure')
        for _ in range(25):
            if (yield from script("document.querySelector('#ext-note')?.textContent.includes('Broken marker')")):
                break
            yield
        else:
            raise AssertionError('no visible error after WebView2 rejected the extension')
        print('PASS invalid content script rejected by WebView2 with a visible error', flush=True)
        yield from click('[data-ckey$="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"] button')
        yield from wait_for(lambda: len(app.extensions.items) == 1, 'install')
        yield from state([True])
        yield from page(True)
        yield from page(True)
        yield from page(False, private=True)
        print('PASS default off, Settings picker, two normal tabs and private tab', flush=True)
    elif stage == 'pause':
        assert app._chrome_on()
        yield from state([True])
        yield from page(True)
        app.show_settings('extensions')
        yield from click('[data-k=chrome_extensions]')
        yield from wait_for(lambda: not app._chrome_on(), 'opt out')
        yield from state([False])
        yield from page(False)
        print('PASS restored selection, opt-out and new tab without extension', flush=True)
    else:
        assert not app._chrome_on() and app.chrome_found is None
        yield from state([False])
        yield from page(False)
        app.set_chrome_extensions(True)
        yield from state([True])
        ext_id, = app.extensions.items
        app.toggle_extension(ext_id, False)
        yield from wait_for(lambda: not app.extensions.items[ext_id]['enabled'], 'individual toggle')
        app.set_chrome_extensions(False)
        app.set_chrome_extensions(True)
        yield from state([False])
        yield from page(False)
        app.remove_extension(ext_id)
        yield from wait_for(lambda: not app.extensions.items, 'remove')
        print('PASS restored opt-out, per-extension preference, removal', flush=True)


def session(root, stage, url):
    from browser import app as lite
    from browser.webview2 import ApartmentState, Thread, ThreadStart, WinForms
    os.environ['LOCALAPPDATA'] = str(root / 'test-chrome')
    lite.DATA_DIR = str(root / 'test-lite')
    lite.App._load_filters = lite.App._check_updates = lambda self: None
    passed = []

    def run():
        try:
            app = lite.App([], restore=False)
            app.form.ShowInTaskbar = False
            app.form.Opacity = 0
            sequence = exercise(app, stage, url)
            timer = WinForms.Timer()
            timer.Interval = 100

            def tick(*_):
                try:
                    next(sequence)
                    return
                except StopIteration:
                    passed.append(True)
                except Exception:
                    traceback.print_exc()
                timer.Stop()
                app.form.Close()

            timer.Tick += tick
            timer.Start()
            app.run()
        except Exception:
            traceback.print_exc()

    WinForms.Application.EnableVisualStyles()
    thread = Thread(ThreadStart(run))
    thread.SetApartmentState(ApartmentState.STA)
    thread.Start()
    while thread.IsAlive:
        thread.Join(200)
    assert passed, stage


def main():
    with tempfile.TemporaryDirectory(prefix='lite-ext-', ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp) / 'test-chrome/Google/Chrome/User Data/Default/Extensions' / ('a' * 32) / '1.0_0'
        (folder / '_metadata').mkdir(parents=True)
        manifest = {'manifest_version': 3, 'name': 'Test marker', 'version': '1.0',
                    'content_scripts': [{'matches': ['http://127.0.0.1/*'], 'js': ['mark.js'],
                                         'run_at': 'document_end'}]}
        (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        (folder / 'mark.js').write_text('document.body.dataset.liteTest = "yes";', encoding='utf-8')
        bad = folder.parents[1] / ('b' * 32) / '1.0_0'
        bad.mkdir(parents=True)
        # Same manifest, but the content script file is deliberately missing.
        (bad / 'manifest.json').write_text(json.dumps(dict(manifest, name='Broken marker')), encoding='utf-8')
        with HTTPServer(('127.0.0.1', 0), TestPage) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for stage in ('add', 'pause', 'resume'):
                    subprocess.run([sys.executable, '-B', __file__, tmp, stage,
                                    'http://127.0.0.1:%d/' % server.server_port], check=True, timeout=60)
            finally:
                server.shutdown()


if __name__ == '__main__':
    if sys.platform != 'win32':
        print('SKIP  Windows WebView2 required')
    elif len(sys.argv) == 4:
        session(Path(sys.argv[1]), *sys.argv[2:])
    else:
        main()
