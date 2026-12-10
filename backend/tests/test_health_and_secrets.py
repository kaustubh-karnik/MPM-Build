import pytest


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_readyz_without_redis(client):
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": True, "redis": True}


def test_readyz_reports_unreachable_redis(client, monkeypatch):
    from app.core.settings import reset_mpm_settings_cache

    monkeypatch.setenv("MPM_REDIS_URL", "redis://127.0.0.1:1/0")
    reset_mpm_settings_cache()
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["redis"] is False


def test_system_status_requires_login(client):
    assert client.get("/api/system/status").status_code == 401


def test_system_status(admin_client):
    body = admin_client.get("/api/system/status").json()
    assert body["database"]["ok"] is True
    assert body["database"]["backend"] == "sqlite"
    assert body["redis"]["configured"] is False


def test_secret_round_trip_and_generated_key(mpm_env):
    from app.core.secrets import decrypt_secret, encrypt_secret

    ciphertext = encrypt_secret("sk-live-1234567890abcd")
    assert "sk-live" not in ciphertext
    assert decrypt_secret(ciphertext) == "sk-live-1234567890abcd"
    assert (mpm_env / "master.key").exists()


def test_secret_fails_cleanly_with_different_key(mpm_env, monkeypatch):
    from cryptography.fernet import Fernet

    from app.core import secrets
    from app.core.settings import reset_mpm_settings_cache

    ciphertext = secrets.encrypt_secret("value")
    monkeypatch.setenv("MPM_MASTER_KEY", Fernet.generate_key().decode())
    reset_mpm_settings_cache()
    secrets.reset_secrets_cache()
    with pytest.raises(secrets.SecretDecryptionError):
        secrets.decrypt_secret(ciphertext)


def test_invalid_master_key_message(mpm_env, monkeypatch):
    from app.core import secrets
    from app.core.settings import reset_mpm_settings_cache

    monkeypatch.setenv("MPM_MASTER_KEY", "not-a-key")
    reset_mpm_settings_cache()
    secrets.reset_secrets_cache()
    with pytest.raises(RuntimeError, match="MPM_MASTER_KEY"):
        secrets.encrypt_secret("value")


def test_mask_secret():
    from app.core.secrets import mask_secret

    assert mask_secret("sk-abcdefghijklmnop") == "sk-…mnop"
    assert mask_secret("short") == "•••••"


def test_migrations_match_models(mpm_env):
    """Fails if a model changes without a matching Alembic migration."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.db.models import Base
    from app.db.session import get_engine, run_migrations

    run_migrations()
    with get_engine().connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    assert diff == []
