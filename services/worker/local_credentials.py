"""Creator-owned signing credentials stored in the operating-system vault."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from fastapi import HTTPException, UploadFile


SERVICE_NAME = "NEXORA Android signing"


def _account_key(owner_id: str, project_id: str) -> str:
    return f"{owner_id}:{project_id}"


def _keyring():
    try:
        import keyring
        backend = keyring.get_keyring()
        if getattr(backend, "priority", 0) <= 0:
            raise HTTPException(503, "This computer has no secure operating-system credential vault configured. Set up Windows Credential Manager, macOS Keychain or a Linux Secret Service keyring.")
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
        candidates = [Path(java_home) / "bin" / "keytool", Path(java_home) / "bin" / "keytool.exe"]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    raise HTTPException(503, "Java keytool is required to validate Android signing details. Install JDK 17 and reconnect your computer.")


def validate_android_signing_file(keystore_path: str, alias: str, password: str) -> Path:
    raw = str(keystore_path or "").strip()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise HTTPException(422, "Choose the absolute path of an existing Android keystore file on this computer.")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(422, "The selected Android keystore file cannot be found on this computer.") from exc
    if not resolved.is_file() or resolved.is_symlink():
        raise HTTPException(422, "The selected Android signing keystore must be a regular local file.")
    if resolved.stat().st_size > 20 * 1024 * 1024:
        raise HTTPException(413, "The selected keystore is unexpectedly large; check that you selected the keystore file.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", str(alias or "").strip()):
        raise HTTPException(422, "Enter a valid signing key alias.")
    if not password or len(password) > 512:
        raise HTTPException(422, "Enter the Android keystore password.")
    keytool = _keytool_path()
    env = os.environ.copy()
    env["NEXORA_KEYSTORE_VALIDATION_PASSWORD"] = password
    try:
        result = subprocess.run(
            [keytool, "-list", "-keystore", str(resolved), "-storepass:env", "NEXORA_KEYSTORE_VALIDATION_PASSWORD", "-alias", alias.strip()],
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
        # Do not reflect keytool output: it can contain local paths and other
        # diagnostic details that should not be copied into the hosted logs.
        raise HTTPException(422, "The keystore password or key alias is incorrect, or the keystore is unsupported.")
    return resolved


def save_android_signing_credentials(folder: Path, owner_id: str, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    path = validate_android_signing_file(
        str(payload.get("keystore_path") or ""),
        str(payload.get("key_alias") or ""),
        str(payload.get("keystore_password") or ""),
    )
    password = str(payload["keystore_password"])
    account = _account_key(owner_id, project_id)
    vault = _keyring()
    try:
        vault.set_password(SERVICE_NAME, account, json.dumps({"keystore_password": password}))
    except Exception as exc:
        raise HTTPException(503, "NEXORA could not save the signing password in this computer's secure credential vault.") from exc

    metadata = {
        "schema_version": 1,
        "android": {
            "configured": True,
            "keystore_path": str(path),
            "key_alias": str(payload["key_alias"]).strip(),
            "credential_storage": "operating_system_vault",
        },
    }
    config = folder / ".nexora" / "publishing.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    temporary = config.with_suffix(".json.tmp")
    try:
        temporary.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        temporary.replace(config)
    except OSError as exc:
        try:
            vault.delete_password(SERVICE_NAME, account)
        except Exception:
            pass
        raise HTTPException(500, "NEXORA could not save the non-secret signing configuration.") from exc
    return {
        "configured": True,
        "keystore_path": str(path),
        "key_alias": str(payload["key_alias"]).strip(),
        "credential_storage": "operating_system_vault",
        "password_saved": True,
    }


def get_android_signing_credentials(folder: Path, owner_id: str, project_id: str) -> dict[str, str]:
    config = folder / ".nexora" / "publishing.json"
    try:
        metadata = json.loads(config.read_text(encoding="utf-8"))
        android = metadata.get("android", {})
        path = Path(str(android.get("keystore_path") or ""))
        alias = str(android.get("key_alias") or "")
    except (OSError, ValueError, TypeError):
        raise HTTPException(409, "Configure and validate Android release signing before creating a release APK or AAB.")
    if not android.get("configured") or not path.is_file():
        raise HTTPException(409, "The configured Android keystore is missing. Reconfigure release signing in Publishing Setup.")
    vault = _keyring()
    try:
        saved = vault.get_password(SERVICE_NAME, _account_key(owner_id, project_id))
        secret = json.loads(saved) if saved else {}
        password = str(secret.get("keystore_password") or "")
    except Exception as exc:
        raise HTTPException(503, "NEXORA could not read the signing password from this computer's secure vault.") from exc
    if not password:
        raise HTTPException(409, "The Android signing password is not available in the operating-system vault. Reconfigure release signing.")
    return {"path": str(path), "alias": alias, "password": password}


def android_signing_status(folder: Path) -> dict[str, Any]:
    config = folder / ".nexora" / "publishing.json"
    try:
        android = json.loads(config.read_text(encoding="utf-8")).get("android", {})
    except (OSError, ValueError, TypeError):
        android = {}
    path = Path(str(android.get("keystore_path") or ""))
    return {
        "configured": bool(android.get("configured") and path.is_file()),
        "keystore_filename": path.name if path.is_file() else None,
        "key_alias": str(android.get("key_alias") or ""),
        "credential_storage": "operating_system_vault",
        "password_exposed": False,
    }


def delete_android_signing_credentials(folder: Path, owner_id: str, project_id: str) -> dict[str, Any]:
    vault = _keyring()
    try:
        vault.delete_password(SERVICE_NAME, _account_key(owner_id, project_id))
    except Exception:
        pass
    config = folder / ".nexora" / "publishing.json"
    try:
        metadata = json.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
        android = metadata.get("android", {})
        keystore_path = Path(str(android.get("keystore_path") or ""))
        if keystore_path.is_file():
            keystore_path.unlink(missing_ok=True)
        metadata.pop("android", None)
        if metadata:
            temporary = config.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
            temporary.replace(config)
        else:
            config.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(500, "NEXORA could not remove the local signing configuration.") from exc
    return {"configured": False, "password_deleted_from_vault": True}


async def save_android_signing_upload(folder: Path, owner_id: str, project_id: str,
                                      upload: UploadFile, key_alias: str,
                                      keystore_password: str) -> dict[str, Any]:
    """Store a creator-supplied keystore locally and keep its password in OS keyring."""
    filename = Path(str(upload.filename or "android-signing.jks")).name
    suffix = Path(filename).suffix.lower()
    if suffix not in {".jks", ".keystore"}:
        raise HTTPException(415, "Upload a Java Android keystore file ending in .jks or .keystore.")
    raw = await upload.read(20 * 1024 * 1024 + 1)
    if not raw or len(raw) > 20 * 1024 * 1024:
        raise HTTPException(413, "The Android keystore file must be between 1 byte and 20 MiB.")
    root = Path(os.environ.get("NEXORA_LOCAL_AGENT_DATA", str(Path.home() / ".nexora-local-agent"))).expanduser().resolve()
    account_hash = hashlib.sha256(_account_key(owner_id, project_id).encode("utf-8")).hexdigest()
    credential_dir = root / "secure-credentials" / account_hash
    credential_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(credential_dir, 0o700)
    except OSError:
        pass
    target = credential_dir / ("android-signing" + suffix)
    temporary = credential_dir / (".android-signing-" + os.urandom(8).hex() + suffix)
    try:
        temporary.write_bytes(raw)
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        validated = validate_android_signing_file(str(temporary), key_alias, keystore_password)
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

    vault = _keyring()
    account = _account_key(owner_id, project_id)
    try:
        vault.set_password(SERVICE_NAME, account, json.dumps({"keystore_password": keystore_password}))
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(503, "NEXORA could not save the signing password in this computer's secure credential vault.") from exc

    metadata = {
        "schema_version": 1,
        "android": {
            "configured": True,
            "keystore_path": str(target),
            "key_alias": str(key_alias).strip(),
            "credential_storage": "local_keystore_and_operating_system_vault",
            "configured_at": datetime.now(timezone.utc).isoformat(),
        },
    }
    config = folder / ".nexora" / "publishing.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    staging = config.with_suffix(".json.tmp")
    try:
        staging.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        staging.replace(config)
    except OSError as exc:
        target.unlink(missing_ok=True)
        try:
            vault.delete_password(SERVICE_NAME, account)
        except Exception:
            pass
        raise HTTPException(500, "NEXORA could not save the non-secret publishing configuration.") from exc
    return {
        "configured": True,
        "keystore_filename": target.name,
        "key_alias": str(key_alias).strip(),
        "credential_storage": "local_keystore_and_operating_system_vault",
        "password_saved": True,
        "password_exposed": False,
    }
