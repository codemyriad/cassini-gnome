"""calls-v2 (D-1441) oracle: which frames get the call hook.

A frame is hooked when its own URL matches a built-in site pattern
(meeting-origins.json) or a site the user enabled from the popup. A user site is a
scheme and host ("https://talk.example.org"): enabling it covers every port and path of
that host, and nothing else (no subdomains). Fragments, queries and ports never affect a
match. Only http and https documents are ever hooked.
"""
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

LIST = Path(__file__).with_name('meeting-origins.json')
MAX_USER_SITES = 100
_PATTERN = re.compile(r'^https://(\*|\*\.[a-z0-9.-]+|[a-z0-9.-]+)(/[^\s#?]*\*)$')
_USER_SITE = re.compile(r'^(https?)://([a-z0-9.-]+|\[[0-9a-f:.]+\])$')


def load(path=LIST):
    return json.loads(Path(path).read_text())


def check_pattern(pattern):
    """Raise ValueError unless the pattern is in the list's Chrome match-pattern subset."""
    match = _PATTERN.match(pattern)
    if not match:
        raise ValueError(pattern)
    host, path = match.groups()
    if host == '*' and path == '/*':
        raise ValueError('a wildcard host needs a specific path: ' + pattern)
    if '..' in host or host.startswith('.') or host.endswith('.') or host.startswith('*.') and '.' not in host[2:]:
        raise ValueError(pattern)
    return host, path


def user_site(value):
    """Normalise a user-enabled site; None when it is not an http(s) scheme+host."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ('http', 'https') or not host or parts.username or parts.password:
        return None
    site = parts.scheme + '://' + (('[' + host + ']') if ':' in host else host)
    return site if _USER_SITE.match(site) else None


def _host_matches(pattern_host, host):
    if pattern_host == '*':
        return True
    if pattern_host.startswith('*.'):
        base = pattern_host[2:]
        return host == base or host.endswith('.' + base)
    return host == pattern_host


def _path_matches(pattern_path, path):
    return re.fullmatch('.*'.join(re.escape(part) for part in pattern_path.split('*')), path, re.S) is not None


def match(url, sites, user_sites=()):
    """('builtin', site id) | ('user', site) | None for one frame URL."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ('http', 'https') or not host:
        return None
    path = parts.path or '/'
    if parts.scheme == 'https':
        for site in sites:
            for pattern in site['matches']:
                pattern_host, pattern_path = check_pattern(pattern)
                if _host_matches(pattern_host, host) and _path_matches(pattern_path, path):
                    return ('builtin', site['id'])
    own = parts.scheme + '://' + (('[' + host + ']') if ':' in host else host)
    for value in list(user_sites)[:MAX_USER_SITES]:
        if user_site(value) == own:
            return ('user', own)
    return None
