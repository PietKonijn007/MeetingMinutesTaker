"""The keys stay out of the API and config.yaml, and encryption never fails silently."""

from __future__ import annotations

import asyncio
import os
import sqlite3

import pytest
import yaml
from cryptography.fernet import Fernet
from fastapi import FastAPI
from starlette.testclient import TestClient

from meeting_minutes.api import secrets
from meeting_minutes.api.routes.config import router
from meeting_minutes.backup import BackupError, run_backup
from meeting_minutes.config import AppConfig, EncryptionKeyError
from meeting_minutes.doctor import check_encryption_key
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.pipeline_jobs import is_permanent_error

KEY = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def no_keys_in_environment(monkeypatch):
    # setenv first, so that a key the code under test sets is also undone.
    for name in ("MM_ENCRYPTION_KEY", "MM_API_KEY"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


@pytest.fixture
def install(tmp_path, monkeypatch):
    """An API client whose config.yaml and .env are in ``tmp_path``."""
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text("log_level: INFO\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(secrets, "_project_env_path", lambda: tmp_path / ".env")
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def saved() -> dict:
    with open("config/config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def patch(client, **security):
    return client.patch("/api/config", json={"config": {"security": security}})


# --- keys in the API and config.yaml ------------------------------------------


def test_keys_from_the_environment_are_not_returned(install, monkeypatch):
    monkeypatch.setenv("MM_ENCRYPTION_KEY", KEY)
    monkeypatch.setenv("MM_API_KEY", "secret-api-key")

    for response in (install.get("/api/config"), patch(install, encryption_enabled=True)):
        assert response.status_code == 200
        assert KEY not in response.text and "secret-api-key" not in response.text
        assert response.json()["keys_set"] == {"encryption_key": True, "api_key": True}


def test_keys_count_without_a_security_section(monkeypatch):
    # .env is read after the config module is imported.
    monkeypatch.setenv("MM_API_KEY", "secret-api-key")
    assert AppConfig().security.api_key == "secret-api-key"


def test_saving_what_was_loaded_does_not_store_a_key(install, monkeypatch):
    monkeypatch.setenv("MM_ENCRYPTION_KEY", KEY)
    security = install.get("/api/config").json()["config"]["security"]

    assert patch(install, **{**security, "encryption_enabled": True}).status_code == 200
    assert saved()["security"] == {"encryption_enabled": True}


@pytest.mark.parametrize("field", ["encryption_key", "api_key"])
def test_a_key_is_refused_in_the_config(install, field):
    response = patch(install, **{field: KEY})
    assert response.status_code == 422
    assert "secrets/MM_" in response.json()["detail"]
    assert saved() == {"log_level": "INFO"}


def test_a_key_already_in_config_yaml_survives_a_save(install):
    with open("config/config.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump({"security": {"encryption_key": KEY}}, f)

    assert patch(install, encryption_enabled=True, encryption_key="").status_code == 200
    assert saved()["security"] == {"encryption_key": KEY, "encryption_enabled": True}


# --- setting the key ----------------------------------------------------------


def test_the_key_is_saved_in_dotenv_and_works_at_once(install, tmp_path):
    assert patch(install, encryption_enabled=True).status_code == 422
    assert saved() == {"log_level": "INFO"}

    response = install.put("/api/config/secrets/MM_ENCRYPTION_KEY", json={"value": KEY})
    assert response.json() == {"is_set": True, "restart_required": False}
    assert KEY in (tmp_path / ".env").read_text()
    assert patch(install, encryption_enabled=True).status_code == 200


def test_an_unusable_key_is_refused(install, tmp_path):
    response = install.put("/api/config/secrets/MM_ENCRYPTION_KEY", json={"value": "password"})
    assert response.status_code == 422
    assert not (tmp_path / ".env").exists()
    assert "MM_ENCRYPTION_KEY" not in os.environ


def test_the_key_cannot_be_removed_while_encryption_is_on(install):
    install.put("/api/config/secrets/MM_ENCRYPTION_KEY", json={"value": KEY})
    patch(install, encryption_enabled=True)
    assert install.delete("/api/config/secrets/MM_ENCRYPTION_KEY").status_code == 409

    patch(install, encryption_enabled=False)
    assert install.delete("/api/config/secrets/MM_ENCRYPTION_KEY").json()["removed"] is True


def test_other_settings_can_be_saved_while_the_key_is_missing(install):
    with open("config/config.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump({"security": {"encryption_enabled": True}}, f)
    response = install.patch("/api/config", json={"config": {"log_level": "DEBUG"}})
    assert response.status_code == 200


# --- encryption on without a usable key ---------------------------------------


@pytest.fixture(params=["", "not-a-fernet-key"], ids=["missing", "invalid"])
def broken(request, tmp_path):
    config = AppConfig(
        data_dir=str(tmp_path / "data"),
        storage={"sqlite_path": str(tmp_path / "meetings.db")},
        backup={"backup_dir": str(tmp_path / "backups")},
        security={"encryption_enabled": True, "encryption_key": request.param},
    )
    sqlite3.connect(tmp_path / "meetings.db").close()
    return config


@pytest.mark.parametrize("step", ["run_transcription", "run_generation"])
def test_the_pipeline_stops_before_it_writes(broken, tmp_path, step):
    with pytest.raises(EncryptionKeyError) as error:
        asyncio.run(getattr(PipelineOrchestrator(broken), step)("m-1"))
    # So it is shown to the user straight away instead of retried.
    assert is_permanent_error(error.value)
    assert not list((tmp_path / "data").rglob("*.json"))


def test_no_readable_backup_is_made(broken, tmp_path):
    with pytest.raises(BackupError, match="encryption key"):
        run_backup(broken, force=True)
    assert not (tmp_path / "backups").exists()


def test_doctor_reports_it(broken):
    assert check_encryption_key(broken).status == "fail"
    broken.security.encryption_key = KEY
    assert check_encryption_key(broken).status == "ok"
    broken.security.encryption_enabled = False
    assert check_encryption_key(broken).status == "ok"
