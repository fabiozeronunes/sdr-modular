"""Atendimento conversacional — a IA responde o lead usando a base .md.

Human-in-the-loop: a IA monta a resposta; você copia o texto ou baixa o
áudio e envia na mão (WhatsApp). Sem envio automático (LGPD + ban).

A conversa fica gravada em `conversas` (lead / ia / operador).
A preferência do lead ('texto' | 'voz') fica em leads.preferencia e
decide se o painel destaca copiar texto ou baixar nota de voz.

Modo automático: quando ativado, a IA gera automaticamente a nota de voz
se o lead preferir 'voz', após responder a mensagem.
"""

from __future__ import annotations

import json

from . import db, knowledge, llm

SYSTEM = """Você é o atendente de uma empresa brasileira falando com um lead pelo WhatsApp.

Você recebe:
1. A BASE DE CONHECIMENTO (empresa, produtos, preços, objeções, pagamento) — fonte da verdade.
2. Dados do lead e histórico da conversa.
3. A última mensagem do lead.

Regras:
- Responda em português do Brasil, tom natural de WhatsApp: curto, direto, humano.
- Máximo 4 linhas. Sem emojis excessivos (no máximo 1).
- Use APENAS informações da base de conhecimento. Não invente preço, endereço, prazo ou dado que não esteja lá.
- Se o lead perguntar preço/pagamento, responda com o que diz a base (PIX, boleto, parcelamento).
- Se o lead pedir para falar depois ou desistir, seja educado e encerre.
- Não mencione que você é uma IA. Assine apenas se pedirem.
- Responda SOMENTE com o texto da mensagem. Nada de aspas, nada de cabeçalho."""

PERGUNTA_ESCOLHA = (
    "Oi, {nome}! Antes de começarmos: você prefere ser atendido por "
    "*texto* ou por *áudio (voz gravada)*? É só responder 'texto' ou 'voz'."
)


def _detectar_preferencia(texto: str) -> str:
    """Se a mensagem do lead indicar a escolha, devolve 'texto'/'voz', senão ''."""
    t = (texto or "").strip().lower()
    if any(p in t for p in ("voz", "áudio", "audio", "gravar", "ouvir", "falado")):
        return "voz"
    if any(p in t for p in ("texto", "escrito", "escreve", "digitado", "mensagem de texto")):
        return "texto"
    return ""


def _contexto_lead(lead: dict) -> str:
    respostas = {}
    try:
        respostas = json.loads(lead.get("respostas") or "{}")
    except (json.JSONDecodeError, TypeError):
        pass
    linhas = "\n".join(f"  {k}: {v}" for k, v in respostas.items()) or "  (ainda não qualificado)"
    return f"""
LEAD:
  nome: {lead.get('nome', '')}
  telefone: {lead.get('telefone', '')}
  empresa: {lead.get('empresa', '')}
  status: {lead.get('status', '')}
  faixa: {lead.get('faixa', '') or 'não qualificado'}
  preferência de atendimento: {lead.get('preferencia') or 'não informada'}

RESPOSTAS DA QUALIFICAÇÃO:
{linhas}"""


def _contexto_historico(mensagens: list[dict]) -> str:
    if not mensagens:
        return "  (conversa ainda não iniciada)"
    linhas = []
    for m in mensagens[-12:]:
        quem = {"lead": "LEAD", "ia": "EMPRESA", "operador": "OPERADOR"}.get(m.get("papel"), "?")
        linhas.append(f"  [{quem}]: {m.get('texto', '')}")
    return "\n".join(linhas)


def pergunta_escolha(lead: dict) -> str:
    """Mensagem para o lead escolher entre texto ou voz gravada."""
    nome = (lead.get("nome") or "").split()[0]
    return PERGUNTA_ESCOLHA.format(nome=nome)


def responder(lead_id: int, texto_lead: str, modulo: str | None = None,
              audio: str = "",
              modo_automatico: bool = False) -> dict:
    """Registra a mensagem do lead (com áudio, se veio nota de voz), detecta a
    preferência e gera a resposta da IA.

    Se modo_automatico=True e o lead preferir 'voz', a voz é gerada automaticamente
    após a resposta da IA (usando edge-tts). O áudio fica disponível em data/voz/
    e o painel atualiza para mostrar o áudio pronto.

    Retorna {'resposta', 'preferencia', 'lead_preferencia', 'audio_gerado'}.
    """
    lead = db.get_lead(lead_id)
    if not lead:
        raise ValueError("Lead não encontrado.")

    texto_lead = (texto_lead or "").strip()
    if not texto_lead:
        raise ValueError("Escreva a mensagem do lead.")

    # 1. grava a fala do lead (áudio = arquivo transcrito, tocável na conversa)
    db.add_mensagem(lead_id, "lead", texto_lead, audio=audio or "")

    # 2. se ele escolheu, guarda a preferência
    escolha = _detectar_preferencia(texto_lead)
    if escolha and escolha != lead.get("preferencia"):
        db.set_preferencia(lead_id, escolha)
        lead = db.get_lead(lead_id)

    # 3. monta o contexto e pergunta à IA
    base = knowledge.read(modulo or lead.get("modulo"))
    conteudo_base = base.get("conteudo") or "(base de conhecimento vazia — edite na aba Conhecimento)"

    historico = db.historico(lead_id)
    user = f"""BASE DE CONHECIMENTO:
{conteudo_base}

{_contexto_lead(lead)}

HISTÓRICO DA CONVERSA:
{_contexto_historico(historico)}

MENSAGEM ATUAL DO LEAD:
{texto_lead}"""

    resposta = llm.chat(SYSTEM, user)
    if not resposta or not resposta.strip():
        raise RuntimeError("A IA não devolveu resposta. Tente novamente.")

    # 4. grava a resposta da IA
    db.add_mensagem(lead_id, "ia", resposta.strip())

    # 5. se o modo automático está ativo, gera voz da resposta da IA
    #    - se o lead tem preferência 'voz' salva, gera áudio
    #    - se não tem preferência, gera áudio de qualquer modo (modo automático)
    audio_gerado = None
    if modo_automatico:
        try:
            from . import voz
            # Se o lead tem preferência 'voz', usa a voz salva; senão usa francisca
            tts_voz = lead.get("preferencia") == "voz" and lead.get("voz_tts") or "francisca"
            audio_result = voz.sintetizar(resposta.strip(), voz=tts_voz)
            # audio_result = {'arquivo', 'url', 'bytes', 'voz'}
            db.add_mensagem(lead_id, "ia", resposta.strip(), audio=audio_result.get("arquivo", ""))
            audio_gerado = audio_result.get("arquivo")
        except Exception as e:  # noqa: BLE001
            print(f"Erro ao gerar voz automática: {e}")

    # 6. se o lead escolheu, atualiza status para 'respondido'
    if lead.get("status") in ("novo", "mensagem_pronta", "enviado"):
        db.update_lead(lead_id, status="respondido")

    return {
        "resposta": resposta.strip(),
        "preferencia": escolha,
        "lead_preferencia": (db.get_lead(lead_id) or {}).get("preferencia", ""),
        "audio_gerado": audio_gerado,
    }


def registrar_envio(lead_id: int, texto: str, audio: str = "") -> dict:
    """Operador confirmou que enviou a resposta ao lead."""
    db.add_mensagem(lead_id, "operador", texto or "(enviado)", audio=audio)
    db.update_lead(lead_id, status="enviado")
    return {"ok": True}
