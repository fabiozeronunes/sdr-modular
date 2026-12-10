"""Importação de leads a partir de CSV."""

from __future__ import annotations

import csv
from pathlib import Path

from . import db

# sinônimos possíveis nas colunas do CSV
ALIASES = {
    "nome": ["nome", "name", "cliente", "paciente", "contato", "full_name"],
    "telefone": ["telefone", "phone", "celular", "whatsapp", "tel", "fone", "mobile"],
    "email": ["email", "e-mail", "mail", "correo"],
    "empresa": ["empresa", "company", "negocio", "organizacao", "razao_social"],
    "origem": ["origem", "source", "fonte", "origem_lead"],
    "canal": ["canal", "channel"],
}


def _norm_header(h: str) -> str:
    return h.strip().lower().replace(" ", "_").replace("-", "_")


def _map_row(row: dict) -> dict:
    norm = {_norm_header(k): (v or "").strip() for k, v in row.items()}
    out: dict = {}
    for field, keys in ALIASES.items():
        for k in keys:
            if k in norm and norm[k]:
                out[field] = norm[k]
                break
    return out


def import_csv(path: str, origem: str | None = None) -> dict:
    """Importa um CSV. Retorna {'inseridos': n, 'pulados': n, 'erros': [...]}"""
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"CSV não encontrado: {p}")

    inseridos = pulados = 0
    erros: list[str] = []

    with p.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError("CSV vazio ou sem cabeçalho.")

        for i, row in enumerate(reader, start=2):
            try:
                data = _map_row(row)
                if origem:
                    data["origem"] = origem
                if not data.get("nome"):
                    pulados += 1
                    erros.append(f"linha {i}: sem nome")
                    continue
                if db.insert_lead(data):
                    inseridos += 1
                else:
                    pulados += 1
            except Exception as exc:  # noqa: BLE001
                pulados += 1
                erros.append(f"linha {i}: {exc}")

    return {"inseridos": inseridos, "pulados": pulados, "erros": erros}
