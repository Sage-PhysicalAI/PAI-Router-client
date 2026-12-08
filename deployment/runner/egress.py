import os
from pathlib import Path
import re
import selectors
import socket
import socketserver
import sys
from threading import BoundedSemaphore
from urllib.parse import urlsplit


ALLOWED = {
    'github.com', 'api.github.com', 'codeload.github.com',
    'raw.githubusercontent.com', 'objects.githubusercontent.com',
    'objects-origin.githubusercontent.com', 'release-assets.githubusercontent.com',
    'github-releases.githubusercontent.com', 'github-registry-files.githubusercontent.com',
    'registry.npmjs.org', 'nodejs.org', 'pypi.org', 'files.pythonhosted.org',
    'cdn.playwright.dev',
    'playwright.download.prss.microsoft.com', 'playwright.azureedge.net',
    'playwright-akamai.azureedge.net', 'playwright-verizon.azureedge.net',
}
ALLOWED_SUFFIXES = ('.actions.githubusercontent.com', '.blob.core.windows.net')


def header(stream):
    result = []
    remaining = 16384
    while remaining:
        line = stream.readline(remaining + 1)
        if not line or len(line) > remaining or not line.endswith(b'\r\n'):
            raise ValueError('invalid proxy headers')
        if line == b'\r\n':
            return result[0] if result else b''
        result.append(line[:-2])
        remaining -= len(line)
    raise ValueError('proxy headers too large')


def relay(left, right):
    with selectors.DefaultSelector() as ready:
        ready.register(left, selectors.EVENT_READ, right)
        ready.register(right, selectors.EVENT_READ, left)
        while events := ready.select(timeout=180):
            for key, _ in events:
                data = key.fileobj.recv(65536)
                if not data:
                    return
                key.data.sendall(data)


class Gateway(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(25)
            line = header(self.rfile)
            request = re.fullmatch(rb'CONNECT ([A-Za-z0-9.-]+):443 HTTP/1\.[01]', line)
            if request is None:
                self.request.sendall(b'HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n')
                return
            host = request[1].decode('ascii').lower()
            if host not in ALLOWED and not host.endswith(ALLOWED_SUFFIXES):
                self.request.sendall(b'HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n')
                print('blocked proxy destination', flush=True)
                return
            with socket.create_connection(self.server.upstream, timeout=25) as upstream:
                authority = f'{host}:443'
                upstream.sendall(f'CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n'.encode('ascii'))
                with upstream.makefile('rb', buffering=0) as incoming:
                    status = header(incoming)
                if not re.match(rb'HTTP/1\.[01] 200(?: |$)', status):
                    self.request.sendall(b'HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n')
                    print(f'upstream declined {host}', flush=True)
                    return
                self.request.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
                relay(self.request, upstream)
        except (OSError, ValueError):
            return


class Bridge(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(30)
            with socket.socket(socket.AF_UNIX) as upstream:
                upstream.settimeout(30)
                upstream.connect(self.server.socket_path)
                relay(self.request, upstream)
        except OSError:
            return


class GatewayServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    slots = BoundedSemaphore(32)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def main():
    mode, socket_path = sys.argv[1:3]
    if mode == 'gateway':
        proxy = urlsplit(os.environ.get('https_proxy') or os.environ.get('HTTPS_PROXY', ''))
        if (proxy.scheme != 'http' or proxy.hostname not in ('127.0.0.1', 'localhost', '::1')
                or proxy.port is None or proxy.username is not None):
            raise SystemExit('expected an existing unauthenticated loopback HTTP proxy')
        os.umask(0o077)
        with GatewayServer(socket_path, Gateway) as server:
            server.upstream = (proxy.hostname, proxy.port)
            launcher_pid = int(sys.argv[3])
            server.timeout = 1
            try:
                while os.getppid() == launcher_pid:
                    server.handle_request()
            finally:
                Path(socket_path).unlink(missing_ok=True)
    elif mode == 'bridge':
        with socketserver.ThreadingTCPServer(('127.0.0.1', 17881), Bridge) as server:
            server.socket_path = socket_path
            server.serve_forever()
    else:
        raise SystemExit('expected gateway or bridge mode')


if __name__ == '__main__':
    main()
