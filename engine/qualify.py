"""Qualificação de leads com IA."""

from __future__ import annotations

import json

from . import db, llm

SYSTEM = """Você é um qualificador de leads de vendas.
Você recebe as perguntas de um módulo de negócio e as respostas de um lead.
Sua tarefa é pontuar o lead de 0 a 100 somando os pesos das perguntas positivas.

Seja fiel às respostas. Não invente informação.
Responda APENAS com JSON no formato:
{
  "respostas": {"id_da_pergunta": "resposta"},
  "score": 0,
  "faixa": "quente|morno|frio",
  "motivo": "uma frase curta explicando a pontuação",
  "resumo": "resumo de 1 frase do lead em português"
}"""


def _build_user(lead: dict, qualify: dict) -> str:
    perguntas = qualify.get("perguntas", [])
    limites = qualify.get("limites", {}) or {}
    quente = limites.get("quente", 60)
    morno = limites.get("morno", 35)
    regra = qualify.get("lead_quente", "")

    linhas = []
    for p in perguntas:
        opcoes = p.get("opcoes")
        extra = f" (opções: {', '.join(opcoes)})" if opcoes else ""
        linhas.append(
            f"- id={p['id']} | pergunta: {p['texto']}{extra} | peso: {p['peso']}"
        )

    try:
        resp_salvas = json.loads(lead.get("respostas") or "{}")
    except json.JSONDecodeError:
        resp_salvas = {}

    if resp_salvas:
        linhas_resp = "\n".join(
            f"  - {k}: {v}" for k, v in resp_salvas.items() if v
        )
        bloco_resp = f"""
RESPOSTAS JÁ CONHECIDAS DO LEAD (use como verdade, não reescreva):
{linhas_resp}
"""
    else:
        bloco_resp = "\nNenhuma resposta conhecida ainda. Produza respostas plausíveis.\n"

    contexto = f"""
LEAD:
  nome: {lead.get('nome','')}
  telefone: {lead.get('telefone','')}
  email: {lead.get('email','')}
  empresa: {lead.get('empresa','')}
{bloco_resp}
PERGUNTAS DO MÓDULO:
{chr(10).join(linhas)}

REGRA DE PONTUAÇÃO:
  score >= {quente}  => "quente"
  score >= {morno}  => "morno"
  score <  {morno}  => "frio"

REGRA DE LEAD QUENTE (interpretada junto com a pontuação):
  {regra}

INSTRUÇÕES:
  1. Para cada pergunta, use a resposta conhecida quando existir.
     Se não houver informação, produza uma resposta plausível baseada
     no que você sabe do lead, ou uma resposta neutra — e NÃO some
     o peso inteiro nesse caso.
  2. Some os pesos das respostas positivas (máximo 100).
  3. Aplique a faixa pela tabela acima.
  4. Preencha resumo e motivo em português do Brasil.
"""
    return contexto


def qualify_lead(lead_id: int, module: dict | None = None) -> dict:
    """Qualifica um lead, salva no banco e devolve o resultado."""
    from .config import load_module

    module = module or load_module()
    qualify = module["qualify"]

    lead = db.get_lead(lead_id)
    if not lead:
        raise ValueError(f"Lead {lead_id} não encontrado.")

    user = _build_user(lead, qualify)
    result = llm.chat_json(SYSTEM, user)

    score = int(result.get("score", 0))
    faixa = str(result.get("faixa", "")).lower()
    if faixa not in ("quente", "morno", "frio"):
        limites = qualify.get("limites", {}) or {}
        faixa = (
            "quente" if score >= limites.get("quente", 60)
            else "morno" if score >= limites.get("morno", 35)
            else "frio"
        )

    respostas = result.get("respostas", {})
    db.update_lead(
        lead_id,
        score=score,
        faixa=faixa,
        respostas=json.dumps(respostas, ensure_ascii=False),
        observacao=str(result.get("resumo", "")),
        status="qualificado",
    )

    return {
        "id": lead_id,
        "nome": lead.get("nome"),
        "score": score,
        "faixa": faixa,
        "respostas": respostas,
        "motivo": result.get("motivo", ""),
        "resumo": result.get("resumo", ""),
    }


def qualify_all(module: dict | None = None, only_new: bool = True) -> list[dict]:
    """Qualifica vários leads de uma vez."""
    status = "novo" if only_new else None
    leads = db.all_leads(status=status)
    out = []
    for lead in leads:
        try:
            out.append(qualify_lead(lead["id"], module))
        except Exception as exc:  # noqa: BLE001
            out.append({"id": lead["id"], "nome": lead.get("nome"), "erro": str(exc)})
    return out
