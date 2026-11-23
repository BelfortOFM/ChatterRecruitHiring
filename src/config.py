from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data or {}


class Config:
    def __init__(self, data: dict) -> None:
        self.data = data

    def get(self, *path: str, default=None):
        node = self.data
        for key in path:
            if not isinstance(node, dict):
                return default
            node = node.get(key)
            if node is None:
                return default
        return node

    def env(self, key: str, default: str = "") -> str:
        return os.getenv(key, default)


def load_config(path: Path | None = None) -> Config:
    load_dotenv(BASE_DIR / ".env")
    cfg_path = path or (BASE_DIR / "config.yaml")
    return Config(_load_yaml(cfg_path))


config = load_config()
