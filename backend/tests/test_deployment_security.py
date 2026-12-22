from types import SimpleNamespace

import pytest

from app.api.settings import mask_api_key
from app.services.credentials import resolve_api_key
from app.services.llm_client import LLMClient


@pytest.mark.parametrize('model,provider', [('DeepSeek-V4.1-Flash-1017', 'DeepSeek'), ('GLM-5.3-Flash', '智谱')])
def test_official_provider_is_pinned_for_chat_and_stream(monkeypatch, model, provider):
    monkeypatch.setenv('AIPING_OFFICIAL_ONLY', '1')
    monkeypatch.setenv('AIPING_API_KEY', 'secret-test-value')
    monkeypatch.setenv('LLM_DISABLE_THINKING', '1')
    client = LLMClient(base_url='https://aiping.cn/api/v1', api_key='env:AIPING_API_KEY', model=model)
    calls = []
    def create(**kwargs):
        calls.append(kwargs)
        if kwargs.get('stream'):
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='OK'))])])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='OK'), finish_reason='stop')], usage=None)
    monkeypatch.setattr(client.client.chat.completions, 'create', create)
    assert client.chat([{'role': 'user', 'content': 'hi'}])['content'] == 'OK'
    assert ''.join(client.chat_stream([{'role': 'user', 'content': 'hi'}])) == 'OK'
    assert client.api_key == 'secret-test-value'
    for call in calls:
        assert call['extra_body']['provider'] == {'only': [provider], 'allow_fallbacks': False}
        assert call['extra_body']['thinking'] == {'type': 'disabled'}
    client.close()


@pytest.mark.parametrize('url', ['http://aiping.cn/api/v1', 'https://example.com/api/v1', 'https://aiping.cn.evil.test/api/v1', 'https://aiping.cn/api/other'])
def test_server_key_cannot_be_sent_to_another_endpoint(monkeypatch, url):
    monkeypatch.setenv('AIPING_API_KEY', 'server-only')
    with pytest.raises(ValueError):
        resolve_api_key('env:AIPING_API_KEY', 'aiping', url)


def test_unknown_environment_secrets_and_short_keys_are_not_exposed(monkeypatch):
    monkeypatch.setenv('JWT_SECRET', 'private')
    with pytest.raises(ValueError):
        resolve_api_key('env:JWT_SECRET', 'tavily')
    assert mask_api_key('short') != 'short'
    assert mask_api_key('env:AIPING_API_KEY') == '...'
