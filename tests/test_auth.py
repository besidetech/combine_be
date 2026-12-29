from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient
import jwt
from pydantic import SecretStr, ValidationError
import pytest

from app import auth
from app.config import settings
from app.config import Settings
from app.main import app


def test_signature_issuer_expiry_and_authorized_party(monkeypatch):
    private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    monkeypatch.setattr(auth,'jwks_client',lambda:SimpleNamespace(get_signing_key_from_jwt=lambda _:SimpleNamespace(key=private.public_key())))
    now=datetime.now(timezone.utc)
    claims={'sub':'test-user','preferred_username':'test','iss':settings.issuer,'iat':now,'exp':now+timedelta(minutes=5),'azp':'combine','aud':'account'}
    assert auth.decode(jwt.encode(claims,private,algorithm='RS256')).sub=='test-user'
    for changes in [{'iss':'https://wrong-issuer.test'},{'azp':'electro-fe'},{'azp':'electro-api'},{'azp':'unrelated-client'},{'exp':now-timedelta(minutes=1)},{'sub':None}]:
        with pytest.raises(HTTPException) as error:
            auth.decode(jwt.encode(claims|changes,private,algorithm='RS256'))
        assert error.value.status_code==401
    with pytest.raises(HTTPException):
        auth.decode(jwt.encode(claims,'not-a-public-key-that-is-at-least-32-bytes',algorithm='HS256'))


@pytest.fixture
def local_auth(monkeypatch):
    app.dependency_overrides.clear()
    monkeypatch.setattr(settings, 'auth_mode', 'local')
    monkeypatch.setattr(settings, 'local_auth_secret', SecretStr('local-auth-test-key-with-at-least-32-characters'))
    def no_keycloak():
        raise AssertionError('Il login locale non deve contattare Keycloak')
    monkeypatch.setattr(auth, 'jwks_client', no_keycloak)
    with TestClient(app) as client:
        yield client


def test_local_login_and_protected_identity(local_auth):
    assert local_auth.get('/api/v1/auth/config').json() == {'mode': 'local'}
    assert local_auth.get('/api/v1/me').status_code == 401
    for username, password in [('admin', 'wrong'), ('wrong', 'admin'), ('à', 'à')]:
        assert local_auth.post('/api/v1/auth/login', json={'username': username, 'password': password}).status_code == 401
    response = local_auth.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert response.status_code == 200
    data = response.json()
    assert data['provider'] == 'local'
    assert data['expires_in'] == 8 * 60 * 60
    response = local_auth.get('/api/v1/me', headers={'Authorization': f"Bearer {data['access_token']}"})
    assert response.status_code == 200
    assert response.json() == {'sub': auth.LOCAL_SUBJECT, 'username': 'admin', 'roles': ['admin']}
    assert local_auth.get('/api/v1/me', headers={'Authorization': 'Bearer admin'}).status_code == 401


def test_local_tokens_reject_expiry_signature_audience_and_subject(local_auth):
    token = local_auth.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'}).json()['access_token']
    secret = settings.local_auth_secret.get_secret_value()
    claims = jwt.decode(token, secret, algorithms=['HS256'], audience=auth.LOCAL_AUDIENCE)
    for changes in [{'exp': datetime.now(timezone.utc)-timedelta(minutes=1)}, {'aud': 'another-api'}, {'iss': 'another-issuer'}, {'sub': 'another-user'}]:
        invalid = jwt.encode(claims | changes, secret, algorithm='HS256')
        assert local_auth.get('/api/v1/me', headers={'Authorization': f'Bearer {invalid}'}).status_code == 401
    forged = jwt.encode(claims, 'another-signing-secret-with-at-least-32-characters', algorithm='HS256')
    assert local_auth.get('/api/v1/me', headers={'Authorization': f'Bearer {forged}'}).status_code == 401


def test_local_login_disabled_when_keycloak_is_restored(local_auth, monkeypatch):
    token = local_auth.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'}).json()['access_token']
    monkeypatch.setattr(settings, 'auth_mode', 'keycloak')
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(auth, 'jwks_client', lambda: SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=private.public_key())))
    configuration=local_auth.get('/api/v1/auth/config').json()
    assert configuration['mode'] == 'keycloak'
    assert configuration['client_id'] == settings.keycloak_frontend_client_id
    assert local_auth.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 404
    assert local_auth.get('/api/v1/me', headers={'Authorization': f'Bearer {token}'}).status_code == 401


def test_local_mode_requires_a_signing_secret():
    with pytest.raises(ValidationError, match='LOCAL_AUTH_SECRET'):
        Settings(_env_file=None, auth_mode='local', local_auth_secret='short')
