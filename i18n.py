"""Centralized bilingual localization (English default, Simplified Chinese supported)."""
import json
import sys
from pathlib import Path

import yaml

DEFAULT_LANGUAGE = "en"
SUPPORTED_LANGUAGES = ("en", "zh-CN")
_CACHE = {}
_CURRENT = DEFAULT_LANGUAGE


def _locales_dir():
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    candidate = base / "locales"
    if candidate.is_dir():
        return candidate
    return Path(__file__).resolve().parent / "locales"


def normalize_language(value, *, default=None):
    if value is None or value == "":
        return DEFAULT_LANGUAGE if default is None else default
    if not isinstance(value, str):
        return None
    key = value.strip().lower().replace("_", "-")
    if key in ("en", "en-us", "en-gb", "english"):
        return "en"
    if key in ("zh", "zh-cn", "zh-hans", "chinese"):
        return "zh-CN"
    return None


def _load(lang):
    code = normalize_language(lang) or DEFAULT_LANGUAGE
    if code not in _CACHE:
        path = _locales_dir() / f"{code}.json"
        _CACHE[code] = json.loads(path.read_text(encoding="utf-8"))
    return _CACHE[code]


def set_language(lang):
    global _CURRENT
    code = normalize_language(lang)
    if code is None:
        raise ValueError(f"Unsupported language: {lang}")
    _CURRENT = code
    return _CURRENT


def get_language():
    return _CURRENT


def detect_language(root):
    """Best-effort peek of config.yaml language before full config validation."""
    try:
        path = Path(root) / "config.yaml"
        if not path.is_file():
            return DEFAULT_LANGUAGE
        raw = path.read_bytes()
        if len(raw) > 65536:
            return DEFAULT_LANGUAGE
        data = yaml.safe_load(raw.decode("utf-8-sig"))
        if isinstance(data, dict):
            code = normalize_language(data.get("language"))
            if code:
                return code
    except Exception:
        pass
    return DEFAULT_LANGUAGE


def t(key, lang=None, **kwargs):
    code = normalize_language(lang) if lang is not None else _CURRENT
    if code is None:
        code = DEFAULT_LANGUAGE
    table = _load(code)
    text = table.get(key)
    if text is None and code != DEFAULT_LANGUAGE:
        text = _load(DEFAULT_LANGUAGE).get(key)
    if text is None:
        return key
    return text.format(**kwargs) if kwargs else text
