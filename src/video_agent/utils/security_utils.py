"""
Security utilities for API key management, input validation, and sensitive data protection.
"""

import os
import re
import hashlib
import secrets
import logging
from collections.abc import Mapping
from typing import Optional, Dict, Any, List, Tuple, Callable, cast
from pathlib import Path
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
import base64

logger = logging.getLogger(__name__)

SENSITIVE_FIELD_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "credential",
        "credentials",
        "password",
        "passwd",
        "private_key",
        "pwd",
        "secret",
        "secret_key",
        "token",
    }
)
SENSITIVE_VALUE_MASK = "***REDACTED***"


def is_sensitive_field(key: str) -> bool:
    """Return whether a structured field name represents a credential."""
    snake_case = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key.strip())
    normalized = re.sub(r"[\s-]+", "_", snake_case).lower()
    return normalized in SENSITIVE_FIELD_NAMES or normalized.endswith(
        (
            "_api_key",
            "_credential",
            "_credentials",
            "_password",
            "_private_key",
            "_secret",
            "_secret_key",
            "_token",
        )
    )


def redact_sensitive_fields(value: object, key: str = "", *, mask: str = "***") -> object:
    """Return a recursively redacted copy of a structured value."""
    if is_sensitive_field(key):
        return mask if value else ""
    if isinstance(value, dict):
        return {
            item_key: redact_sensitive_fields(item, str(item_key), mask=mask)
            for item_key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        redacted = [redact_sensitive_fields(item, mask=mask) for item in value]
        return type(value)(redacted)
    return value


class SecurityError(Exception):
    """Security-related error"""
    pass


class APIKeyManager:
    """
    API密钥安全管理器
    
    功能：
    1. 加密存储API密钥
    2. 密钥验证
    3. 密钥轮换支持
    4. 安全的密钥传递
    """
    
    def __init__(self, master_password: Optional[str] = None):
        """
        初始化API密钥管理器
        
        Args:
            master_password: 主密码，用于加密API密钥
                           如果为None，则从环境变量MASTER_PASSWORD读取
        """
        self.master_password = master_password or os.getenv("MASTER_PASSWORD")
        self._key_cache: Dict[str, str] = {}
        
        if not self.master_password:
            logger.warning(
                "Master password not set. API keys will not be encrypted. "
                "Set MASTER_PASSWORD environment variable for enhanced security."
            )
    
    def _get_encryption_key(self, salt: bytes) -> Optional[bytes]:
        """
        从主密码生成加密密钥
        
        Args:
            salt: 盐值
        
        Returns:
            加密密钥，如果主密码未设置则返回None
        """
        if not self.master_password:
            return None
        
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=100000,
        )
        
        key = base64.urlsafe_b64encode(kdf.derive(self.master_password.encode()))
        return key
    
    def encrypt_api_key(self, api_key: str) -> Tuple[str, str]:
        """
        加密API密钥
        
        Args:
            api_key: 原始API密钥
        
        Returns:
            (加密后的密钥, 盐值) - 盐值需要保存用于解密
        """
        if not self.master_password:
            return api_key, ""
        
        salt = secrets.token_bytes(16)
        key = self._get_encryption_key(salt)
        
        if not key:
            return api_key, ""
        
        fernet = Fernet(key)
        encrypted_key = fernet.encrypt(api_key.encode()).decode()
        
        return encrypted_key, base64.urlsafe_b64encode(salt).decode()
    
    def decrypt_api_key(self, encrypted_key: str, salt: str) -> str:
        """
        解密API密钥
        
        Args:
            encrypted_key: 加密的API密钥
            salt: 盐值（base64编码）
        
        Returns:
            原始API密钥
        """
        if not self.master_password or not salt:
            return encrypted_key
        
        try:
            salt_bytes = base64.urlsafe_b64decode(salt.encode())
            key = self._get_encryption_key(salt_bytes)
            
            if not key:
                return encrypted_key
            
            fernet = Fernet(key)
            decrypted_key = fernet.decrypt(encrypted_key.encode()).decode()
            
            return decrypted_key
        except Exception as e:
            logger.error(f"Failed to decrypt API key: {e}")
            raise SecurityError("Failed to decrypt API key")
    
    def validate_api_key(self, api_key: str) -> bool:
        """
        验证API密钥格式
        
        Args:
            api_key: API密钥
        
        Returns:
            是否有效
        """
        if not api_key or not isinstance(api_key, str):
            return False
        
        if len(api_key) < 16:
            logger.warning("API key is too short (minimum 16 characters)")
            return False
        
        if len(api_key) > 512:
            logger.warning("API key is too long (maximum 512 characters)")
            return False
        
        if not re.match(r'^[a-zA-Z0-9._-]+$', api_key):
            logger.warning("API key contains invalid characters")
            return False
        
        return True
    
    def get_api_key_safely(self, key_name: str = "MIMO_API_KEY") -> Optional[str]:
        """
        安全地获取API密钥
        
        Args:
            key_name: 环境变量名称
        
        Returns:
            API密钥，如果不存在或无效则返回None
        """
        if key_name in self._key_cache:
            return self._key_cache[key_name]
        
        api_key = os.getenv(key_name)
        
        if not api_key:
            logger.error(f"API key '{key_name}' not found in environment variables")
            return None
        
        if not self.validate_api_key(api_key):
            logger.error(f"API key '{key_name}' is invalid")
            return None
        
        self._key_cache[key_name] = api_key
        return api_key
    
    def clear_cache(self):
        """清除密钥缓存"""
        self._key_cache.clear()
        logger.info("API key cache cleared")


