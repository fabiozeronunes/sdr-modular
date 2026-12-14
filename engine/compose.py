"""Geração de mensagem pronta por canal."""

from __future__ import annotations

import json

from . import db, llm

SYSTEM = """Você é um redator de mensagens comerciais em português do Brasil.
Você recebe o template de um módulo, os dados do negócio, as respostas
da qualificação do lead e o canal escolhido.

Escreva a mensagem seguindo o espírito do template, mas adaptando ao
que o lead disse. Seja:
  - curto (máximo 4 linhas no WhatsApp/Instagram)
  - natural, como uma pessoa escrevendo
  - sem emoji excessivo (máximo 1)
  - sem inventar preço, endereço ou dado que não esteja no contexto

Responda APENAS com JSON:
{"mensagem": "texto pronto para enviar", "assunto": "assunto se for email/linkedin"}"""


def _context(lead: dict, module: dict, canal: str) -> str:
    messages = module["messages"]
    qualify = module["qualify"]
    negocio = qualify.get("negocio", {}) or {}

    templates = messages.get("abertura", {}) or {}
    template = templates.get(canal) or templates.get("whatsapp", "")

    respostas = {}
    try:
        respostas = json.loads(lead.get("respostas") or "{}")
    except (json.JSONDecodeError, TypeError):
        pass

    linhas_respostas = "\n".join(
        f"  {k}: {v}" for k, v in respostas.items()
    ) or "  (lead ainda não foi qualificado)"

    return f"""
CANAL: {canal}

DADOS DO NEGÓCIO:
  nome: {negocio.get('nome','')}
  cidade: {negocio.get('cidade','')}
  horario: {negocio.get('horario','')}
  diferencial: {negocio.get('diferencial','')}
  parcelamento: {negocio.get('parcelamento','')}

LEAD:
  nome: {lead.get('nome','')}
  empresa: {lead.get('empresa','')}
  faixa: {lead.get('faixa','') or 'não qualificado'}
  resumo: {lead.get('observacao','')}

RESPOSTAS DA QUALIFICAÇÃO:
{linhas_respostas}

TEMPLATE DE REFERÊNCIA:
{template}
"""


def compose(lead_id: int, canal: str = "whatsapp", module: dict | None = None) -> str:
    """Gera a mensagem, salva no banco e devolve o texto."""
    from .config import load_module

    module = module or load_module()
    lead = db.get_lead(lead_id)
    if not lead:
        raise ValueError(f"Lead {lead_id} não encontrado.")

    user = _context(lead, module, canal)
    result = llm.chat_json(SYSTEM, user)

    texto = (result.get("mensagem") or "").strip()
    if not texto:
        raise ValueError("A IA não gerou mensagem.")

    db.update_lead(lead_id, mensagem=texto, canal=canal, status="mensagem_pronta")
    return texto


def followup_message(lead_id: int, module: dict | None = None, canal: str | None = None) -> str:
    """Gera a mensagem de follow-up pronta, escolhendo o template pela etapa e faixa.

    Regra:
      - followup_etapa define qual round (1, 2, 3)
      - faixa define o tom (rapido/medio/longo)
      - se >10 dias sem resposta, suaviza para 'longo'
    """
    from .config import load_module

    module = module or load_module()
    lead = db.get_lead(lead_id)
    if not lead:
        raise ValueError(f"Lead {lead_id} não encontrado.")

    # Determina etapa (próxima etapa a ser enviada)
    etapa = (lead.get("followup_etapa") or 0) + 1
    if etapa < 1:
        etapa = 1
    if etapa > 3:
        etapa = 3

    templates_root = (module["messages"].get("followup") or {})
    etapa_templates = templates_root.get(f"etapa{etapa}") or templates_root.get("etapa1") or {}
    negocio = module["qualify"].get("negocio", {}) or {}

    faixa = lead.get("faixa") or "frio"
    if faixa == "quente":
        chave = "rapido"
    elif faixa == "morno":
        chave = "medio"
    else:
        chave = "longo"

    template = etapa_templates.get(chave) or etapa_templates.get("medio") or etapa_templates.get("rapido", "")
    if not template:
        raise ValueError("Módulo sem template de follow-up (messages.yaml).")

    # Se já passou bastante tempo, suaviza ainda mais
    from datetime import datetime
    dias = 0
    if lead.get("followup_em"):
        try:
            alvo = datetime.strptime(str(lead["followup_em"])[:10], "%Y-%m-%d")
            dias = max(0, (datetime.now() - alvo).days)
        except ValueError:
            dias = 0
    if dias > 10 and chave != "longo" and etapa_templates.get("longo"):
        template = etapa_templates["longo"]

    # preenche campos simples direto (sem IA, é barato e instantâneo)
    texto = template
    valores = {
        "nome": lead.get("nome", "").split()[0] if lead.get("nome") else "",
        "negocio": negocio.get("nome", ""),
        "diferencial": negocio.get("diferencial", ""),
        "parcelamento": negocio.get("parcelamento", ""),
        "horario": negocio.get("horario", ""),
    }
    # escassez: condições vigentes sobrescrevem variáveis (ex.: semana X)
    try:
        from . import escassez
        for campo, valor in escassez.overrides().items():
            if campo in valores and valor:
                valores[campo] = valor
    except Exception:  # noqa: BLE001 — sem escassez: segue normal
        pass
    for campo, valor in valores.items():
        texto = texto.replace("{" + campo + "}", str(valor))

    # se sobrou placeholder, a IA completa
    if "{" in texto:
        ctx = _context(lead, module, canal or lead.get("canal") or "whatsapp")
        user = (
            f"{ctx}\n\nTEMPLATE DE FOLLOW-UP (etapa {etapa}):\n{template}\n\n"
            f"Preencha os campos e devolva o texto final pronto pra enviar.\n"
            f"Responda APENAS com JSON: {{\"mensagem\": \"...\"}}"
        )
        result = llm.chat_json(SYSTEM, user)
        texto = (result.get("mensagem") or texto).strip()

    db.update_lead(lead_id, mensagem=texto, status="followup_pronto")
    return texto


def objection_reply(lead_id: int, objecao: str, module: dict | None = None) -> str:
    """Responde a uma objeção do lead."""
    from .config import load_module

    module = module or load_module()
    lead = db.get_lead(lead_id)
    if not lead:
        raise ValueError(f"Lead {lead_id} não encontrado.")

    negocio = module["qualify"].get("negocio", {}) or {}
    catalogo = module["objections"].get("objecoes", []) or []

    user = f"""
OBJEÇÃO DO LEAD: "{objecao}"

NEGÓCIO: {negocio.get('nome','')} — {negocio.get('diferencial','')}
PARCELAMENTO: {negocio.get('parcelamento','')}

CATÁLOGO DE RESPOSTAS DO MÓDULO:
{chr(10).join(f'  - "{o.get("gatilho","")}": {o.get("resposta","")}' for o in catalogo)}

Escreva uma resposta curta, natural e em português do Brasil.
Se a objeção bater com o catálogo, use aquela resposta como base.
Responda APENAS com JSON: {{"resposta": "texto"}}
"""
    result = llm.chat_json(SYSTEM, user)
    return (result.get("resposta") or "").strip()
