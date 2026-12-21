"""Loopback RDP transport through the existing authenticated HTTPS endpoint.

Requires websocket-client and pywin32. The bearer is DPAPI protected for the
current Windows user's private configuration, never a command-line argument.
"""
import argparse
import base64
import json
from pathlib import Path
import socket
import threading

import websocket
import win32crypt


def load_settings(path):
    settings = json.loads(path.read_text(encoding='utf-8'))
    if not settings['url'].startswith('wss://'):
        raise ValueError('TLS WebSocket endpoint required')
    bearer = win32crypt.CryptUnprotectData(
        base64.b64decode(settings['protected_bearer']), None, None, None, 0)[1].decode()
    return settings, bearer


def connect(settings, bearer):
    ws = websocket.create_connection(
        settings['url'], header=['Authorization: Bearer ' + bearer],
        http_proxy_host='127.0.0.1', http_proxy_port=17897,
        proxy_type='http', timeout=7,
        sockopt=((socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),))
    ws.settimeout(None)
    return ws


def forward(client, settings, bearer, upstream=None):
    ws = upstream
    try:
        ws = ws or connect(settings, bearer)
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        client.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

        def upload():
            try:
                while True:
                    data = client.recv(65536)
                    if not data:
                        break
                    ws.send_binary(data)
            except (OSError, websocket.WebSocketException):
                pass
            finally:
                ws.shutdown()

        threading.Thread(target=upload, daemon=True).start()
        while True:
            data = ws.recv()
            if not data:
                break
            if not isinstance(data, bytes):
                raise ValueError('Binary RDP transport required')
            client.sendall(data)
    except (OSError, ValueError, websocket.WebSocketException) as error:
        # Avoid exposing authenticated URLs or request headers in diagnostics.
        print('Desktop transport closed: ' + type(error).__name__, flush=True)
    finally:
        if ws is not None:
            ws.shutdown()
        try:
            client.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=14389)
    parser.add_argument('--config', type=Path, default=Path.home() /
                        '.doxagent-desktop' / 'bridge.json')
    args = parser.parse_args()
    settings, bearer = load_settings(args.config)
    # Report readiness only after proxy, TLS and bearer authentication succeed.
    upstream = connect(settings, bearer)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(('127.0.0.1', args.port))
        listener.listen(8)
        print('Singapore HTTPS desktop transport ready on loopback', flush=True)
        while True:
            client, _ = listener.accept()
            threading.Thread(target=forward, args=(client, settings, bearer, upstream),
                             daemon=True).start()
            upstream = None


if __name__ == '__main__':
    main()
