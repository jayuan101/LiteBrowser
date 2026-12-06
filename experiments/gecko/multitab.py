import functools
import http.server
import pathlib
import subprocess
import sys
import tempfile
import threading
import time

import psutil
from selenium import webdriver

ROOT = pathlib.Path(__file__).resolve().parents[2]
PAGE = """<title>Lite comparison</title><canvas width=800 height=480></canvas><script>
let ctx=document.querySelector('canvas').getContext('2d'), frames=0, start=performance.now();
function render(t){ctx.clearRect(0,0,800,480);for(let i=0;i<150;i++){ctx.fillRect((i*9+t/5)%800,(i*7)%480,12,12)}frames++;requestAnimationFrame(render)}requestAnimationFrame(render);
</script>"""


def snapshot(pid):
    root = psutil.Process(pid)
    total = 0
    for process in [root, *root.children(recursive=True)]:
        try:
            total += process.memory_info().private
        except psutil.NoSuchProcess:
            pass
    return round(total / 2**20, 1)


if __name__ == "__main__":
    count = int(sys.argv[1])
    with tempfile.TemporaryDirectory() as folder:
        pathlib.Path(folder, "index.html").write_text(PAGE)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=folder)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/?tab="
        wait = 45
        bootstrap = ("import sys, runpy; sys.path.insert(0, '.'); from browser import app; "
                     "original=app.App; urls=sys.argv.pop(1).split(','); "
                     "app.App=lambda initial, **kw: original(urls, **kw); "
                     "runpy.run_path('scratch/drive.py', run_name='__main__')")
        urls = ",".join(url+str(n) for n in range(count))
        command = [sys.executable, "-c", bootstrap, urls, "--data", folder+"/profile", "--wait", str(wait+15), "--step", f"{wait}:report"]
        with subprocess.Popen(command, cwd=ROOT) as lite:
            time.sleep(wait+3)
            print("MEASURE Lite", count, snapshot(lite.pid), "MiB private commit", flush=True)
            if lite.wait(timeout=90):
                raise RuntimeError("Lite driver failed")
        with webdriver.Firefox() as firefox:
            for n in range(count):
                if n:
                    firefox.switch_to.new_window("tab")
                firefox.get(url+str(n))
            time.sleep(15)
            print("MEASURE Firefox", len(firefox.window_handles), snapshot(firefox.capabilities["moz:processID"]), "MiB private commit", flush=True)
        server.shutdown()
