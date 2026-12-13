"""Local WEB-03..09/UI-06..08. Linux, backend test deps, frontend npm ci,
Chromium, OpenSSL, ffmpeg and libnss3. Run from repo root with
backend/.venv/bin/python tests/e2e/dns_failover_origins.py [screenshot-dir].
Only the encoder, Icecast and service manager are simulated.
"""
import ctypes as c
import hashlib
import os
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

import uvicorn
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
HOSTS = ('primary.test', 'reserve.test', 'additional-long-reserve-address.test')
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'backend/tests')]


def certificates(home):
    def openssl(*args):
        subprocess.run(['openssl', *args], cwd=home, check=True, capture_output=True)

    openssl('req', '-newkey', 'rsa:2048', '-nodes', '-x509', '-days', '1',
            '-subj', '/CN=Temporary Radio CA', '-keyout', 'root.key', '-out', 'root.crt')
    openssl('req', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=' + HOSTS[0],
            '-keyout', 'site.key', '-out', 'site.csr')
    (home / 'ext').write_text('subjectAltName=' + ','.join('DNS:' + h for h in HOSTS))
    openssl('x509', '-req', '-in', 'site.csr', '-CA', 'root.crt', '-CAkey', 'root.key',
            '-CAcreateserial', '-days', '1', '-extfile', 'ext', '-out', 'site.crt')

    # Minimal NSS import for Linux images without certutil. Never open an existing DB.
    store = home / '.local/share/pki/nssdb'
    store.mkdir(parents=True)
    (home / '.pki').symlink_to(store.parent)
    nss = c.CDLL('libnss3.so')
    ptr = c.c_void_p
    nss.CERT_GetDefaultCertDB.restype = ptr
    nss.CERT_NewTempCertificate.restype = ptr

    class Item(c.Structure):
        _fields_ = [('kind', c.c_int), ('data', c.c_char_p), ('length', c.c_uint)]

    der = ssl.PEM_cert_to_DER_cert((home / 'root.crt').read_text())
    item = Item(0, der, len(der))
    trust = (c.c_uint * 3)()
    if nss.NSS_InitReadWrite(os.fsencode('sql:' + str(store))) != 0:
        raise RuntimeError('NSS init failed')
    nss.PK11_GetInternalKeySlot.restype = ptr
    slot = ptr(nss.PK11_GetInternalKeySlot())
    if nss.PK11_InitPin(slot, None, b''):
        raise RuntimeError('NSS init pin failed')
    nss.PK11_FreeSlot(slot)
    db = ptr(nss.CERT_GetDefaultCertDB())
    cert = ptr(nss.CERT_NewTempCertificate(db, c.byref(item), None, 0, 1))
    if not cert or nss.CERT_DecodeTrustString(trust, b'C,,') or getattr(
            nss, '__CERT_AddTempCertToPerm')(cert, b'Radio Fixture', trust):
        raise RuntimeError('NSS trust import failed')
    nss.CERT_DestroyCertificate(cert)
    nss.NSS_Shutdown()


@contextmanager
def station(home, password):
    from app import auth, db, queue_engine
    from app.config import Settings
    from app.main import create_app
    from app.station import StationController
    from app.util import Clock
    from conftest import FakeEngine, FakeIcecast, FakeRunner

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        origins = tuple('https://' + host for host in HOSTS)
        settings = Settings(
            db_path=home/'app.db', music_dir=home/'music', cover_dir=home/'covers',
            engine_dir=home/'run', engine_queue_file=home/'run/queue.txt',
            engine_socket=home/'run/socket', queue_link_dir=home/'run/queue',
            encoder_file=home/'encoder', station_file=home/'station', internal_token=secrets.token_hex(),
            public_base_url=origins[0], public_origins=origins, backend_url=f'http://127.0.0.1:{port}',
            icecast_stats_url='', icecast_admin_user='', icecast_admin_password='', secure_cookies=True,
            scheduler_tick=3600, frontend_dist=home/'dist', log_dir=home/'logs', min_free_bytes=0,
            scheduler_enabled=False, lfdr_api_url='', anu_api_url='')
        clock, engine, ice, runner = Clock(), FakeEngine(), FakeIcecast(), FakeRunner()
        runner.units[settings.engine_unit] = 'active'
        ice.payload.update(mount_present=True, bitrate=128)
        controller = StationController(settings, clock, engine=engine, icecast=ice,
                                       runner=runner, audio_probe=lambda *_: True)
        app = create_app(settings, clock, controller, engine, ice)
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level='warning',
                                               proxy_headers=False, timeout_graceful_shutdown=3))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError('API failed to start')
                time.sleep(.05)

            def track(name):
                now = clock.now()
                with closing(db.open_db(settings)) as conn, conn:
                    position = queue_engine.enqueue_manual(conn, settings, name, 'play-now', now)
                    queue_engine.handle_track_start(conn, settings, position, now, now)

            with closing(db.open_db(settings)) as conn, conn:
                auth.set_admin_password(conn, password, clock.now())
                db.set_setting(conn, 'desired_state', 'playing')
                for name, hz in [('Alpha', 440), ('Bravo', 660)]:
                    path = settings.music_dir / (name + '.mp3')
                    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                                    f'sine=frequency={hz}:duration=180', '-ac', '2', '-ar', '44100',
                                    '-b:a', '128k', '-write_xing', '0', str(path)], check=True)
                    Image.new('RGB', (96, 96), (80, 60, hz % 256)).save(settings.cover_dir / (name + '.jpg'))
                    conn.execute('INSERT INTO tracks(id,sha256,path,title,cover_path,duration) VALUES(?,?,?,?,?,180)',
                                 (name, hashlib.sha256(path.read_bytes()).hexdigest(), path.name, name, name + '.jpg'))
            track('Alpha')
            yield port, track
        finally:
            server.should_exit = True
            thread.join(8)
            if thread.is_alive():
                raise RuntimeError('API shutdown timed out')


def main(home):
    certificates(home)
    # Chromium's Unix socket path includes TMPDIR plus its own random suffix.
    env = dict(PATH=os.environ['PATH'], HOME=str(home), TMPDIR=str(home.parent))
    subprocess.run(['node_modules/.bin/vite', 'build', '--outDir', str(home/'dist')],
                   cwd=ROOT/'frontend', env=env, check=True)
    password = secrets.token_urlsafe()
    # The deployment always includes its legacy host. Give it a synthetic name too.
    with patch('app.public_origins.DEFAULT_PUBLIC_ORIGINS', 'https://' + HOSTS[-1]), \
            station(home, password) as (port, track):
        args = ['node', Path(__file__).with_suffix('.cjs'), str(port), *HOSTS, *sys.argv[1:]]
        with subprocess.Popen(args, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                child.stdin.write(password + '\n')
                child.stdin.flush()
                for line in child.stdout:
                    if line.strip() == 'NEXT':
                        track('Bravo')
                    else:
                        print(line, end='', flush=True)
                if child.wait():
                    raise SystemExit(1)
            finally:
                if child.poll() is None:
                    child.terminate()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='radio-origins-') as directory:
        main(Path(directory))
