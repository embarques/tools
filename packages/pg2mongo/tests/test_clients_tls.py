from types import SimpleNamespace
from unittest.mock import Mock

import certifi
import pytest
from pg2mongo import clients


@pytest.mark.parametrize('uri,expect_bundle', [
    ('mongodb+srv://example.invalid/', True),
    ('mongodb://localhost/?tls=true', True),
    ('mongodb://localhost/', False),
    ('mongodb+srv://example.invalid/?tls=false', False),
    ('mongodb://localhost/?tls=true&tlsCAFile=/custom/ca.pem', False),
])
def test_mongo_tls_uses_trusted_bundle_without_overriding_explicit_ca(monkeypatch, uri, expect_bundle):
    factory = Mock()
    monkeypatch.setattr(clients, 'MongoClient', factory)
    settings = SimpleNamespace(mongo=SimpleNamespace(build_uri=lambda: uri, db='test'))
    clients.connect_mongo(settings)
    options = factory.call_args.kwargs
    assert options.get('tlsCAFile') == (certifi.where() if expect_bundle else None)
    assert 'tlsAllowInvalidCertificates' not in options