class InputValidator:
    """
    输入验证器
    
    功能：
    1. 文件路径验证
    2. 文件大小验证
    3. 文件类型验证
    4. 路径遍历攻击防护
    """
    
    MAX_FILE_SIZE = 100 * 1024 * 1024  # 100MB
    ALLOWED_EXTENSIONS = {'.mp4', '.mov', '.avi', '.mkv', '.flv', '.wmv'}
    
    @staticmethod
    def validate_file_path(file_path: str, base_dir: Optional[str] = None) -> Tuple[bool, str]:
        """
        验证文件路径安全性
        
        Args:
            file_path: 文件路径
            base_dir: 基础目录（可选），如果提供则检查路径是否在基础目录内
        
        Returns:
            (是否有效, 错误信息)
        """
        if not file_path or not isinstance(file_path, str):
            return False, "Invalid file path: empty or not a string"
        
        try:
            path = Path(file_path).resolve()
            
            if not path.exists():
                return False, f"File does not exist: {file_path}"
            
            if not path.is_file():
                return False, f"Path is not a file: {file_path}"
            
            if base_dir:
                base_path = Path(base_dir).resolve()
                try:
                    path.relative_to(base_path)
                except ValueError:
                    return False, f"File path is outside base directory: {file_path}"
            
            path_str = str(path)
            if '..' in path_str or path_str.startswith('/etc') or path_str.startswith('/root'):
                return False, f"Potential path traversal attack detected: {file_path}"
            
            return True, ""
            
        except Exception as e:
            return False, f"Invalid file path: {e}"
    
    @staticmethod
    def validate_file_size(file_path: str, max_size: Optional[int] = None) -> Tuple[bool, str]:
        """
        验证文件大小
        
        Args:
            file_path: 文件路径
            max_size: 最大文件大小（字节），默认100MB
        
        Returns:
            (是否有效, 错误信息)
        """
        max_size = max_size or InputValidator.MAX_FILE_SIZE
        
        try:
            file_size = os.path.getsize(file_path)
            
            if file_size == 0:
                return False, "File is empty"
            
            if file_size > max_size:
                size_mb = file_size / (1024 * 1024)
                max_mb = max_size / (1024 * 1024)
                return False, f"File size ({size_mb:.2f}MB) exceeds maximum allowed size ({max_mb:.2f}MB)"
            
            return True, ""
            
        except Exception as e:
            return False, f"Failed to validate file size: {e}"
    
    @staticmethod
    def validate_file_extension(
        file_path: str,
        allowed_extensions: Optional[set[str]] = None,
    ) -> Tuple[bool, str]:
        """
        验证文件扩展名
        
        Args:
            file_path: 文件路径
            allowed_extensions: 允许的扩展名集合
        
        Returns:
            (是否有效, 错误信息)
        """
        allowed_extensions = allowed_extensions or InputValidator.ALLOWED_EXTENSIONS
        
        ext = Path(file_path).suffix.lower()
        
        if not ext:
            return False, "File has no extension"
        
        if ext not in allowed_extensions:
            return False, f"File extension '{ext}' is not allowed. Allowed: {', '.join(allowed_extensions)}"
        
        return True, ""
    
    @staticmethod
    def validate_video_file(file_path: str, base_dir: Optional[str] = None) -> Tuple[bool, List[str]]:
        """
        综合验证视频文件
        
        Args:
            file_path: 文件路径
            base_dir: 基础目录（可选）
        
        Returns:
            (是否有效, 错误信息列表)
        """
        errors = []
        
        valid, error = InputValidator.validate_file_path(file_path, base_dir)
        if not valid:
            errors.append(error)
        
        valid, error = InputValidator.validate_file_size(file_path)
        if not valid:
            errors.append(error)
        
        valid, error = InputValidator.validate_file_extension(file_path)
        if not valid:
            errors.append(error)
        
        return len(errors) == 0, errors


