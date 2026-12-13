"""DNS-06..08 integration: backend/.venv/bin/python -B tests/e2e/dns_zone_local.py

Requires Node 22. Model the external authorities, including refresh via cold
DNS reads of the apex, not BIND's AXFR/IXFR implementation. Time is virtual.
"""
import asyncio
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
from app import dns_probes, dns_status

ZONE = 'radio.test'
PRIMARY, FIRST, SECOND, PARENT = [f'127.0.0.{i}' for i in range(1, 5)]
NS = {'one.example.test': FIRST, 'two.example.test': SECOND}
OLD, NEW = '192.0.2.15', '192.0.2.24'


def generate(root, label, serial, address, previous=None, reject=False):
    stage = root / label
    command = [sys.executable, '-B', ROOT / 'deploy/dns/prepare.py', stage,
               '--zone', ZONE, '--primary', PRIMARY, '--serial', str(serial),
               '--origin', address, '--rname', 'admin.radio.test']
    for name, ip in NS.items():
        command.extend(['--peer', name, ip, ip, '-'])
    if previous:
        command.extend(['--previous', previous])
    result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    print('prepare', label, serial, address, 'exit', result.returncode,
          (result.stderr or result.stdout).strip().splitlines()[-1])
    path = stage / 'radio.zone'
    if reject:
        assert result.returncode == 2 and 'Advance the SOA serial' in result.stderr
        assert not path.exists()
    else:
        result.check_returncode()
    return path


def read_apex(path):
    # Only the generated master file's apex grammar is needed by the fixture.
    lines = path.read_text('ascii').splitlines()
    assert lines[0] == f'$ORIGIN {ZONE}.'
    ttl = int(lines[1].split()[1])
    soa = next(line.split() for line in lines if line.startswith('@ IN SOA '))
    return dict(
        soa=dict(nsname=soa[3].rstrip('.'), hostmaster=soa[4].rstrip('.'),
                 serial=int(soa[6]), refresh=int(soa[7]), retry=int(soa[8]),
                 expire=int(soa[9]), minttl=int(soa[10])),
        ns=[line.split()[-1].rstrip('.') for line in lines if ' IN NS ' in line],
        addresses=[dict(address=line.split()[-1], ttl=ttl) for line in lines
                   if line.startswith('@ IN A ')],
    )


def wire(name):
    return b''.join(bytes([len(part)]) + part.encode('ascii') for part in name.split('.')) + b'\0'


def records(data, kind):
    if kind == 1:
        for rr in data['addresses']:
            yield rr['ttl'], socket.inet_aton(rr['address'])
    if kind == 2:
        for ns in data['ns']:
            yield 3600, wire(ns)
    if kind == 6:
        soa = data['soa']
        timers = struct.pack('!5I', *(soa[key] for key in ('serial', 'refresh', 'retry', 'expire', 'minttl')))
        yield 300, wire(soa['nsname']) + wire(soa['hostmaster']) + timers


class Authority(socketserver.BaseRequestHandler):
    def handle(self):
        packet, sock = self.request
        end = 12 + len(wire(ZONE))
        if packet[12:end].lower() != wire(ZONE) or len(packet) < end + 4:
            return
        kind = struct.unpack_from('!H', packet, end)[0]
        server = self.server
        server.queries.append(kind)
        if server.drop:
            return
        parent = server.server_address[0] == PARENT
        data = server.data
        expired = data is None or (not parent and server.clock - server.refreshed >= data['soa']['expire'])
        flags = 0x8002 if expired else (0x8000 if parent else 0x8400)
        answers = [] if expired else [
            b'\xc0\x0c' + struct.pack('!HHIH', kind, 1, ttl, len(value)) + value
            for ttl, value in records(data, kind)
        ]
        if parent and kind == 43:
            # Authoritative NODATA for DS at an unsigned delegation.
            flags = 0x8400
            value = wire('ns.test') + wire('admin.test') + struct.pack('!5I', 7, 3600, 900, 86400, 300)
            answers = [wire('test') + struct.pack('!HHIH', 6, 1, 300, len(value)) + value]
        count = len(answers)
        header = struct.pack('!5H', flags | (packet[2] & 1) << 8, 1,
                             0 if parent else count, count if parent else 0, 0)
        sock.sendto(packet[:2] + header + packet[12:end + 4] + b''.join(answers), self.client_address)


