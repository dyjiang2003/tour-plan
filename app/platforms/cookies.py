"""Cookie 本地安全存储。

安全约定:
- 只存本地 SECRETS_DIR(默认 .secrets/),目录 0700、文件 0600;
- 可选 Fernet 对称加密(密钥在 .env 的 COOKIE_ENCRYPTION_KEY);
- 绝不上传/同步/遥测;日志与异常输出必须经 redact() 脱敏。
"""
import json
import os
import re
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

_REDACT_RE = re.compile(
    r"(?i)(cookie|token|session|authorization)[\"']?\s*[:=]\s*[\"']?[^\s;\"']+"
)


def redact(text: str) -> str:
    """抹掉文本中疑似凭证的键值对,用于日志/异常脱敏。"""
    return _REDACT_RE.sub(r"\1=***", text)


class CookieStore:
    """按平台存取 cookie(Playwright 格式:list[dict])。"""

    def __init__(self, secrets_dir: str, encryption_key: str = ""):
        self.dir = Path(secrets_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        if encryption_key:
            try:
                self._fernet = Fernet(encryption_key.encode())
            except ValueError as e:
                raise ValueError(
                    "COOKIE_ENCRYPTION_KEY 不是合法的 Fernet 密钥(应为 44 字符)。"
                    "生成命令: python -c \"from cryptography.fernet import Fernet; "
                    "print(Fernet.generate_key().decode())\";"
                    "或直接从 .env 删除该项(cookie 将以 0600 权限明文存储)"
                ) from e
        else:
            self._fernet = None

    def _path(self, platform: str) -> Path:
        return self.dir / f"{platform}.cookies"

    def save(self, platform: str, cookies: list[dict]) -> None:
        data = json.dumps(cookies, ensure_ascii=False).encode()
        if self._fernet:
            data = self._fernet.encrypt(data)
        path = self._path(platform)
        path.write_bytes(data)
        os.chmod(path, 0o600)

    def load(self, platform: str) -> list[dict] | None:
        path = self._path(platform)
        if not path.exists():
            return None
        data = path.read_bytes()
        if self._fernet:
            try:
                data = self._fernet.decrypt(data)
            except InvalidToken:
                return None
        try:
            return json.loads(data)
        except json.JSONDecodeError:
            return None

    def delete(self, platform: str) -> bool:
        path = self._path(platform)
        if path.exists():
            path.unlink()
            return True
        return False

    def exists(self, platform: str) -> bool:
        return self._path(platform).exists()
