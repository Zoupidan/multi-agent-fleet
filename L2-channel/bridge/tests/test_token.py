"""B1: token source order, and the boundary claim is honest."""
from __future__ import annotations

import os
import stat

import pytest

import config


def test_credential_directory_wins(bridge, monkeypatch, tmp_path):
    cred = tmp_path / "creds"
    cred.mkdir()
    (cred / config.TOKEN_CREDENTIAL_ID).write_text("FROM-CRED")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(cred))
    assert config.token() == "FROM-CRED"


def test_env_token_used_when_no_credential(bridge, monkeypatch):
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setenv("TG_TOKEN", "FROM-ENV")
    assert config.token() == "FROM-ENV"


def test_world_readable_token_file_is_refused(bridge, monkeypatch, tmp_path):
    """POSIX-only check; on Windows chmod is a no-op and the code says so."""
    if os.name == "nt":
        pytest.skip("chmod 0600 is not enforceable on Windows; see config.token()")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.delenv("TG_TOKEN", raising=False)
    path = tmp_path / ".token"
    path.write_text("SECRET")
    os.chmod(path, 0o644)
    monkeypatch.setattr(config, "TOKEN_FILE", str(path))
    with pytest.raises(config.ConfigError) as exc:
        config.token()
    assert "0600" in str(exc.value)


def test_0600_token_file_loads(bridge, monkeypatch, tmp_path):
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.delenv("TG_TOKEN", raising=False)
    path = tmp_path / ".token"
    path.write_text("SECRET")
    if os.name != "nt":
        os.chmod(path, 0o600)
    monkeypatch.setattr(config, "TOKEN_FILE", str(path))
    assert config.token() == "SECRET"


def test_missing_token_names_both_ways_to_provide_it(bridge, monkeypatch, tmp_path):
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.delenv("TG_TOKEN", raising=False)
    monkeypatch.setattr(config, "TOKEN_FILE", str(tmp_path / "absent"))
    with pytest.raises(config.ConfigError) as exc:
        config.token()
    assert "LoadCredential" in str(exc.value)


def test_boundary_is_reported_not_asserted(bridge, monkeypatch, tmp_path):
    """doctor must say `none` when 0600 is all there is.

    A test that asserted a boundary would be asserting a lie; this one asserts
    the code admits there is no boundary.
    """
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    path = tmp_path / ".token"
    path.write_text("SECRET")
    os.chmod(path, 0o600)
    monkeypatch.setattr(config, "TOKEN_FILE", str(path))
    assert config.describe_boundary() == config.BOUNDARY_NONE


def test_ttl_zero_is_rejected(bridge):
    """Guard against re-introducing a non-expiring claim via config edit.

    `CLAIM_TTL_SECONDS=0` must fail where it is read, not silently restore the
    pre-fix "claim never expires" behaviour.
    """
    import pytest
    assert bridge.validate_ttl(900) == 900
    with pytest.raises(bridge.ConfigError) as exc:
        bridge.validate_ttl(0)
    assert "CLAIM_TTL_SECONDS" in str(exc.value)
