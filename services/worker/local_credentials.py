"""Creator-owned Android signing material stored on-device and in the OS credential vault."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException, UploadFile

SERVICE_NAME = "NEXORA Android signing"


def _account_key(owner_id: str, project_id: str) -> str:
    return f"{owner_id}:{project_id}"


def _credential_dir(owner_id: str, project_id: str) -> Path:
    root = Path(os.environ.get(
        "NEXORA_LOCAL_AGENT_DATA",
        str(Path.home() / ".nexora-local-agent"),
    )).expanduser().resolve()
    digest = hashlib.sha256(_account_key(owner_id, project_id).encode("utf-8")).hexdigest()
    path = root / "secure-credentials" / digest
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _metadata_path(owner_id: str, project_id: str) -> Path:
    return _credential_dir(owner_id, project_id) / "android-signing.json"


def _write_metadata(owner_id: str, project_id: str, metadata: dict[str, Any]) -> None:
    path = _metadata_path(owner_id, project_id)
    temporary = path.with_suffix(".json.tmp")
    try:
        temporary.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise HTTPException(500, "NEXORA could not save the local publishing configuration.") from exc


def _read_metadata(owner_id: str, project_id: str) -> dict[str, Any]:
    path = _metadata_path(owner_id, project_id)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Invalid signing metadata")
        return payload
    except FileNotFoundError:
        raise HTTPException(409, "Configure and validate Android release signing before creating a release APK or AAB.")
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(500, "The local Android signing configuration is unreadable.") from exc


def _keyring():
    try:
        import keyring
        backend = keyring.get_keyring()
        if getattr(backend, "priority", 0) <= 0:
            raise HTTPException(
                503,
                "This computer has no secure operating-system credential vault configured. Set up Windows Credential Manager, macOS Keychain or a Linux Secret Service keyring.",
            )
        return keyring
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "NEXORA could not access the operating-system credential vault.") from exc


def _keytool_path() -> str:
    found = shutil.which("keytool")
    if found:
        return found
    java_home = os.environ.get("JAVA_HOME", "").strip()
    if java_home:
        for candidate in (Path(java_home) / "bin" / "keytool", Path(java_home) / "bin" / "keytool.exe"):
            if candidate.is_file():
                return str(candidate)
    raise HTTPException(503, "Java keytool is required to validate Android signing details. Install JDK 17 and reconnect your computer.")


def validate_android_signing_file(keystore_path: str, alias: str, password: str) -> Path:
    candidate = Path(str(keystore_path or "").strip()).expanduser()
    if not candidate.is_absolute():
        raise HTTPException(422, "Choose an Android keystore file on this computer.")
    if candidate.is_symlink():
        raise HTTPException(403, "Symbolic-link keystore files are not accepted.")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(422, "The selected Android keystore file cannot be found on this computer.") from exc
    if not resolved.is_file():
        raise HTTPException(422, "The selected Android signing keystore must be a regular local file.")
    if resolved.stat().st_size > 20 * 1024 * 1024:
        raise HTTPException(413, "The selected keystore is unexpectedly large; check that you selected the keystore file.")
    clean_alias = str(alias or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", clean_alias):
        raise HTTPException(422, "Enter a valid signing key alias.")
    if not password or len(password) > 512:
        raise HTTPException(422, "Enter the Android keystore password.")

    env = os.environ.copy()
    env["NEXORA_KEYSTORE_VALIDATION_PASSWORD"] = password
    try:
        result = subprocess.run(
            [
                _keytool_path(), "-list", "-keystore", str(resolved),
                "-storepass:env", "NEXORA_KEYSTORE_VALIDATION_PASSWORD",
                "-alias", clean_alias,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
            shell=False,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "Android keystore validation timed out.") from exc
    except OSError as exc:
        raise HTTPException(503, "NEXORA could not run Java keytool to validate the signing details.") from exc
    finally:
        env.pop("NEXORA_KEYSTORE_VALIDATION_PASSWORD", None)
    if result.returncode != 0:
        raise HTTPException(422, "The keystore password or key alias is incorrect, or the keystore is unsupported.")
    return resolved


def _store_signing_password(owner_id: str, project_id: str, password: str) -> None:
    try:
        _keyring().set_password(SERVICE_NAME, _account_key(owner_id, project_id), json.dumps({"keystore_password": password}))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "NEXORA could not save the signing password in this computer's secure credential vault.") from exc


def save_android_signing_credentials(folder: Path, owner_id: str, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    path = validate_android_signing_file(
        str(payload.get("keystore_path") or ""),
        str(payload.get("key_alias") or ""),
        str(payload.get("keystore_password") or ""),
    )
    alias = str(payload["key_alias"]).strip()
    _store_signing_password(owner_id, project_id, str(payload["keystore_password"]))
    _write_metadata(owner_id, project_id, {
        "schema_version": 1,
        "android": {
            "configured": True,
            "keystore_path": str(path),
            "key_alias": alias,
            "credential_storage": "operating_system_vault",
            "configured_at": datetime.now(timezone.utc).isoformat(),
            "managed_keystore_copy": False,
        },
    })
    return {
        "configured": True,
        "key_alias": alias,
        "credential_storage": "operating_system_vault",
        "password_saved": True,
        "password_exposed": False,
    }


def get_android_signing_credentials(folder: Path, owner_id: str, project_id: str) -> dict[str, str]:
    metadata = _read_metadata(owner_id, project_id)
    android = metadata.get("android", {})
    path = Path(str(android.get("keystore_path") or ""))
    alias = str(android.get("key_alias") or "")
    if not android.get("configured") or not path.is_file():
        raise HTTPException(409, "The configured Android keystore is missing. Reconfigure release signing in Publishing Setup.")
    try:
        saved = _keyring().get_password(SERVICE_NAME, _account_key(owner_id, project_id))
        secret = json.loads(saved) if saved else {}
        password = str(secret.get("keystore_password") or "")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "NEXORA could not read the signing password from this computer's secure vault.") from exc
    if not password:
        raise HTTPException(409, "The Android signing password is not available in the operating-system vault. Reconfigure release signing.")
    return {"path": str(path), "alias": alias, "password": password}


def android_signing_status(folder: Path, owner_id: str, project_id: str) -> dict[str, Any]:
    try:
        android = _read_metadata(owner_id, project_id).get("android", {})
    except HTTPException as exc:
        if exc.status_code == 409:
            return {"configured": False, "keystore_filename": None, "key_alias": "", "password_exposed": False}
        raise
    path = Path(str(android.get("keystore_path") or ""))
    configured = bool(android.get("configured") and path.is_file())
    return {
        "configured": configured,
        "keystore_filename": path.name if configured else None,
        "key_alias": str(android.get("key_alias") or "") if configured else "",
        "credential_storage": android.get("credential_storage", "operating_system_vault"),
        "password_exposed": False,
    }


def delete_android_signing_credentials(folder: Path, owner_id: str, project_id: str) -> dict[str, Any]:
    keyring = _keyring()
    try:
        keyring.delete_password(SERVICE_NAME, _account_key(owner_id, project_id))
    except Exception:
        pass
    path = _metadata_path(owner_id, project_id)
    try:
        metadata = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        android = metadata.get("android", {})
        keystore_path = Path(str(android.get("keystore_path") or ""))
        managed_dir = _credential_dir(owner_id, project_id).resolve()
        try:
            resolved = keystore_path.resolve(strict=True)
            if android.get("managed_keystore_copy") and managed_dir in resolved.parents and resolved.is_file():
                resolved.unlink(missing_ok=True)
        except OSError:
            pass
        path.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(500, "NEXORA could not remove the local signing configuration.") from exc
    return {"configured": False, "password_deleted_from_vault": True}


async def save_android_signing_upload(
    folder: Path,
    owner_id: str,
    project_id: str,
    upload: UploadFile,
    key_alias: str,
    keystore_password: str,
) -> dict[str, Any]:
    """Save a creator-supplied keystore outside the game and its backup/export tree."""
    filename = Path(str(upload.filename or "android-signing.jks")).name
    suffix = Path(filename).suffix.lower()
    if suffix not in {".jks", ".keystore"}:
        raise HTTPException(415, "Upload a Java Android keystore file ending in .jks or .keystore.")
    raw = await upload.read(20 * 1024 * 1024 + 1)
    if not raw or len(raw) > 20 * 1024 * 1024:
        raise HTTPException(413, "The Android keystore file must be between 1 byte and 20 MiB.")

    directory = _credential_dir(owner_id, project_id)
    target = directory / ("android-signing" + suffix)
    temporary = directory / (".android-signing-" + os.urandom(8).hex() + suffix)
    try:
        temporary.write_bytes(raw)
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        validate_android_signing_file(str(temporary), key_alias, keystore_password)
        temporary.replace(target)
    except HTTPException:
        temporary.unlink(missing_ok=True)
        raise
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise HTTPException(500, "NEXORA could not store the keystore securely on this computer.") from exc
    finally:
        raw = b""
        await upload.close()

    try:
        _store_signing_password(owner_id, project_id, keystore_password)
        _write_metadata(owner_id, project_id, {
            "schema_version": 1,
            "android": {
                "configured": True,
                "keystore_path": str(target),
                "key_alias": str(key_alias).strip(),
                "credential_storage": "local_keystore_and_operating_system_vault",
                "configured_at": datetime.now(timezone.utc).isoformat(),
                "managed_keystore_copy": True,
            },
        })
    except Exception:
        target.unlink(missing_ok=True)
        try:
            _keyring().delete_password(SERVICE_NAME, _account_key(owner_id, project_id))
        except Exception:
            pass
        raise
    return {
        "configured": True,
        "keystore_filename": target.name,
        "key_alias": str(key_alias).strip(),
        "credential_storage": "local_keystore_and_operating_system_vault",
        "password_saved": True,
        "password_exposed": False,
    }
