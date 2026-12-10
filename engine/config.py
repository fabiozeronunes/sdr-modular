"""Carrega config.yaml e o módulo de negócio ativo."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"
MODULES_DIR = ROOT / "modules"
DB_PATH = ROOT / "data" / "leads.db"


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Arquivo não encontrado: {path}")
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_config() -> dict:
    return _load_yaml(CONFIG_PATH)


def active_module_name(cfg: dict | None = None) -> str:
    cfg = cfg or load_config()
    return cfg.get("modulo_ativo", "odontologia")


def load_module(name: str | None = None) -> dict:
    """Retorna {'qualify': ..., 'messages': ..., 'objections': ...} do módulo."""
    name = name or active_module_name()
    base = MODULES_DIR / name
    if not base.is_dir():
        raise FileNotFoundError(f"Módulo não existe: {name} (em {MODULES_DIR})")

    out: dict = {"name": name}
    for key, fname in (
        ("qualify", "qualify.yaml"),
        ("messages", "messages.yaml"),
        ("objections", "objections.yaml"),
    ):
        out[key] = _load_yaml(base / fname)
    return out


def list_modules() -> list[str]:
    if not MODULES_DIR.is_dir():
        return []
    return sorted(
        p.name for p in MODULES_DIR.iterdir()
        if p.is_dir() and (p / "qualify.yaml").exists()
    )


def _find_opencode_key() -> str | None:
    """Lê a chave do provider local configurado no OpenCode."""
    candidates = [
        Path.home() / ".config" / "opencode" / "opencode.json",
        Path.home() / ".config" / "opencode" / "opencode.jsonc",
        ROOT.parent / "opencode.json",
    ]
    for path in candidates:
        if not path.exists():
            continue
        try:
            raw = path.read_text(encoding="utf-8")
            # jsonc tolerante: remove comentários de linha
            raw = "\n".join(
                ln for ln in raw.splitlines()
                if not ln.strip().startswith("//")
            )
            data = json.loads(raw)
        except (json.JSONDecodeError, OSError):
            continue

        providers = data.get("provider") or {}
        for prov in providers.values():
            opts = prov.get("options") or {}
            key = opts.get("apiKey")
            if key:
                return key
    return None


def ia_settings() -> dict:
    """Retorna dict com base_url, model e api_key da IA."""
    cfg = load_config()
    ia = cfg.get("ia", {}) or {}
    key = ia.get("api_key") or _find_opencode_key()
    if not key:
        raise RuntimeError(
            "Nenhuma chave de IA encontrada. "
            "Adicione 'ia.api_key' em config.yaml ou configure o OpenCode."
        )
    return {
        "base_url": ia.get("base_url", "http://127.0.0.1:20128/v1"),
        "model": ia.get("model", "combo"),
        "api_key": key,
    }
