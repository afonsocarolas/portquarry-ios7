# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Verify that the original iOS 6 Safari loads a page and runs its script."""
import argparse
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic


PAGE = b"""<!doctype html><title>PortQuarry Safari test</title>
<body><h1>PortQuarry Safari test</h1><script>
window.onload = function () {
    var image = new Image();
    image.src = "/did-load";
    document.body.appendChild(image);
};
</script>"""


def check(root, executable):
    requests = Queue()

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == '/test-page':
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.send_header('Content-Length', str(len(PAGE)))
                self.end_headers()
                self.wfile.write(PAGE)
            elif self.path == '/did-load':
                self.send_response(204)
                self.end_headers()
            else:
                self.send_error(404)
            requests.put((self.path, self.headers.get('User-Agent', '')))

        def log_message(self, *_args):
            pass

    with HTTPServer(('127.0.0.1', 0), Fixture) as fixture, TemporaryDirectory() as directory:
        server = Thread(target=fixture.serve_forever)
        server.start()
        try:
            work = Path(directory)
            url = f'http://127.0.0.1:{fixture.server_port}/test-page'
            cmd = ([executable, '--system-app'] if executable else
                   [sys.executable, Path(__file__).resolve().parents[1] / 'system_app.py'])
            log = work / 'safari.log'
            with log.open('wb') as output, subprocess.Popen(
                    [*cmd, '--system-app', 'com.apple.mobilesafari', '--root', root, '--frame', work / 'frame.png',
                     '--network', '--timeout', '70', '--open-url', url],
                    env=dict(os.environ, TMPDIR=directory), stdout=output, stderr=subprocess.STDOUT) as guest:
                try:
                    seen = set()
                    deadline = monotonic() + 65
                    while guest.poll() is None and monotonic() < deadline:
                        try:
                            path, user_agent = requests.get(timeout=0.3)
                        except Empty:
                            continue
                        if 'AppleWebKit/536.26' in user_agent and 'Mobile/10A403' in user_agent:
                            seen.add(path)
                        if seen >= {'/test-page', '/did-load'}:
                            break
                    else:
                        raise RuntimeError(f'iOS 6 Safari did not load and execute the fixture script; requests {seen}\n'
                                           + log.read_text(errors='replace')[-6000:])
                finally:
                    if guest.poll() is None:
                        guest.terminate()
                        try:
                            guest.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            guest.kill()
        finally:
            fixture.shutdown()
            server.join()
    print('PASS: original iOS 6 MobileSafari fetched HTTP and ran a WebKit JavaScript onload handler')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--executable', type=Path, help='optional installed PortQuarry executable')
    args = parser.parse_args()
    check(args.root, args.executable)
