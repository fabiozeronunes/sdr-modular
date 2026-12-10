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


def schedule_followup(lead_id: int, cfg: dict, days: int | None = None) -> str:
    """Define a data do próximo follow-up e devolve a string da data."""
    lead = db.get_lead(lead_id)
    if not lead:
        raise ValueError(f"Lead {lead_id} não encontrado.")

    if days is None:
        days = _prazo_dias(lead.get("faixa", "frio"), cfg)

    data = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
    db.update_lead(lead_id, followup_em=data, status="agendado")
    return data


def due_followups(today: str | None = None, modulo: str | None = None) -> list[dict]:
    """Leads com follow-up vencido ou para hoje."""
    today = today or datetime.now().strftime("%Y-%m-%d")
    conn = db.connect()
    try:
        sql = """
            SELECT * FROM leads
            WHERE followup_em != '' AND followup_em <= ?
        """
        args: list = [today]
        if modulo:
            sql += " AND modulo = ?"
            args.append(modulo)
        sql += """
            ORDER BY CASE faixa WHEN 'quente' THEN 0 WHEN 'morno' THEN 1 ELSE 2 END,
                     followup_em
        """
        rows = conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark(lead_id: int, status: str) -> None:
    """Atualiza o status de um lead."""
    allowed = {
        "novo", "qualificado", "mensagem_pronta", "followup_pronto", "enviado",
        "respondeu", "agendado", "reuniao_marcada", "fechado", "perdido",
    }
    if status not in allowed:
        raise ValueError(f"Status inválido: {status}. Use um de: {', '.join(sorted(allowed))}")
    db.update_lead(lead_id, status=status)


def agenda(lead_id: int, quando: str, cfg: dict) -> str:
    """Registra uma reunião marcada. 'quando' no formato YYYY-MM-DD ou texto livre."""
    try:
        data = datetime.strptime(quando, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        data = quando  # texto livre tipo "quinta 14h"
    db.update_lead(lead_id, followup_em=data, status="reuniao_marcada")
    return data


def summary(cfg: dict, modulo: str | None = None) -> dict:
    """Resumo geral para o painel (opcionalmente de um módulo)."""
    c = db.counts(modulo=modulo)
    due = due_followups(modulo=modulo)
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