def start(stack, ip):
    server = stack.enter_context(socketserver.UDPServer((ip, 0), Authority))
    assert server.server_address[1] > 1023
    server.queries, server.data, server.drop = [], None, False
    server.clock = server.refreshed = 0
    thread = Thread(target=server.serve_forever, args=(0.05,))
    thread.start()
    stack.callback(thread.join)
    stack.callback(server.shutdown)
    return server


def resolve(*servers, error=None):
    endpoints = ['%s:%s' % server.server_address for server in servers]
    result = subprocess.run(['node', Path(__file__).with_name('dns_zone_resolve.mjs'), ZONE, *endpoints],
                            text=True, stdout=subprocess.PIPE, timeout=8)
    print('resolve', endpoints, 'exit', result.returncode, result.stdout.strip())
    data = json.loads(result.stdout)
    if error:
        assert result.returncode == 1 and data == {'error': error}
        return None
    result.check_returncode()
    return data


def refresh(primary, secondary, error=None):
    incoming = resolve(primary, error=error)
    if incoming is None:
        return
    if not secondary.data or incoming['soa']['serial'] > secondary.data['soa']['serial']:
        secondary.data = incoming
    secondary.refreshed = secondary.clock


def check(data, serial, address):
    assert data['addresses'] == [{'address': address, 'ttl': 300}]
    assert data['ns'] == sorted(NS)
    assert data['soa']['serial'] == serial
    assert data['soa']['nsname'] == 'hidden-primary.radio.test'
    assert 604800 <= data['soa']['expire'] <= 1209600


class Monitor:
    def __init__(self, root, servers):
        self.servers = servers
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.settings = SimpleNamespace(
            db_path=root / 'fixture.db', dns_domain=ZONE, dns_primary_address=PRIMARY,
            dns_primary_unit='fixture', dns_zone_file=root / 'active.zone',
            dns_parent_servers=[PARENT], dns_resolvers=(), dns_registration_file=None,
            public_base_url='', public_origins=(),
            dns_providers=[dict(name=name, servers=[dict(name=name, address=ip)]) for name, ip in NS.items()],
        )

    def publish(self, path):
        self.settings.dns_zone_file.write_bytes(path.read_bytes())
        self.servers[PRIMARY].data = read_apex(self.settings.dns_zone_file)

    def exchange(self, ip, packet, identifier, name, kind):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.4)
            sock.connect(self.servers[ip].server_address)
            sock.send(packet)
            response = dns_probes._decode(sock.recv(65535), identifier)
            dns_probes._validate_question(response, name, kind)
            return response

    def observe(self, address, expected, elapsed=60):
        self.settings.dns_ipv4 = address
        self.now += timedelta(seconds=elapsed)
        parent = self.servers[PARENT]
        parent.queries.clear()
        # Model systemd and named-checkzone at their external boundaries only.
        # The unit stays running even when primary DNS packets are lost.
        with (patch.object(dns_probes, '_exchange', self.exchange),
              patch.object(dns_probes, '_unit_active', lambda unit: unit == 'fixture'),
              patch.object(dns_probes, '_zone_valid', lambda zone, path: zone == ZONE and bool(read_apex(path)))):
            asyncio.run(dns_status.collect(self.settings, self.now))
        status = dns_status.snapshot(self.settings, [], self.now)
        print('snapshot', json.dumps(status))
        assert 2 in parent.queries and 43 in parent.queries
        delegation = status['delegation']
        assert delegation['ns'] == sorted(NS) and delegation['status'] == 'synchronized'
        assert delegation['ds_present'] is False
        providers = status['providers']
        assert [p['name'] for p in providers] == list(NS)
        assert all(p['delegated'] is True for p in providers)
        assert [(p['status'], p['servers'][0]['status'], p['servers'][0]['reason'])
                for p in providers] == expected
        return status


