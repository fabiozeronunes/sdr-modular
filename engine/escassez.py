"""Condições de escassez — troca variáveis das mensagens por período.

Exemplo: "na semana 15/12 a 21/12, usar {diferencial} diferente"
para criar urgência nas mensagens de follow-up.

Guarda em data/escassez.json:
[
  {"id": 1, "nome": "Natal", "variavel": "diferencial",
   "texto": "só até 24/12", "inicio": "2026-12-15",
   "fim": "2026-12-24", "ativo": true}
]
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .config import ROOT

FILE = ROOT / "data" / "escassez.json"

# variáveis que podem ser sobrescritas
VARIAVEIS = ("diferencial", "parcelamento", "condicao", "horario")


def _load() -> list[dict]:
    if not FILE.exists():
        return []
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save(items: list[dict]) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _valida(item: dict) -> dict:
    item["nome"] = str(item.get("nome") or "").strip() or "Condição"
    var = str(item.get("variavel") or "").strip().lower()
    item["variavel"] = var if var in VARIAVEIS else "diferencial"
    item["texto"] = str(item.get("texto") or "").strip()
    for campo in ("inicio", "fim"):
        v = str(item.get(campo) or "").strip()
        if v:
            datetime.strptime(v, "%Y-%m-%d")  # valida formato
        item[campo] = v
    item["ativo"] = bool(item.get("ativo", True))
    return item


def listar() -> list[dict]:
    return _load()


def ativas(hoje: str | None = None) -> list[dict]:
    """Condições ativas e vigentes hoje (inicio <= hoje <= fim)."""
    hoje = hoje or datetime.now().strftime("%Y-%m-%d")
    out = []
    for it in _load():
        if not it.get("ativo"):
            continue
        ini, fim = it.get("inicio") or "", it.get("fim") or ""
        if ini and hoje < ini:
            continue
        if fim and hoje > fim:
            continue
        if it.get("texto"):
            out.append(it)
    return out


def overrides() -> dict[str, str]:
    """{'diferencial': 'texto novo', ...} para aplicar nas mensagens."""
    out: dict[str, str] = {}
    for it in ativas():
        out[it["variavel"]] = it["texto"]
    return out


def adicionar(item: dict) -> dict:
    items = _load()
    item = _valida(item)
    item["id"] = max([i.get("id", 0) for i in items], default=0) + 1
    items.append(item)
    _save(items)
    return item


def atualizar(item_id: int, item: dict) -> dict | None:
    items = _load()
    for i, old in enumerate(items):
        if old.get("id") == item_id:
            merged = {**old, **item, "id": item_id}
            items[i] = _valida(merged)
            _save(items)
            return items[i]
    return None


def remover(item_id: int) -> bool:
    items = _load()
    novos = [i for i in items if i.get("id") != item_id]
    if len(novos) == len(items):
        return False
    _save(novos)
    return True
