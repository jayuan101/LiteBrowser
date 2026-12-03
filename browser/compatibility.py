"""Open a site in the full Microsoft Edge browser when WebView2 is unsupported."""
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit


def edge_url(url: str) -> str | None:
    """Validate a web URL and restart Google authentication in the full browser."""
    if not url or any(ord(char) < 32 or ord(char) == 127 for char in url):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None:
            return None
    except ValueError:
        return None
    if parsed.hostname == 'accounts.google.com':
        # Embedded OAuth transactions are bound to their original browser.
        # Never copy their authorization parameters into another profile.
        return 'https://accounts.google.com/'
    return url


def open_in_edge(url: str, private: bool = False):
    target = edge_url(url)
    if not target:
        raise ValueError('Only HTTP or HTTPS pages can be opened in Edge.')
    for variable in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'):
        root = os.environ.get(variable)
        if not root:
            continue
        executable = Path(root) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe'
        if executable.is_file():
            args = [str(executable)]
            if private:
                args.append('--inprivate')
            subprocess.Popen([*args, target])
            return
    raise OSError('Microsoft Edge was not found. Install Edge or open the site in Chrome.')