def run(root, stack):
    initial = generate(root, 'initial', 101, OLD)
    generate(root, 'same-serial', 101, NEW, initial, reject=True)
    update = generate(root, 'update', 102, NEW, initial)
    generate(root, 'stale', 101, OLD, update, reject=True)
    rollback = generate(root, 'rollback', 103, OLD, update)
    bump = generate(root, 'serial-only', 104, OLD, rollback)
    servers = {ip: start(stack, ip) for ip in (PRIMARY, FIRST, SECOND, PARENT)}
    primary, first, second, parent = servers.values()
    parent.data = {'ns': list(NS)}
    monitor = Monitor(root, servers)
    monitor.publish(initial)
    for server in (first, second):
        refresh(primary, server)
        check(resolve(server), 101, OLD)
    healthy = ('synchronized', 'online', None)
    offline = ('offline', 'offline', 'query_failed')
    wrong_a = ('partial', 'partial', 'apex_a_mismatch')
    monitor.observe(OLD, [healthy, healthy])

    print('DNS-06 cold resolver tries each failed NS first, then both unavailable')
    for failed, other, both, expected in ((first, second, False, [offline, healthy]),
                                          (second, first, False, [healthy, offline]),
                                          (first, second, True, [offline, offline])):
        failed.drop, other.drop = True, both
        first.queries.clear()
        second.queries.clear()
        if both:
            resolve(failed, other, error='ETIMEOUT')
        else:
            check(resolve(failed, other), 101, OLD)
        print('received query types', first.queries, second.queries)
        assert 1 in first.queries and 1 in second.queries
        monitor.observe(OLD, expected)
        failed.drop = other.drop = False
    monitor.observe(OLD, [healthy, healthy])

    print('DNS-08 update, then restore previous content at a higher serial')
    for path, serial, address in ((update, 102, NEW), (rollback, 103, OLD)):
        monitor.publish(path)
        refresh(primary, first)
        monitor.observe(address, [healthy, wrong_a])
        refresh(primary, second)
        for server in (first, second):
            check(resolve(server), serial, address)
        monitor.observe(address, [healthy, healthy])

    print('DNS-08 wrong A with matching serial, then matching A with stale serial')
    second.data['addresses'][0]['address'] = NEW
    check(resolve(second), 103, NEW)
    status = monitor.observe(OLD, [healthy, wrong_a])
    assert status['hidden_primary']['serial'] == status['providers'][1]['servers'][0]['serial'] == '103'
    second.data['addresses'][0]['address'] = OLD
    monitor.publish(bump)
    refresh(primary, first)
    check(resolve(first), 104, OLD)
    check(resolve(second), 103, OLD)
    status = monitor.observe(OLD, [healthy, ('lagging', 'lagging', 'serial_mismatch')])
    assert status['hidden_primary']['serial'] == '104'
    assert status['providers'][1]['servers'][0]['serial'] == '103'
    refresh(primary, second)
    check(resolve(second), 104, OLD)
    status = monitor.observe(OLD, [healthy, healthy])

    print('DNS-07 primary outage, virtual seconds since last successful refresh')
    timers = resolve(second)['soa']
    expire = timers['expire']
    for start_time in (0, expire + 120):
        last_success = status['hidden_primary']['checked_at']
        assert last_success and all(p['servers'][0]['last_success_at'] == last_success
                                    for p in status['providers'])
        primary.drop = True
        previous_age = 0
        for age in (timers['refresh'], expire - 1):
            print('clock', start_time + age, 'age', age)
            for server in (first, second):
                server.clock = start_time + age
                refresh(primary, server, error='ETIMEOUT')
                check(resolve(server), 104, OLD)
            expected = ('unknown', 'online', 'primary_serial_unknown')
            status = monitor.observe(OLD, [expected] * 2, age - previous_age)
            previous_age = age
            assert status['hidden_primary']['serial'] is None and status['hidden_primary']['status'] == 'unknown'
            assert all(p['servers'][0]['last_success_at'] == last_success
                       and p['servers'][0]['checked_at'] != last_success for p in status['providers'])
        print('clock', start_time + expire, 'age', expire)
        for server in (first, second):
            server.clock = start_time + expire
            resolve(server, error='ESERVFAIL')
            # Collect after the monitor's minimum interval.
            server.clock += 60
        status = monitor.observe(OLD, [('offline', 'offline', 'not_authoritative')] * 2, 61)
        assert all(p['servers'][0]['last_success_at'] == last_success for p in status['providers'])
        primary.drop = False
        for server in (first, second):
            server.clock += 60
            refresh(primary, server)
            check(resolve(server), 104, OLD)
        status = monitor.observe(OLD, [healthy, healthy])
        assert status['hidden_primary']['checked_at'] != last_success
        assert all(p['servers'][0]['last_success_at'] == status['hidden_primary']['checked_at']
                   for p in status['providers'])


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Assertions required')
    with tempfile.TemporaryDirectory(prefix='dns_zone_') as directory, ExitStack() as stack:
        run(Path(directory), stack)
    print('PASS DNS-06..08, authorities joined and stage removed')
