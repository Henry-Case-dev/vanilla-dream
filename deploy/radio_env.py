"""Read the radio's single-line EnvironmentFile assignments as data."""

import os
import re
import sys
import secrets
from pathlib import Path
from xml.sax.saxutils import escape


def provision(fields, directory, template, runtime):
    xml = directory / 'icecast.xml'
    source = directory / 'icecast-source-password'
    liquid = directory / 'liquidsoap.env.liq'
    if xml.exists() and liquid.exists():
        return
    for name in ('VD_ICECAST_ADMIN_PASSWORD', 'VD_INTERNAL_TOKEN', 'VD_PUBLIC_BASE_URL'):
        if not fields.get(name):
            raise SystemExit(f'Check {name} in the radio environment.')
    os.umask(0o077)
    if not xml.exists():
        if not source.exists():
            source.write_text(secrets.token_hex(20) + '\n')
        text = template.read_text().replace('__SOURCE_PASSWORD__', escape(source.read_text().strip()))
        text = text.replace('__RELAY_PASSWORD__', secrets.token_hex(20))
        xml.write_text(text.replace('__ADMIN_PASSWORD__', escape(fields['VD_ICECAST_ADMIN_PASSWORD'])))
    if not liquid.exists():
        values = dict(runtime_dir=runtime, queue_file=runtime + '/engine-queue.txt',
                      internal_url='http://127.0.0.1:8100/api/internal/engine/track-start',
                      internal_token=fields['VD_INTERNAL_TOKEN'], icecast_source_password=source.read_text().strip(),
                      mount='/radio.mp3', public_url=fields['VD_PUBLIC_BASE_URL'])
        if any(re.search(r'["\\\r\n]|#\{', value) for value in values.values()):
            raise SystemExit('Check the Liquidsoap configuration values.')
        liquid.write_text(''.join(f'radio_{key} = "{value}"\n' for key, value in values.items()))


def load(path):
    fields = {}
    with open(path, encoding='utf-8') as stream:
        for number, line in enumerate(stream, 1):
            line = line.strip()
            if not line or line.startswith(('#', ';')):
                continue
            name, sep, value = line.partition('=')
            value = value.strip()
            if not sep or not re.fullmatch(r'VD_[A-Za-z0-9_]+', name) or name in fields or '\0' in value:
                raise SystemExit(f'Check the radio environment assignment on line {number}.')
            if value.startswith(("'", '"')):
                if len(value) < 2 or value[-1] != value[0]:
                    raise SystemExit(f'Check quoting on line {number} of the radio environment.')
                if value[0] == '"':
                    value = re.sub(r'\\(["\\$`])', r'\1', value[1:-1])
                else:
                    value = value[1:-1]
            else:
                if value.endswith('\\'):
                    raise SystemExit(f'Use a single line for radio setting {number}.')
                value = re.sub(r'\\(.)', r'\1', value)
            fields[name] = value
    return fields


if __name__ == '__main__':
    fields = load(sys.argv[1])
    if len(sys.argv) > 2:
        if sys.argv[2] == 'cli':
            os.execve(sys.executable, [sys.executable, '-B', '-m', 'app.cli', *sys.argv[3:]],
                      {**os.environ, **fields})
        if sys.argv[2] == 'install':
            provision(fields, Path(sys.argv[1]).parent, Path(sys.argv[3]), sys.argv[4])
