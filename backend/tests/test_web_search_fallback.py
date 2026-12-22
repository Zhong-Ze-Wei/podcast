import pytest
from app.services import web_search


def test_fallback_uses_actual_search_sources_not_generated_answer(monkeypatch):
    monkeypatch.setenv('AIPING_SEARCH_FALLBACK', '1')
    def unavailable(*args, **kwargs):
        raise RuntimeError('upstream unavailable')
    monkeypatch.setattr('tavily.TavilyClient.search', unavailable)
    class Client:
        def __init__(self, **kwargs):
            assert kwargs['model'] == 'DeepSeek-V4.1-Flash-1017'
        def chat(self, messages, **kwargs):
            assert kwargs['web_search'] is True
            return {'content': 'Generated answer is not evidence', 'search_sources': [
                {'url': 'https://example.com/source', 'title': 'Source', 'snippet': 'Retrieved excerpt'},
                {'url': 'https://example.com/source', 'title': 'Duplicate', 'snippet': 'Duplicate'},
            ]}
        def close(self):
            pass
    monkeypatch.setattr(web_search, 'LLMClient', Client)
    results = web_search.search_web('query', {'enabled': True, 'api_keys': ['test']})
    assert len(results) == 1
    assert results[0]['content'] == 'Retrieved excerpt'


def test_domain_filtered_search_does_not_silently_broaden(monkeypatch):
    monkeypatch.setenv('AIPING_SEARCH_FALLBACK', '1')
    monkeypatch.setattr('tavily.TavilyClient.search', lambda *a, **k: {'results': []})
    with pytest.raises(ValueError, match='domain-filtered'):
        web_search.search_web('query', {'enabled': True, 'api_keys': ['test'], 'include_domains': ['example.com']})
