"""Base de conhecimento da empresa/produto — um arquivo .md por módulo.

Guarda o texto que a IA usa como fonte (empresa, produtos, preços, objeções).
O .md fica puro em data/knowledge/<modulo>.md e os metadados num .json ao lado,
assim o arquivo continua legível por qualquer editor.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from .config import ROOT

KNOW_DIR = ROOT / "data" / "knowledge"

TEMPLATE = """# Base de conhecimento — {modulo}

> Preencha este arquivo com as informações da empresa e do produto.
> A IA de voz e as mensagens usam este texto como fonte.
> Quanto mais completo, melhor a resposta.

## Empresa
- **Nome:**
- **Cidade / atendimento:**
- **Horário de funcionamento:**
- **Diferencial:**

## Produtos e serviços
| O que | Descrição | Preço |
|---|---|---|
|  |  |  |

## Como atender o lead
- **Tom de voz:** educado, direto, sem jargão.
- **Abertura:**
- **Perguntas de qualificação:**
- **Encerramento:**

## Objeções frequentes
- **"Está caro":**
- **"Vou pensar":**
- **"Já tenho onde tratar":**

## Pagamento
- **PIX:** como funciona, é à vista?
- **Boleto:** prazo de compensação?
- **Financiamento / parcelamento:**

## O que NÃO falar
-
"""


def _safe(modulo: str | None) -> str:
    nome = (modulo or "geral").strip().lower()
    nome = re.sub(r"[^a-z0-9_-]+", "-", nome).strip("-")
    return nome or "geral"


def _paths(modulo: str | None) -> tuple[Path, Path]:
    base = _safe(modulo)
    return KNOW_DIR / f"{base}.md", KNOW_DIR / f"{base}.meta.json"


def _meta_ok(meta: dict, modulo: str) -> dict:
    return {
        "modulo": modulo,
        "fonte": meta.get("fonte", ""),
        "arquivo": meta.get("arquivo", ""),
        "atualizado_em": meta.get("atualizado_em", ""),
        "tem_conteudo": bool(meta.get("tem_conteudo", False)),
    }


def read(modulo: str | None) -> dict:
    """Lê a base de conhecimento do módulo."""
    md, mp = _paths(modulo)
    conteudo = ""
    if md.exists():
        conteudo = md.read_text(encoding="utf-8", errors="replace")
    meta = {}
    if mp.exists():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            meta = {}
    out = _meta_ok(meta, _safe(modulo))
    out["conteudo"] = conteudo
    out["bytes"] = len(conteudo.encode("utf-8"))
    out["palavras"] = len(conteudo.split())
    return out


def write(modulo: str | None, conteudo: str, fonte: str = "editor",
          arquivo: str = "") -> dict:
    """Salva a base de conhecimento do módulo."""
    md, mp = _paths(modulo)
    KNOW_DIR.mkdir(parents=True, exist_ok=True)
    texto = (conteudo or "").replace("\r\n", "\n")
    md.write_text(texto, encoding="utf-8")
    meta = {
        "modulo": _safe(modulo),
        "fonte": fonte,
        "arquivo": arquivo or md.name,
        "atualizado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "tem_conteudo": bool(texto.strip()),
    }
    mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    out = read(modulo)
    out["salvo"] = True
    return out


def get(modulo: str | None = None) -> dict:
    """Alias de read() — compatibilidade com web.py."""
    return read(modulo)


def template(modulo: str | None) -> str:
    """Modelo inicial para o módulo."""
    return TEMPLATE.format(modulo=_safe(modulo).replace("-", " ").title())
