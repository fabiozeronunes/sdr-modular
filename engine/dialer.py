"""Discador — liga para a lista de leads, qualifica e envia para atendimento.

Fluxo da campanha:
    fila → discando → tocando → atendida/sem_resposta → qualificação (IA)
        → mensagem pronta → atendimento IA ou manual (texto ou voz)

Adaptadores de PABX:
    'demo' — simulador local (não faz chamada real; avança os estados sozinho
             para você treinar a operação e ver o fluxo completo).
    'http' — API HTTP genérica: POST {url}/call com o número. A PABX reporta
             de volta via webhook (POST /api/discador/webhook com call_id+status).
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
import uuid

from . import compose, db, voz
from .config import load_module

_LOCK = threading.Lock()

# estado do lead na campanha
NA_FILA = "na_fila"
DISCANDO = "discando"
TOCANDO = "tocando"
ATENDIDA = "atendida"
SEM_RESPOSTA = "sem_resposta"
OCUPADO = "ocupado"
FALHOU = "falhou"
CONCLUIDA = "concluida"

DEMO_ESTADOS = {
    # (de, segundos_min, para)
    NA_FILA: (0.5, DISCANDO),
    DISCANDO: (2.0, TOCANDO),
    TOCANDO: (3.0, None),  # para None → decide atendida/sem_resposta
}

MAX_POR_TICK = 1  # processa 1 chamada automática por tick (evita lote de IA)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


# ------------------------------------------------------------- PABX

def listar_pabx() -> list[dict]:
    conn = db.connect()
    rows = [dict(r) for r in conn.execute("SELECT * FROM pabx ORDER BY id")]
    conn.close()
    return rows


def salvar_pabx(data: dict) -> dict:
    """Cria/atualiza uma empresa PABX. data: {id?, nome, tipo, url, token,
    numero_origem}. Retorna o registro (id preenchido)."""
    nome = (data.get("nome") or "").strip()
    if not nome:
        raise ValueError("Informe o nome da empresa PABX.")
    tipo = (data.get("tipo") or "demo").lower()
    if tipo not in ("demo", "http"):
        raise ValueError("Tipo inválido: use 'demo' ou 'http'.")
    url = (data.get("url") or "").strip()
    if tipo == "http" and not url:
        raise ValueError("Para tipo HTTP, informe a URL da API da PABX.")

    conn = db.connect()
    if data.get("id"):
        row = conn.execute(
            "UPDATE pabx SET nome=?, tipo=?, url=?, token=?, numero_origem=? "
            "WHERE id=? RETURNING *",
            (nome, tipo, url, (data.get("token") or "").strip(),
             (data.get("numero_origem") or "").strip(), int(data["id"])),
        ).fetchone()
    else:
        row = conn.execute(
            "INSERT INTO pabx (nome, tipo, url, token, numero_origem, ativo, "
            "criado_em) VALUES (?,?,?,?,?,0,?) RETURNING *",
            (nome, tipo, url, (data.get("token") or "").strip(),
             (data.get("numero_origem") or "").strip(), _now()),
        ).fetchone()
    conn.commit()
    out = dict(row)
    conn.close()
    return out


def remover_pabx(pabx_id: int) -> None:
    conn = db.connect()
    conn.execute("UPDATE ligacoes SET pabx_id=0 WHERE pabx_id=?", (pabx_id,))
    conn.execute("DELETE FROM pabx WHERE id=?", (pabx_id,))
    conn.commit()
    conn.close()


def ativar_pabx(pabx_id: int) -> dict:
    conn = db.connect()
    row = conn.execute("SELECT * FROM pabx WHERE id=?", (pabx_id,)).fetchone()
    if not row:
        raise ValueError("Empresa PABX não encontrada.")
    conn.execute("UPDATE pabx SET ativo=0")
    conn.execute("UPDATE pabx SET ativo=1 WHERE id=?", (pabx_id,))
    conn.commit()
    conn.close()
    return dict(row)


def pabx_ativo() -> dict | None:
    conn = db.connect()
    row = conn.execute(
        "SELECT * FROM pabx WHERE ativo=1 ORDER BY id LIMIT 1"
    ).fetchone()
    if not row:
        conn.close()
        return None
    return dict(row)


# --------------------------------------------------------- campanha

def _selecionar_leads(filtro: dict, limite: int) -> list[dict]:
    """Leads do módulo com status/faixa do filtro e sem ligação em andamento."""
    modulo = filtro.get("modulo")
    status = filtro.get("status") or ""
    faixa = filtro.get("faixa") or ""

    conn = db.connect()
    sql = """
        SELECT l.* FROM leads l
        WHERE NOT EXISTS (
            SELECT 1 FROM ligacoes g
            WHERE g.lead_id = l.id
              AND g.status IN ('na_fila','discando','tocando','atendida')
        )
    """
    params: list = []
    if modulo:
        sql += " AND l.modulo = ?"
        params.append(modulo)
    if status:
        sql += " AND l.status = ?"
        params.append(status)
    if faixa:
        sql += " AND l.faixa = ?"
        params.append(faixa)
    sql += " ORDER BY l.id LIMIT ?"
    params.append(max(1, int(limite or 50)))
    rows = [dict(r) for r in conn.execute(sql, params)]
    conn.close()
    return rows


def iniciar_campanha(filtro: dict, destino: str, pabx_id: int = 0,
                     limite: int = 50, com_voz: bool = False,
                     automatico: bool = True) -> dict:
    """Monta a fila de ligações. Retorna {'inseridos', 'fila'}."""
    if destino not in ("ia", "manual"):
        raise ValueError("Destino inválido: escolha 'ia' ou 'manual'.")
    leads = _selecionar_leads(filtro, limite)
    if not leads:
        raise ValueError(
            "Nenhum lead elegível no filtro (módulo/status/faixa)."
        )

    conn = db.connect()
    n = 0
    for ld in leads:
        exists = conn.execute(
            "SELECT id FROM ligacoes WHERE lead_id=? AND status='na_fila'",
            (ld["id"],),
        ).fetchone()
        if exists:
            continue
        conn.execute(
            "INSERT INTO ligacoes (lead_id, pabx_id, destino, automatico, "
            "com_voz, status, criado_em, atualizado_em) VALUES "
            "(?,?,?,?,?,'na_fila',?,?)",
            (ld["id"], int(pabx_id or 0), destino,
             1 if automatico else 0, 1 if com_voz else 0, _now(), _now()),
        )
        n += 1
    conn.commit()
    conn.close()
    return {"inseridos": n, "fila": len(fila())}


def fila() -> list[dict]:
    conn = db.connect()
    rows = [dict(r) for r in conn.execute(
        "SELECT g.*, l.nome, l.telefone, l.faixa, l.score AS lead_score "
        "FROM ligacoes g JOIN leads l ON l.id = g.lead_id "
        "WHERE g.status IN ('na_fila','discando','tocando','atendida') "
        "ORDER BY g.id"
    )]
    conn.close()
    return rows


def historico_ligacoes(limite: int = 60) -> list[dict]:
    conn = db.connect()
    rows = [dict(r) for r in conn.execute(
        "SELECT g.*, l.nome, l.telefone, l.faixa, l.score AS lead_score "
        "FROM ligacoes g JOIN leads l ON l.id = g.lead_id "
        "ORDER BY g.id DESC LIMIT ?", (limite,)
    )]
    conn.close()
    return rows


def ligacao(ligacao_id: int) -> dict | None:
    conn = db.connect()
    row = conn.execute(
        "SELECT g.*, l.nome, l.telefone, l.faixa, l.score AS lead_score "
        "FROM ligacoes g JOIN leads l ON l.id = g.lead_id WHERE g.id=?",
        (ligacao_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def _atualizar_ligacao(ligacao_id: int, **fields) -> None:
    if not fields:
        return
    fields["atualizado_em"] = _now()
    sets = ", ".join(f"{k}=?" for k in fields)
    conn = db.connect()
    conn.execute(
        f"UPDATE ligacoes SET {sets} WHERE id=?",
        (*fields.values(), ligacao_id),
    )
    conn.commit()
    conn.close()


def descartar(ligacao_id: int) -> dict:
    """Cancela uma ligação na fila (não liga)."""
    _atualizar_ligacao(ligacao_id, status="descartada")
    return ligacao(ligacao_id) or {}


# ------------------------------------------------- discador manual

def _find_lead_by_telefone(numero: str) -> dict | None:
    """Busca lead existente pelo telefone (parcial, só dígitos)."""
    limpo = "".join(ch for ch in (numero or "") if ch.isdigit())
    if not limpo:
        return None
    conn = db.connect()
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM leads").fetchall()]
        for l in rows:
            tel = "".join(ch for ch in (l.get("telefone") or "") if ch.isdigit())
            if not tel:
                continue
            if tel.endswith(limpo) or limpo.endswith(tel) or \
               tel[-8:] == limpo[-8:]:
                return l
        return None
    finally:
        conn.close()


def discar_manual(numero: str, nome: str = "", lead_id: int = 0) -> dict:
    """Discador manual: disca um número digitado ou um lead escolhido.

    - acha o lead pelo telefone; se não existir, cria um lead novo
    - cria a ligação (status='discando', automatico=0 — não entra na
      qualificação automática da campanha)
    - PABX demo: o _demo_tick avança os estados (discando→tocando→…)
    - PABX http: chama discar_http e guarda o call_id
    """
    numero = (numero or "").strip()
    if not numero:
        raise ValueError("Informe o número para discar.")

    lead = None
    if lead_id:
        lead = db.get_lead(int(lead_id))
    if not lead:
        lead = _find_lead_by_telefone(numero)
    if not lead:
        novo_id = db.insert_lead({
            "nome": (nome or numero).strip(),
            "telefone": numero,
            "origem": "discador",
            "canal": "ligacao",
        })
        lead = db.get_lead(int(novo_id)) if novo_id else None
    if not lead:
        raise ValueError("Não foi possível criar o lead para o número.")

    pabx = pabx_ativo() or {"id": 0, "tipo": "demo", "url": "", "token": ""}

    conn = db.connect()
    row = conn.execute(
        "INSERT INTO ligacoes (lead_id, pabx_id, destino, automatico, "
        "com_voz, status, observacao, criado_em, atualizado_em) VALUES "
        "(?,?,?,0,0,'discando',?,?,?) RETURNING *",
        (lead["id"], int(pabx.get("id") or 0), "manual",
         "discagem manual", _now(), _now()),
    ).fetchone()
    conn.commit()
    conn.close()
    g = dict(row)

    if pabx.get("tipo") == "http":
        try:
            r = discar_http(lead, pabx)
            call_id = str(r.get("call_id") or r.get("id") or "")
            _atualizar_ligacao(g["id"], call_id=call_id,
                               observacao=str(r.get("message", "")))
            g = ligacao(g["id"]) or g
        except Exception as exc:  # noqa: BLE001
            _atualizar_ligacao(g["id"], status=FALHOU, observacao=str(exc))
            g = ligacao(g["id"]) or g

    return {"ok": True, "ligacao": g, "lead": lead,
            "pabx": {"tipo": pabx.get("tipo", "demo")}}


def encerrar_manual(ligacao_id: int) -> dict:
    """Encerra uma ligação manual em andamento (vira 'concluida')."""
    g = ligacao(ligacao_id)
    if not g:
        raise ValueError("Ligação não encontrada.")
    if g["status"] in (CONCLUIDA, "descartada"):
        return {"ok": True, "ligacao": g}
    _atualizar_ligacao(ligacao_id, status=CONCLUIDA,
                       observacao="encerrada manualmente")
    return {"ok": True, "ligacao": ligacao(ligacao_id)}


def ultimas_manuais(limite: int = 8) -> list[dict]:
    """Últimas ligações manuais (para o campo 'últimos números')."""
    conn = db.connect()
    rows = [dict(r) for r in conn.execute(
        "SELECT g.id, g.destino, g.status, g.criado_em, l.nome, l.telefone "
        "FROM ligacoes g JOIN leads l ON l.id = g.lead_id "
        "WHERE g.destino='manual' ORDER BY g.id DESC LIMIT ?",
        (limite,),
    )]
    conn.close()
    return rows


def parar_campanha() -> dict:
    """Esvazia a fila: remove ligações em na_fila."""
    conn = db.connect()
    conn.execute("DELETE FROM ligacoes WHERE status='na_fila'")
    conn.commit()
    conn.close()
    return {"ok": True}


# ------------------------------------------------------- discar (demo)

def discar_proximo(pabx_id: int | None = None) -> dict | None:
    """Tira a próxima ligação da fila e a discando (para PABX demo)."""
    conn = db.connect()
    row = conn.execute(
        "SELECT g.id FROM ligacoes g WHERE g.status='na_fila' "
        "ORDER BY g.id LIMIT 1"
    ).fetchone()
    conn.close()
    if not row:
        return None
    lid = int(row["id"])
    _atualizar_ligacao(lid, status=DISCANDO)
    return ligacao(lid)


def _demo_tick() -> None:
    """Avança os estados das ligações da PABX demo com o tempo.

    Disca uma ligação por vez (como um discador real): só puxa da fila
    quando nenhuma outra chamada está em andamento.
    """
    conn = db.connect()
    now = time.time()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM ligacoes WHERE status IN "
        "('na_fila','discando','tocando','atendida') ORDER BY id"
    )]
    conn.close()

    em_andamento = any(r["status"] in (DISCANDO, TOCANDO) for r in rows)

    for g in rows:
        try:
            atualizado = datetime_ts(g.get("atualizado_em") or g["criado_em"])
        except Exception:  # noqa: BLE001
            continue
        seg = now - atualizado

        if g["status"] == NA_FILA:
            # começa a discar sozinho quando não há outra chamada ativa
            if not em_andamento and seg >= 1.0:
                _atualizar_ligacao(g["id"], status=DISCANDO)
                em_andamento = True
        elif g["status"] == DISCANDO:
            if seg >= 2.0:
                _atualizar_ligacao(g["id"], status=TOCANDO)
        elif g["status"] == TOCANDO:
            if seg >= 3.0:
                # ~65% atende, 35% não atende (simulação)
                if int(g["id"]) % 3 == 0:
                    _atualizar_ligacao(g["id"], status=SEM_RESPOSTA)
                else:
                    _atualizar_ligacao(g["id"], status=ATENDIDA)


def discar_proximo_http(pabx: dict) -> dict | None:
    """Disca a próxima da fila usando a API HTTP da PABX real."""
    conn = db.connect()
    row = conn.execute(
        "SELECT id FROM ligacoes WHERE status='na_fila' ORDER BY id LIMIT 1"
    ).fetchone()
    conn.close()
    if not row:
        return None
    lid = int(row["id"])
    _atualizar_ligacao(lid, status=DISCANDO)
    g = ligacao(lid)
    lead = db.get_lead(g["lead_id"]) if g else None
    if not lead:
        _atualizar_ligacao(lid, status=FALHOU,
                           observacao="lead não encontrado")
        return None
    try:
        r = discar_http(lead, pabx)
        call_id = str(r.get("call_id") or r.get("id") or "")
        _atualizar_ligacao(lid, call_id=call_id,
                           observacao=str(r.get("message", "")))
    except Exception as exc:  # noqa: BLE001
        _atualizar_ligacao(lid, status=FALHOU, observacao=str(exc))
    return ligacao(lid)


def datetime_ts(s: str) -> float:
    return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


# ------------------------------------------------- qualificação/IA

def qualificar(ligacao_id: int, respostas: dict | None = None) -> dict:
    """Qualifica o lead da ligação com a IA (score/faixa) e grava no
    histórico da ligação. respostas: dict opcional de respostas novas
    (ex.: o que o lead falou na chamada)."""
    from . import qualify as qualify_mod

    g = ligacao(ligacao_id)
    if not g:
        raise ValueError("Ligação não encontrada.")

    lead = db.get_lead(g["lead_id"])
    if not lead:
        raise ValueError("Lead não encontrado.")

    if respostas:
        try:
            atual = json.loads(lead.get("respostas") or "{}")
        except json.JSONDecodeError:
            atual = {}
        atual.update(respostas)
        db.update_lead(
            g["lead_id"],
            respostas=json.dumps(atual, ensure_ascii=False),
        )

    result = qualify_mod.qualify_lead(g["lead_id"])

    faixa = result.get("faixa", "")
    resultado = "qualificado" if faixa in ("quente", "morno") else "nao_qualificado"

    _atualizar_ligacao(
        ligacao_id,
        score=int(result.get("score", 0)),
        faixa=faixa,
        respostas=json.dumps(result.get("respostas") or {}, ensure_ascii=False),
        resultado=resultado,
        observacao=str(result.get("resumo", "")),
    )
    return {**result, "ligacao_id": ligacao_id}


def enviar_atendimento(ligacao_id: int, com_voz: bool | None = None,
                       destino: str | None = None) -> dict:
    """Gera a mensagem do lead (compose) e prepara o atendimento.

    - destino 'ia': mensagem fica pronta na aba Atendimento para a IA
      (ou operador) responder — status vira 'mensagem_pronta'.
    - destino 'manual': mensagem pronta para o operador copiar/enviar.
    - com_voz=True: gera a nota de voz da mensagem (edge-tts).
    """
    g = ligacao(ligacao_id)
    if not g:
        raise ValueError("Ligação não encontrada.")
    lead = db.get_lead(g["lead_id"])
    if not lead:
        raise ValueError("Lead não encontrado.")

    if g.get("resultado") and g.get("resultado") != "":
        raise ValueError(
            "Qualifique a ligação antes de enviar para atendimento."
        )

    if destino in ("ia", "manual"):
        dest = destino
    else:
        dest = g.get("destino") or "ia"
    voz_on = g.get("com_voz") if com_voz is None else com_voz

    # mensagem de abordagem pronta
    try:
        module_cfg = load_module(lead.get("modulo"))
    except Exception:  # noqa: BLE001
        module_cfg = None
    texto = compose.compose(g["lead_id"], canal="whatsapp",
                            module=module_cfg)

    audio = ""
    if voz_on:
        try:
            r = voz.sintetizar(texto)
            audio = r.get("arquivo", "")
        except Exception as exc:  # noqa: BLE001
            print(f"discador: falha ao gerar voz: {exc}")

    _atualizar_ligacao(
        ligacao_id,
        status=CONCLUIDA,
        destino=dest,
        com_voz=1 if voz_on else 0,
        mensagem=texto,
        audio=audio,
        resultado="enviado_ia" if dest == "ia" else "enviado_manual",
    )

    return {
        "ligacao_id": ligacao_id,
        "lead_id": g["lead_id"],
        "destino": dest,
        "mensagem": texto,
        "audio": audio,
        "lead_status": db.get_lead(g["lead_id"]).get("status"),
    }


def tick(automatico: bool | None = None) -> dict:
    """Um passo do discador (a chamada pode ser um PABX demo).

    - demo: avança os estados (na_fila → discando → tocando → …)
    - se automatico=True (ou a ligação marcou automatico=1) e a chamada
      está atendida: qualifica e envia para atendimento na sequência.
    """
    if _LOCK.locked():
        return {"ok": True, "ocupado": True}

    with _LOCK:
        pabx = pabx_ativo()
        # avança simulação (demo) ou disca a próxima via API (http)
        if not pabx or pabx.get("tipo") == "demo":
            _demo_tick()
        else:
            discar_proximo_http(pabx)

        # pipeline automático: atendida → qualificar → enviar
        processadas = 0
        conn = db.connect()
        pendentes = [dict(r) for r in conn.execute(
            "SELECT * FROM ligacoes WHERE status=? AND automatico=1 "
            "ORDER BY id LIMIT ?", (ATENDIDA, MAX_POR_TICK)
        )]
        conn.close()

        for g in pendentes:
            if automatico is False:
                break
            try:
                qualificar(g["id"])
                enviar_atendimento(g["id"])
                processadas += 1
            except Exception as exc:  # noqa: BLE001
                _atualizar_ligacao(g["id"], status=FALHOU,
                                   observacao=str(exc))
                print(f"discador: erro ao processar ligação {g['id']}: {exc}")

    return {
        "ok": True,
        "processadas": processadas,
        "resumo": resumo(),
        "fila": fila(),
        "ligacoes": historico_ligacoes(),
    }


def resumo() -> dict:
    conn = db.connect()
    total = conn.execute("SELECT COUNT(*) c FROM ligacoes").fetchone()["c"]
    por_status = {
        r["status"]: r["c"] for r in conn.execute(
            "SELECT status, COUNT(*) c FROM ligacoes GROUP BY status"
        )
    }
    qualificadas = conn.execute(
        "SELECT COUNT(*) c FROM ligacoes WHERE faixa != ''"
    ).fetchone()["c"]
    enviadas = conn.execute(
        "SELECT COUNT(*) c FROM ligacoes WHERE resultado LIKE 'enviado%'"
    ).fetchone()["c"]
    conn.close()
    return {
        "total": total,
        "por_status": por_status,
        "qualificadas": qualificadas,
        "enviadas": enviadas,
        "na_fila": por_status.get(NA_FILA, 0),
        "em_andamento": sum(por_status.get(s, 0)
                            for s in (DISCANDO, TOCANDO)),
        "ligacoes_discando": por_status.get(DISCANDO, 0),
        "ligacoes_tocando": por_status.get(TOCANDO, 0),
        "falharam": por_status.get(FALHOU, 0),
    }


# ------------------------------------------------------------ webhook

def webhook(payload: dict) -> dict:
    """Callback de uma PABX real (tipo http).

    payload: {call_id, status, numero?, duracao?, gravacao?, ...}
    status aceitos: discando|tocando|atendida|sem_resposta|ocupado|falhou
    """
    call_id = str(payload.get("call_id") or "").strip()
    status = str(payload.get("status") or "").strip().lower()
    if not call_id:
        raise ValueError("call_id ausente no payload.")
    if status not in (DISCANDO, TOCANDO, ATENDIDA, SEM_RESPOSTA, OCUPADO,
                      FALHOU, CONCLUIDA):
        raise ValueError(f"status inválido: {status}")

    conn = db.connect()
    row = conn.execute(
        "SELECT id FROM ligacoes WHERE call_id=? ORDER BY id DESC LIMIT 1",
        (call_id,),
    ).fetchone()
    conn.close()
    if not row:
        raise ValueError(f"Ligação com call_id {call_id} não encontrada.")

    lid = int(row["id"])
    extras = {}
    if payload.get("duracao"):
        extras["observacao"] = f"duração {payload['duracao']}s"
    if payload.get("gravacao"):
        extras["audio"] = str(payload["gravacao"])
    _atualizar_ligacao(lid, status=status, **extras)
    return {"ok": True, "status": status, "ligacao_id": lid}


# ------------------------------------------------------- discar (http)

def discar_http(lead: dict, pabx: dict) -> dict:
    """Disca via API HTTP genérica (tipo 'http').

    POST {pabx.url}/call com JSON: {numero, lead_id, origem}
    Headers: Authorization: Bearer {pabx.token}
    Espera: {"call_id": "..."} — se vier, grava na ligação.
    """
    url = (pabx.get("url") or "").rstrip("/") + "/call"
    body = json.dumps({
        "numero": lead.get("telefone", ""),
        "lead_id": lead.get("id"),
        "origem": pabx.get("numero_origem") or "",
        "text": lead.get("mensagem") or "",
    }).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if pabx.get("token"):
        req.add_header("Authorization", f"Bearer {pabx['token']}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode() or "{}")
