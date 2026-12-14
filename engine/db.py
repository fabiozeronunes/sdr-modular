"""Banco SQLite de leads."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nome        TEXT NOT NULL,
    telefone    TEXT DEFAULT '',
    email       TEXT DEFAULT '',
    empresa     TEXT DEFAULT '',
    origem      TEXT DEFAULT 'csv',
    canal       TEXT DEFAULT 'whatsapp',
    modulo      TEXT DEFAULT 'odontologia',
    preferencia TEXT DEFAULT '',
    status      TEXT DEFAULT 'novo',
    score       INTEGER DEFAULT 0,
    faixa       TEXT DEFAULT '',
    respostas   TEXT DEFAULT '{}',
    mensagem    TEXT DEFAULT '',
    observacao  TEXT DEFAULT '',
    followup_em TEXT DEFAULT '',
    followup_etapa INTEGER DEFAULT 0,
    criado_em   TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    attendant_id INTEGER DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT 'attendant',  -- 'admin' | 'attendant'
    criado_em   TEXT NOT NULL
);

-- Tabela de atribui��o de leads a atendentes (muitos-para-muitos)
-- Um lead pode ser compartilhado entre m�ltiplos atendentes
CREATE TABLE IF NOT EXISTS lead_attendant_assignment (
    lead_id     INTEGER NOT NULL,
    attendant_id INTEGER NOT NULL,
    PRIMARY KEY (lead_id, attendant_id),
    FOREIGN KEY (lead_id) REFERENCES leads(id) ON DELETE CASCADE,
    FOREIGN KEY (attendant_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS conversas (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id     INTEGER NOT NULL,
    papel       TEXT NOT NULL,          -- 'lead' | 'ia' | 'operador'
    texto       TEXT NOT NULL,
    audio       TEXT DEFAULT '',        -- arquivo de voz gerado (se houver)
    criado_em   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pabx (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    nome          TEXT NOT NULL,
    tipo          TEXT DEFAULT 'demo',   -- 'demo' | 'http'
    url           TEXT DEFAULT '',
    token         TEXT DEFAULT '',
    numero_origem TEXT DEFAULT '',
    ativo         INTEGER DEFAULT 0,
    criado_em     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversas (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id     INTEGER NOT NULL,
    papel       TEXT NOT NULL,          -- 'lead' | 'ia' | 'operador'
    texto       TEXT NOT NULL,
    audio       TEXT DEFAULT '',        -- arquivo de voz gerado (se houver)
    criado_em   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pabx (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    nome          TEXT NOT NULL,
    tipo          TEXT DEFAULT 'demo',   -- 'demo' | 'http'
    url           TEXT DEFAULT '',
    token         TEXT DEFAULT '',
    numero_origem TEXT DEFAULT '',
    ativo         INTEGER DEFAULT 0,
    criado_em     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ligacoes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id       INTEGER NOT NULL,
    pabx_id       INTEGER DEFAULT 0,
    call_id       TEXT DEFAULT '',
    status        TEXT DEFAULT 'na_fila',  -- na_fila|discando|tocando|atendida|sem_resposta|ocupado|falhou|concluida|descartada
    resultado     TEXT DEFAULT '',         -- qualificado|nao_qualificado|enviado_ia|enviado_manual
    score         INTEGER DEFAULT 0,
    faixa         TEXT DEFAULT '',
    respostas     TEXT DEFAULT '{}',
    destino       TEXT DEFAULT '',         -- 'ia' | 'manual'
    automatico    INTEGER DEFAULT 0,
    com_voz       INTEGER DEFAULT 0,
    mensagem      TEXT DEFAULT '',
    audio         TEXT DEFAULT '',
    observacao    TEXT DEFAULT '',
    criado_em     TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);
"""

DEFAULT_MODULO = "odontologia"


