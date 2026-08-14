"""
密钥加密存储（工单 03）。

职责：
- Fernet 加密密钥自动生成，存放于数据目录下独立隐藏文件（.gitignore 已排除）
- Provider 密钥的加密与解密
- 加密密钥文件缺失 / 密文损坏时给出明确错误，引导用户重填密钥，不做静默降级

测试隔离：环境变量 VA_SECRET_KEY_FILE 可覆盖密钥文件路径（与 VA_DB_PATH 同理）。
"""
import logging
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

#: 密钥文件默认名（数据目录下的独立隐藏文件）
SECRET_KEY_FILENAME = ".secret_key"


class SecretStoreError(Exception):
    """密钥加解密失败（密文损坏、密钥不匹配等）。"""


class SecretKeyMissingError(SecretStoreError):
    """加密密钥文件缺失：已存密文无法解密，需引导用户重填密钥。"""


def get_secret_key_path() -> Path:
    """加密密钥文件路径；每次调用读取环境变量以便测试隔离。"""
    override = os.environ.get("VA_SECRET_KEY_FILE")
    if override:
        return Path(override)
    from ..database import DB_DIR

    return DB_DIR / SECRET_KEY_FILENAME


def _read_key_file() -> bytes:
    path = get_secret_key_path()
    if not path.exists():
        raise SecretKeyMissingError(
            f"加密密钥文件缺失：{path}。已加密存储的 Provider 密钥无法解密，"
            "请在设置页重新填写 Provider 密钥。"
        )
    key = path.read_bytes().strip()
    if not key:
        raise SecretKeyMissingError(
            f"加密密钥文件内容为空：{path}。请在设置页重新填写 Provider 密钥。"
        )
    return key


def _load_or_create_key() -> bytes:
    """读取加密密钥；首次使用时自动生成并写入独立隐藏文件。"""
    path = get_secret_key_path()
    if path.exists():
        return _read_key_file()
    key = Fernet.generate_key()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(key)
    try:
        os.chmod(path, 0o600)
    except OSError:  # Windows 等平台权限设置不保证可用
        pass
    logger.info(f"Generated encryption key file at {path}")
    return key


def _fernet() -> Fernet:
    return Fernet(_load_or_create_key())


def encrypt_secret(plaintext: str) -> str:
    """加密明文密钥；空值原样返回。首次调用自动生成密钥文件。"""
    if not plaintext:
        return plaintext or ""
    token = _fernet().encrypt(plaintext.encode("utf-8"))
    return token.decode("ascii")


def decrypt_secret(token: str) -> str:
    """
    解密密文。

    Raises:
        SecretKeyMissingError: 加密密钥文件缺失（明确引导重填密钥）。
        SecretStoreError: 密文损坏或与当前密钥不匹配。
    """
    if not token:
        return token or ""
    key = _read_key_file()
    try:
        return Fernet(key).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as e:
        raise SecretStoreError(
            "密钥解密失败：存储的密文与当前加密密钥不匹配（密钥文件可能已被更换）。"
            "请在设置页重新填写 Provider 密钥。"
        ) from e


def looks_like_token(value: str) -> bool:
    """粗判一个值是否已是 Fernet 密文（用于区分存量明文）。"""
    return bool(value) and value.startswith("gAAAAA") and len(value) >= 100


def _is_sensitive_field(key: str) -> bool:
    normalized = key.lower()
    return normalized in {"api_key", "password", "secret", "token"} or normalized.endswith(
        ("_api_key", "_password", "_secret", "_token")
    )


def redact_sensitive_fields(value: Any, key: str = "") -> Any:
    """Return a recursively redacted copy safe for display or conversation.

    This is deliberately field-name based: callers can pass structured Setting,
    tool-argument, or tool-result payloads without ever decrypting stored values.
    """
    if _is_sensitive_field(key):
        return "***" if value else ""
    if isinstance(value, dict):
        return {
            item_key: redact_sensitive_fields(item, str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_sensitive_fields(item) for item in value]
    return value
