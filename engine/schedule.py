"""Agendamento e lembretes de follow-up."""

from __future__ import annotations

from datetime import datetime, timedelta

from . import db

STATUS_NOVO = "novo"
PRIORIDADE = {"quente": 0, "morno": 1, "frio": 2}


def _prazo_dias(faixa: str, cfg: dict) -> int:
    fu = cfg.get("followup", {}) or {}
    if faixa == "quente":
        return int(fu.get("lead_quente", 1))
    if faixa == "morno":
        return int(fu.get("lead_morno", 3))
    return int(fu.get("lead_frio", 7))


def schedule_followup(lead_id: int, cfg: dict, days: int | None = None,
                      data: str | None = None) -> str:
    """Define a data do próximo follow-up e devolve a string da data.

    data: YYYY-MM-DD escolhido pelo usuário (tem prioridade sobre days).
    """
    lead = db.get_lead(lead_id)
    if not lead:
        raise ValueError(f"Lead {lead_id} não encontrado.")

    if data:
        data = str(data).strip()
        try:
            escolhida = datetime.strptime(data, "%Y-%m-%d")
        except ValueError:
            raise ValueError("Data inválida (use AAAA-MM-DD).")
        hoje = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        if escolhida < hoje:
            raise ValueError("Não é possível agendar para data passada.")
        db.update_lead(lead_id, followup_em=data, status="agendado")
        return data

    if days is None:
        days = _prazo_dias(lead.get("faixa", "frio"), cfg)

    data = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
    db.update_lead(lead_id, followup_em=data, status="agendado")
    return data


def due_followups(today: str | None = None, modulo: str | None = None,
                  attendant_id: int | None = None, data: str | None = None,
                  inicio: str | None = None, fim: str | None = None) -> list[dict]:
    """Leads com follow-up vencido ou para hoje.

    data:   se informado (YYYY-MM-DD), filtra somente essa data exata.
    inicio: data mínima (inclusive), YYYY-MM-DD.
    fim:    data máxima (inclusive), YYYY-MM-DD.
    """
    today = today or datetime.now().strftime("%Y-%m-%d")
    conn = db.connect()
    try:
        if data:
            sql = "SELECT * FROM leads WHERE followup_em = ?"
            args: list = [data]
        elif inicio and fim:
            sql = "SELECT * FROM leads WHERE followup_em BETWEEN ? AND ?"
            args = [inicio, fim]
        elif inicio:
            sql = "SELECT * FROM leads WHERE followup_em != '' AND followup_em >= ?"
            args = [inicio]
        elif fim:
            sql = "SELECT * FROM leads WHERE followup_em != '' AND followup_em <= ?"
            args = [fim]
        else:
            sql = """
                SELECT * FROM leads
                WHERE followup_em != '' AND followup_em <= ?
            """
            args = [today]
        if modulo:
            sql += " AND modulo = ?"
            args.append(modulo)
        if attendant_id is not None:
            sql += " AND id IN (SELECT lead_id FROM lead_attendant_assignment WHERE attendant_id = ?)"
            args.append(attendant_id)
        sql += """
            ORDER BY CASE faixa WHEN 'quente' THEN 0 WHEN 'morno' THEN 1 ELSE 2 END,
                     followup_em
        """
        rows = conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark(lead_id: int, status: str) -> None:
    """Atualiza o status de um lead e incrementa followup_etapa ao enviar."""
    allowed = {
        "novo", "qualificado", "mensagem_pronta", "followup_pronto", "enviado",
        "respondeu", "agendado", "reuniao_marcada", "fechado", "perdido",
    }
    if status not in allowed:
        raise ValueError(f"Status inválido: {status}. Use um de: {', '.join(sorted(allowed))}")
    lead = db.get_lead(lead_id)
    etapa = (lead.get("followup_etapa") or 0) if lead else 0
    if status == "enviado":
        etapa += 1
    db.update_lead(lead_id, status=status, followup_etapa=etapa)


def agenda(lead_id: int, quando: str, cfg: dict) -> str:
    """Registra uma reunião marcada. 'quando' no formato YYYY-MM-DD ou texto livre."""
    try:
        data = datetime.strptime(quando, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        data = quando  # texto livre tipo "quinta 14h"
    db.update_lead(lead_id, followup_em=data, status="reuniao_marcada")
    return data


def summary(cfg: dict, modulo: str | None = None, attendant_id: int | None = None) -> dict:
    """Resumo geral para o painel (opcionalmente de um módulo e/ou de um atendente)."""
    c = db.counts(modulo=modulo, attendant_id=attendant_id)
    due = due_followups(modulo=modulo, attendant_id=attendant_id)
    return {
        "totais": c.get("total", 0),
        "por_status": {k: v for k, v in c.items() if k != "total"},
        "followups_hoje": len(due),
        "lista_followups": due,
    }


def followup_queue(cfg: dict) -> list[dict]:
    """Leads que precisam de follow-up, já com mensagem pronta.

    Junta a lista de vencidos com a mensagem gerada pela IA/template,
    pra você só copiar e colar.
    """
    from . import compose as _compose

    out = []
    for lead in due_followups():
        item = dict(lead)
        try:
            item["mensagem_pronta"] = _compose.followup_message(lead["id"])
        except Exception as exc:  # noqa: BLE001
            item["mensagem_pronta"] = ""
            item["erro"] = str(exc)
        out.append(item)
    return out
