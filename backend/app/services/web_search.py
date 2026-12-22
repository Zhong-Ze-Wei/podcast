"""Tavily search with a server-side, official DeepSeek search fallback."""
import os

from .credentials import resolve_api_key
from .llm_client import LLMClient


def search_web(query, config, limit=5):
    from tavily import TavilyClient

    keys = config.get('api_keys') or []
    if not config.get('enabled') or not keys:
        return []
    try:
        response = TavilyClient(api_key=resolve_api_key(keys[0], 'tavily')).search(
            query=query, max_results=limit, search_depth=config.get('search_depth', 'basic'),
            include_raw_content=False, include_domains=config.get('include_domains', []),
            exclude_domains=config.get('exclude_domains', []))
        if response.get('results'):
            return response['results']
    except Exception:
        if not os.getenv('AIPING_SEARCH_FALLBACK') == '1':
            raise
    if os.getenv('AIPING_SEARCH_FALLBACK') != '1':
        return []
    # Domain filtering must never silently disappear on fallback.
    if config.get('include_domains') or config.get('exclude_domains'):
        raise ValueError('Tavily search unavailable; domain-filtered search cannot fall back')
    client = LLMClient(base_url='https://aiping.cn/api/v1', api_key='env:AIPING_API_KEY',
                       model='DeepSeek-V4.1-Flash-1017')
    try:
        result = client.chat([{'role': 'user', 'content': '请联网检索以下问题，简要回答并引用来源：' + query}],
                             max_tokens=2048, web_search=True)
    finally:
        client.close()
    seen = set()
    results = []
    for source in result.get('search_sources', []):
        url = source.get('url', '')
        if not url.startswith(('https://', 'http://')) or url in seen:
            continue
        seen.add(url)
        # Only upstream search excerpts are evidence; generated prose is not a snippet.
        results.append({'url': url, 'title': source.get('title') or url,
                        'content': source.get('snippet') or '', 'search_provider': 'deepseek'})
    if not results:
        raise ValueError('DeepSeek returned no verified web search results')
    return results[:limit]
