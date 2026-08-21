"""CookieStore:明文与 Fernet 加密的存取往返(全部落在 tmp_path)。"""
import json
import os
import stat

from cryptography.fernet import Fernet

from app.platforms.cookies import CookieStore

_COOKIES = [{"name": "session", "value": "abc123", "domain": ".zhihu.com"}]


def test_plaintext_round_trip(tmp_path):
    store = CookieStore(str(tmp_path))
    store.save("zhihu", _COOKIES)
    assert store.exists("zhihu")
    assert store.load("zhihu") == _COOKIES
    # 明文落盘:文件内容就是 JSON
    raw = (tmp_path / "zhihu.cookies").read_bytes()
    assert json.loads(raw) == _COOKIES


def test_file_permissions(tmp_path):
    store = CookieStore(str(tmp_path))
    store.save("zhihu", _COOKIES)
    mode = stat.S_IMODE(os.stat(tmp_path / "zhihu.cookies").st_mode)
    assert mode == 0o600


def test_encrypted_round_trip(tmp_path):
    key = Fernet.generate_key().decode()
    store = CookieStore(str(tmp_path), encryption_key=key)
    store.save("xhs", _COOKIES)
    assert store.load("xhs") == _COOKIES
    # 密文落盘:直接 json.loads 应失败
    raw = (tmp_path / "xhs.cookies").read_bytes()
    try:
        json.loads(raw)
        assert False, "加密后文件不应是明文 JSON"
    except json.JSONDecodeError:
        pass


def test_load_with_wrong_key_returns_none(tmp_path):
    CookieStore(str(tmp_path), encryption_key=Fernet.generate_key().decode()).save(
        "xhs", _COOKIES
    )
    other = CookieStore(str(tmp_path), encryption_key=Fernet.generate_key().decode())
    assert other.load("xhs") is None


def test_load_missing_returns_none_and_delete(tmp_path):
    store = CookieStore(str(tmp_path))
    assert store.load("zhihu") is None
    assert store.delete("zhihu") is False
    store.save("zhihu", _COOKIES)
    assert store.delete("zhihu") is True
    assert store.exists("zhihu") is False
