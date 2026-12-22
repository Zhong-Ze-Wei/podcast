"""Resolve named server secrets only for their intended upstream service."""
import os
from urllib.parse import urlsplit


def resolve_api_key(value, service, base_url=None):
    if not value or not value.startswith('env:'):
        return value or ''
    allowed = {'aiping': 'AIPING_API_KEY', 'tavily': 'TAVILY_API_KEY'}
    name = value[4:]
    if allowed.get(service) != name:
        raise ValueError('Unsupported server credential reference')
    if service == 'aiping':
        url = urlsplit(base_url or '')
        if url.scheme != 'https' or url.netloc != 'aiping.cn' or url.path.rstrip('/') != '/api/v1' or url.query or url.fragment:
            raise ValueError('Aiping server credentials require https://aiping.cn/api/v1')
    key = os.getenv(name, '')
    if not key:
        raise ValueError(f'Server credential {name} is not configured')
    return key
