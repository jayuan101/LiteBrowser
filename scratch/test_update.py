"""Offline checks for an update found while Lite is still starting.

    python scratch/test_update.py

The check can answer before the first tab's WebView2 is ready. Drawing the banner then raised
"'NoneType' object has no attribute 'NavigateToString'", and the download never started.
"""
import os
import sys
from types import SimpleNamespace as Fake

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
from browser.app import App  # noqa: E402
from browser.tab import Tab  # noqa: E402

failures = 0


def check(name, ok, detail=''):
    global failures
    failures += not ok
    print(f'{"PASS" if ok else "FAIL"}  {name}' + ('' if ok else f'\n      {detail}'))


started = []
tab = Fake(builtin=True, url='', pending_url=None, webview=Fake(CoreWebView2=None))
tab.show_new_tab = lambda: Tab.show_new_tab(tab)
app = Fake(tabs=[tab], update_state={'phase': 'idle'}, _start_download=lambda: started.append(1))
app._refresh_update_pages = lambda: App._refresh_update_pages(app)
sys.frozen = True  # only the packaged app updates itself
try:
    App._use_update_banner(app, {'tag': 'v9.9.9'})
    error = ''
except Exception as e:
    error = repr(e)
finally:
    del sys.frozen
check('an update found before the first tab is ready raises nothing', not error, error)
check('... and its download starts', started == [1], str(started))

print(f'\n{failures} failure(s)')
sys.exit(1 if failures else 0)
