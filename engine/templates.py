"""Edição de templates YAML dos módulos (messages.yaml, qualify.yaml, objections.yaml)."""

from __future__ import annotations

import yaml
from pathlib import Path

from .config import MODULES_DIR, active_module_name


def _module_dir(modulo: str | None = None) -> Path:
    name = modulo or active_module_name()
    base = MODULES_DIR / name
    if not base.is_dir():
        raise FileNotFoundError(f"Módulo não existe: {name}")
    return base


def list_templates(modulo: str | None = None) -> dict:
    """Lista todos os templates YAML do módulo."""
    base = _module_dir(modulo)
    out = {}
    for fname in ("messages.yaml", "qualify.yaml", "objections.yaml"):
        path = base / fname
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    out[fname] = yaml.safe_load(fh) or {}
            except yaml.YAMLError as e:
                out[fname] = {"erro": str(e)}
    return out


def get_template(filename: str, modulo: str | None = None) -> dict:
    """Lê um template YAML específico."""
    if filename not in ("messages.yaml", "qualify.yaml", "objections.yaml"):
        raise ValueError("Arquivo não permitido.")
    base = _module_dir(modulo)
    path = base / filename
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def save_template(filename: str, content: dict, modulo: str | None = None) -> dict:
    """Salva um template YAML específico."""
    if filename not in ("messages.yaml", "qualify.yaml", "objections.yaml"):
        raise ValueError("Arquivo não permitido.")
    base = _module_dir(modulo)
    path = base / filename
    with open(path, "w", encoding="utf-8") as fh:
        yaml.dump(content, fh, allow_unicode=True, default_flow_style=False, sort_keys=False)
    return {"ok": True, "filename": filename}


def get_messages(modulo: str | None = None) -> dict:
    """Retorna apenas messages.yaml (followup, abertura, fechamento)."""
    return get_template("messages.yaml", modulo)


def save_messages(content: dict, modulo: str | None = None) -> dict:
    """Salva apenas messages.yaml."""
    return save_template("messages.yaml", content, modulo)