class SensitiveDataFilter(logging.Filter):
    """
    敏感数据过滤器
    
    功能：
    1. 过滤日志中的敏感信息
    2. 检测API密钥模式
    3. 检测密码模式
    """
    
    _SENSITIVE_KEY_PATTERN = "|".join(
        sorted((re.escape(name) for name in SENSITIVE_FIELD_NAMES), key=len, reverse=True)
    )
    _SAFE_DIAGNOSTIC_PATTERNS = (
        re.compile(
            r"(?i)\b(?:task_id|model|setting|video_path|video|path)\s*[=:]\s*"
            r'(?:"[^"]*"|\'[^\']*\'|[^\s,;}\]]+)'
        ),
        re.compile(r"(?i)\bfor\s+task\s+[a-z0-9_.-]+"),
        re.compile(
            r"(?i)(?:[a-z]:[\\/]|/)[^\s,;}\]]+"
            r"\.(?:mp4|mov|avi|mkv|flv|wmv)"
        ),
    )

    @staticmethod
    def _redact_assignment(match: re.Match[str]) -> str:
        """Mask one assignment and retain only unambiguous diagnostic tokens."""
        value = match.group("value")
        if value.startswith(SENSITIVE_VALUE_MASK):
            return match.group(0)
        if value.startswith(('"', "'")):
            quote = value[0]
            return f"{match.group('prefix')}{quote}{SENSITIVE_VALUE_MASK}{quote}"

        diagnostics: list[str] = []
        for pattern in SensitiveDataFilter._SAFE_DIAGNOSTIC_PATTERNS:
            for diagnostic in pattern.findall(value):
                if diagnostic not in diagnostics:
                    diagnostics.append(diagnostic)
        suffix = f" [{'; '.join(diagnostics)}]" if diagnostics else ""
        return f"{match.group('prefix')}{SENSITIVE_VALUE_MASK}{suffix}"

    SENSITIVE_PATTERNS: list[
        tuple[str, str | Callable[[re.Match[str]], str]]
    ] = [
        (
            rf"(?i)(?P<prefix>[\"']?(?:{_SENSITIVE_KEY_PATTERN}|"
            r"[a-z0-9_-]+_(?:api_key|password|secret|token))"
            r"[\"']?\s*[=:]\s*)"
            r"(?P<value>\"[^\"]*\"|'[^']*'|[^\r\n}\]]*)",
            _redact_assignment,
        ),
        (r'\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b', '***EMAIL***'),
        (r'\b\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}\b', '***CARD***'),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact the final message and cached traceback before a handler emits it."""
        is_structured_uvicorn_record = (
            record.name.startswith("uvicorn.") and isinstance(record.args, tuple)
        )
        record.msg = redact_sensitive_fields(record.msg, mask=SENSITIVE_VALUE_MASK)
        record.args = cast(
            tuple[object, ...] | Mapping[str, object] | None,
            redact_sensitive_fields(record.args, mask=SENSITIVE_VALUE_MASK),
        )
        if is_structured_uvicorn_record:
            # Uvicorn formatters consume the original arguments after filters run:
            # AccessFormatter unpacks five fields, while DefaultFormatter applies
            # them to its optional color_message template. Preserve that contract
            # while redacting string fields such as the request URL.
            record.msg = self.filter_sensitive_data(str(record.msg))
            record.args = tuple(
                self.filter_sensitive_data(item) if isinstance(item, str) else item
                for item in cast(tuple[object, ...], record.args)
            )
        else:
            record.msg = self.filter_sensitive_data(record.getMessage())
            record.args = ()
        if record.exc_info:
            traceback_text = record.exc_text or logging.Formatter().formatException(
                record.exc_info
            )
            record.exc_text = self.filter_sensitive_data(traceback_text)
        elif record.exc_text:
            record.exc_text = self.filter_sensitive_data(record.exc_text)
        return True
    
    @staticmethod
    def filter_sensitive_data(text: str) -> str:
        """
        过滤敏感数据
        
        Args:
            text: 原始文本
        
        Returns:
            过滤后的文本
        """
        filtered_text = text
        
        for pattern, replacement in SensitiveDataFilter.SENSITIVE_PATTERNS:
            filtered_text = re.sub(pattern, replacement, filtered_text)
        
        return filtered_text
    
    @staticmethod
    def contains_sensitive_data(text: str) -> bool:
        """
        检查文本是否包含敏感数据
        
        Args:
            text: 待检查文本
        
        Returns:
            是否包含敏感数据
        """
        for pattern, _ in SensitiveDataFilter.SENSITIVE_PATTERNS:
            if re.search(pattern, text):
                return True
        
        return False


def redact_sensitive_text(
    text: str,
    known_secrets: tuple[str, ...] | list[str] = (),
) -> str:
    """Redact credentials from user-visible diagnostics and log messages."""
    redacted = text
    unique_secrets = sorted(
        {
            value
            for value in known_secrets
            if value and value != SENSITIVE_VALUE_MASK and set(value) != {"*"}
        },
        key=len,
        reverse=True,
    )
    for secret in unique_secrets:
        if len(secret) >= 4:
            redacted = redacted.replace(secret, SENSITIVE_VALUE_MASK)
        else:
            redacted = re.sub(
                rf"(?<![A-Za-z0-9]){re.escape(secret)}(?![A-Za-z0-9])",
                SENSITIVE_VALUE_MASK,
                redacted,
            )
    return SensitiveDataFilter.filter_sensitive_data(redacted)


class SecureLogger:
    """
    安全日志记录器
    
    功能：
    1. 自动过滤敏感信息
    2. 安全的日志级别控制
    3. 日志审计
    """
    
    def __init__(self, name: str):
        """
        初始化安全日志记录器
        
        Args:
            name: 日志记录器名称
        """
        self.logger = logging.getLogger(name)
        self.filter = SensitiveDataFilter()
    
    def _log_safe(self, level: int, message: str, *args, **kwargs):
        """
        安全地记录日志
        
        Args:
            level: 日志级别
            message: 日志消息
            *args: 位置参数
            **kwargs: 关键字参数
        """
        if args:
            try:
                message = message % args
            except (TypeError, ValueError):
                safe_args = tuple(redact_sensitive_fields(arg) for arg in args)
                self.logger.log(
                    level,
                    self.filter.filter_sensitive_data(message),
                    *safe_args,
                    **kwargs,
                )
                return
        self.logger.log(level, self.filter.filter_sensitive_data(message), **kwargs)
    
    def info(self, message: str, *args, **kwargs):
        """记录INFO级别日志"""
        self._log_safe(logging.INFO, message, *args, **kwargs)
    
    def debug(self, message: str, *args, **kwargs):
        """记录DEBUG级别日志"""
        self._log_safe(logging.DEBUG, message, *args, **kwargs)
    
    def warning(self, message: str, *args, **kwargs):
        """记录WARNING级别日志"""
        self._log_safe(logging.WARNING, message, *args, **kwargs)
    
    def error(self, message: str, *args, **kwargs):
        """记录ERROR级别日志"""
        self._log_safe(logging.ERROR, message, *args, **kwargs)
    
    def critical(self, message: str, *args, **kwargs):
        """记录CRITICAL级别日志"""
        self._log_safe(logging.CRITICAL, message, *args, **kwargs)


def install_sensitive_logging_filter() -> None:
    """Install one credential filter on every active application handler.

    The function deliberately adds neither handlers nor log messages. Calling it
    again is safe, and also covers handlers created by a logging framework since
    the previous call (for example Uvicorn before FastAPI lifespan startup).
    """
    record_factory = logging.getLogRecordFactory()
    if not getattr(record_factory, "_video_agent_sensitive_filter", False):
        record_filter = SensitiveDataFilter()

        def sensitive_record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            record = record_factory(*args, **kwargs)
            record_filter.filter(record)
            return record

        setattr(sensitive_record_factory, "_video_agent_sensitive_filter", True)
        logging.setLogRecordFactory(sensitive_record_factory)

    handlers: list[logging.Handler] = list(logging.getLogger().handlers)
    for candidate in logging.root.manager.loggerDict.values():
        if isinstance(candidate, logging.Logger):
            handlers.extend(candidate.handlers)

    seen: set[int] = set()
    for handler in handlers:
        if id(handler) in seen:
            continue
        seen.add(id(handler))
        if not any(isinstance(item, SensitiveDataFilter) for item in handler.filters):
            handler.addFilter(SensitiveDataFilter())


def create_secure_env_file(env_path: str, api_keys: Dict[str, str], master_password: Optional[str] = None):
    """
    创建加密的.env文件
    
    Args:
        env_path: .env文件路径
        api_keys: API密钥字典 {key_name: key_value}
        master_password: 主密码（可选）
    """
    manager = APIKeyManager(master_password)
    
    with open(env_path, 'w', encoding='utf-8') as f:
        f.write("# Secure Environment Variables\n")
        f.write("# Generated by SecurityUtils\n\n")
        
        for key_name, key_value in api_keys.items():
            if manager.master_password:
                encrypted_key, salt = manager.encrypt_api_key(key_value)
                f.write(f"{key_name}={encrypted_key}\n")
                f.write(f"{key_name}_SALT={salt}\n")
            else:
                f.write(f"{key_name}={key_value}\n")
        
        f.write("\n# Security Configuration\n")
        f.write(f"MASTER_PASSWORD_SET={'true' if master_password else 'false'}\n")
    
    logger.info(f"Secure .env file created at: {env_path}")