def connect() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Adiciona colunas que faltam em bancos criados antes."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(leads)")}
    if "modulo" not in cols:
        conn.execute(f"ALTER TABLE leads ADD COLUMN modulo TEXT DEFAULT '{DEFAULT_MODULO}'")
    if "preferencia" not in cols:
        conn.execute("ALTER TABLE leads ADD COLUMN preferencia TEXT DEFAULT ''")
    if "followup_etapa" not in cols:
        conn.execute("ALTER TABLE leads ADD COLUMN followup_etapa INTEGER DEFAULT 0")
    conn.commit()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def insert_lead(data: dict) -> int:
    conn = connect()
    try:
        cols = [
            "nome", "telefone", "email", "empresa", "origem",
            "canal", "modulo", "criado_em", "atualizado_em",
        ]
        vals = [
            data.get("nome", "").strip(),
            data.get("telefone", "").strip(),
            data.get("email", "").strip(),
            data.get("empresa", "").strip(),
            data.get("origem", "csv").strip(),
            data.get("canal", "whatsapp").strip(),
            (data.get("modulo") or DEFAULT_MODULO).strip() or DEFAULT_MODULO,
            _now(), _now(),
        ]
        if not vals[0]:
            return 0
        sql = f"INSERT INTO leads ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
        cur = conn.execute(sql, vals)
        conn.commit()
        return cur.lastrowid or 0
    finally:
        conn.close()


def all_leads(status: str | None = None, modulo: str | None = None, canal: str | None = None, origin: str | None = None, attendant_id: int | None = None) -> list[dict]:
    conn = connect()
    try:
        if attendant_id is not None:
            sql = "SELECT DISTINCT l.* FROM leads l LEFT JOIN lead_attendant_assignment la ON l.id = la.lead_id WHERE la.attendant_id = ? ORDER BY l.score DESC, l.id"
            rows = conn.execute(sql, (attendant_id,)).fetchall()
        else:
            conds, args = [], []
            if status:
                conds.append("status = ?")
                args.append(status)
            if modulo:
                conds.append("modulo = ?")
                args.append(modulo)
            if canal:
                conds.append("canal = ?")
                args.append(canal)
            if origin:
                conds.append("origem = ?")
                args.append(origin)
            sql = "SELECT * FROM leads" + (" WHERE " + " AND ".join(conds) if conds else "")
            rows = conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_lead(lead_id: int) -> dict | None:
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_lead(lead_id: int, **fields) -> None:
    if not fields:
        return
    fields["atualizado_em"] = _now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn = connect()
    try:
        conn.execute(
            f"UPDATE leads SET {sets} WHERE id = ?",
            (*fields.values(), lead_id),
        )
        conn.commit()
    finally:
        conn.close()


def counts(modulo: str | None = None, attendant_id: int | None = None) -> dict:
    conn = connect()
    try:
        if attendant_id is not None:
            # atendente: só leads designados a ele
            join = " FROM leads l JOIN lead_attendant_assignment la ON l.id = la.lead_id WHERE la.attendant_id = ?"
            args: list = [attendant_id]
            where_mod = ""
            if modulo:
                where_mod = " AND l.modulo = ?"
                args.append(modulo)
            rows = conn.execute(
                f"SELECT l.status AS status, COUNT(*) AS n{join}{where_mod} GROUP BY l.status", args
            ).fetchall()
            total = conn.execute(
                f"SELECT COUNT(*) AS n{join}{where_mod}", args
            ).fetchone()["n"]
        else:
            where, args = ("", []) if not modulo else (" WHERE modulo = ?", [modulo])
            rows = conn.execute(
                f"SELECT status, COUNT(*) AS n FROM leads{where} GROUP BY status", args
            ).fetchall()
            total = conn.execute(
                f"SELECT COUNT(*) AS n FROM leads{where}", args
            ).fetchone()["n"]
        out = {r["status"]: r["n"] for r in rows}
        out["total"] = total
        return out
    finally:
        conn.close()


# ------------------------------------------------- conversa (atendimento)

def add_mensagem(lead_id: int, papel: str, texto: str, audio: str = "") -> int:
    """Registra uma mensagem na conversa do lead (papel: lead/ia/operador)."""
    conn = connect()
    try:
        cur = conn.execute(
            "INSERT INTO conversas (lead_id, papel, texto, audio, criado_em) "
            "VALUES (?, ?, ?, ?, ?)",
            (lead_id, papel, texto, audio, _now()),
        )
        conn.commit()
        return cur.lastrowid or 0
    finally:
        conn.close()


def historico(lead_id: int, limite: int = 40) -> list[dict]:
    """Últimas mensagens da conversa do lead, em ordem cronológica."""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM conversas WHERE lead_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (lead_id, limite),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]
    finally:
        conn.close()


def set_preferencia(lead_id: int, valor: str) -> None:
    """Preferência de atendimento do lead: 'texto' | 'voz' | '' (escolher)."""
    if valor not in ("texto", "voz", ""):
        raise ValueError(f"Preferência inválida: {valor}")
    update_lead(lead_id, preferencia=valor)
