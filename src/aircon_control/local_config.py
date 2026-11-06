"""Read only WEB_PORT from local configuration; never execute or export its contents."""
import os
from pathlib import Path
import re


def _file_port(path):
    try:
        lines = path.read_text(encoding='utf-8-sig').splitlines()
    except (OSError, UnicodeError):
        raise ValueError('Cannot read the local environment file') from None
    value = None
    found = False
    for line in lines:
        if not re.match(r'^\s*(?:export\s+)?WEB_PORT\s*=', line):
            continue
        if found:
            raise ValueError('WEB_PORT appears more than once in the local environment file')
        found = True
        raw = line.split('=', 1)[1].strip()
        if raw.startswith(('"', "'")):
            quote = raw[0]
            end = raw.find(quote, 1)
            if end < 0:
                raise ValueError('Invalid WEB_PORT quoting in the local environment file')
            suffix = raw[end+1:].strip()
            if suffix and not suffix.startswith('#'):
                raise ValueError('Unexpected text after WEB_PORT in the local environment file')
            value = raw[1:end]
        else:
            value = raw.split('#', 1)[0].strip()
    return value


def resolve_web_port(cli_port=None, env_file=None, environ=None, cwd=None):
    """Precedence: explicit CLI > process WEB_PORT > local .env > app default.

    Explicit CLI allows zero for ephemeral local tests. Persisted ports must be
    positive. Lower-priority settings are not parsed if already overridden.
    """
    if cli_port is not None:
        if type(cli_port) is not int or not 0 <= cli_port <= 65535:
            raise ValueError('--port must be an integer between 0 and 65535')
        return cli_port
    environment = os.environ if environ is None else environ
    if 'WEB_PORT' in environment:
        value = environment['WEB_PORT']
    else:
        path = Path(env_file) if env_file is not None else Path(cwd or Path.cwd())/'.env'
        if env_file is None and not path.exists():
            return 8080
        value = _file_port(path)
        if value is None:
            return 8080
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]+', value.strip()):
        raise ValueError('Set WEB_PORT to a numeric port in the local environment file or process environment')
    port = int(value.strip())
    if not 1 <= port <= 65535:
        raise ValueError('WEB_PORT must be between 1 and 65535')
    return port
