# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Verify that original iOS 6 Safari loads, renders and runs a local page."""
import argparse
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic

from check_settings_frame import ROW_SIZE, read_retina_frame, status_bar_visible


PAGE = b"""<!doctype html><html><head><title>PortQuarry Safari test</title>
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="background:#e7a75c;margin:0"><div style="height:430px">
<h1>PortQuarry Safari test</h1></div><script>
window.onload = function () {
    var image = new Image();
    image.src = "/did-load";
    document.body.appendChild(image);
};
</script></body></html>"""


def paints_fixture(frame):
    if not frame.is_file():
        return False
    pixels = read_retina_frame(frame)
    if not status_bar_visible(pixels):
        return False
    expected = (0xe7, 0xa7, 0x5c)
    matching = 0
    for x in (80, 320, 560):
        for y in (380, 550, 720):
            start = y * ROW_SIZE + 1 + 3 * x
            if all(abs(channel - reference) <= 4
                   for channel, reference in zip(pixels[start:start + 3], expected)):
                matching += 1
    return matching >= 6


def check(root, executable, *, environment=None, capture=None, diagnostics=None, data_dir=None,
          experimental_configd=False):
    requests = Queue()

    class Fixture(BaseHTTPRequestHandler):
        # Keep the connection open, as real servers do: the second request then arrives on a
        # socket the guest has already read from once.
        protocol_version = 'HTTP/1.1'

        def do_GET(self):
            if self.path == '/test-page':
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.send_header('Content-Length', str(len(PAGE)))
                self.end_headers()
                self.wfile.write(PAGE)
            elif self.path == '/did-load':
                self.send_response(204)
                self.send_header('Content-Length', '0')
                self.end_headers()
            else:
                self.send_error(404)
            requests.put((self.path, self.headers.get('User-Agent', '')))

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as fixture, TemporaryDirectory() as directory:
        server = Thread(target=fixture.serve_forever)
        server.start()
        try:
            work = diagnostics if diagnostics is not None else Path(directory)
            work.mkdir(parents=True, exist_ok=True)
            frame = work / 'frame.png'
            url = f'http://127.0.0.1:{fixture.server_port}/test-page'
            cmd = ([executable, '--system-app'] if executable else
                   [sys.executable, Path(__file__).resolve().parents[1] / 'system_app.py'])
            if data_dir is not None:
                cmd += ['--data-dir', str(data_dir)]
            if experimental_configd:
                cmd.append('--experimental-configd')
            log = work / 'safari.log'
            with log.open('wb') as output, subprocess.Popen(
                    [*cmd, '--system-app', 'com.apple.mobilesafari', '--root', root, '--frame', frame,
                     '--network', '--input-stdin', '--trace', '--timeout', '150', '--open-url', url],
                    env=dict(os.environ if environment is None else environment, TMPDIR=directory),
                    stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT) as guest:
                try:
                    seen = set()
                    deadline = monotonic() + 145
                    while guest.poll() is None and monotonic() < deadline:
                        try:
                            path, user_agent = requests.get(timeout=0.3)
                        except Empty:
                            pass
                        else:
                            if 'AppleWebKit/536.26' in user_agent and 'Mobile/10A403' in user_agent:
                                seen.add(path)
                        if seen >= {'/test-page', '/did-load'} and paints_fixture(frame):
                            if capture is not None:
                                copyfile(frame, capture)
                            break
                    else:
                        raise RuntimeError(f'iOS 6 Safari did not render and run the local fixture; requests {seen}\n'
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
    print('PASS: original iOS 6 Safari fetched HTTP, ran the WebKit script and drew the page and status bar', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--executable', type=Path, help='optional installed PortQuarry executable')
    parser.add_argument('--capture', type=Path, help='save the verified native Safari frame')
    parser.add_argument('--data-dir', type=Path, help='read persisted guest Wi-Fi state')
    parser.add_argument('--experimental-configd', action='store_true')
    args = parser.parse_args()
    check(args.root, args.executable, capture=args.capture, data_dir=args.data_dir,
          experimental_configd=args.experimental_configd)
