"""Interface web do SDR — servidor HTTP puro (sem dependência externa).
Uso:
    python3 web.py              # http://localhost:8088
    python3 web.py 9000         # outra porta
"""

from __future__ import annotations

import csv
import io
import json
import mimetypes
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from engine import (db, config, schedule, atendimento, whatsapp, dialer, knowledge)

JSON_CT = "application/json; charset=utf-8"
HTML_CT = "text/html; charset=utf-8"


class Handler(BaseHTTPRequestHandler):
    """Handler de requisições HTTP do painel SDR."""

    server_version = "SDR/1.0"

    # ------------------------------------------------------------- helpers

    @staticmethod
    def _dump(data) -> bytes:
        return json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")

    @staticmethod
    def _err(msg: str) -> bytes:
        return json.dumps({"erro": str(msg)}, ensure_ascii=False).encode("utf-8")

    @staticmethod
    def _json(data) -> bytes:
        """Converte dicionario para bytes JSON."""
        return json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")

    def _send(self, data: bytes, content_type: str = JSON_CT, status: int = 200) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _body(self) -> dict:
        """Lê o corpo JSON da requisição (POST/PUT)."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _q(qs, key: str, default=None):
        vals = qs.get(key)
        return vals[0] if vals else default

    @staticmethod
    def _modulo(body: dict | None = None, qs: dict | None = None) -> str | None:
        """Módulo vindo do JSON do corpo ou da query string."""
        if body and str(body.get("modulo") or "").strip():
            return str(body["modulo"]).strip()
        if qs:
            v = Handler._q(qs, "modulo")
            if v and str(v).strip():
                return str(v).strip()
        return None

    @staticmethod
    def _module(modulo: str | None) -> dict | None:
        """Carrega o YAML do módulo (None => módulo ativo padrão)."""
        try:
            return config.load_module(modulo)
        except FileNotFoundError:
            return None

    def _run(self, fn) -> None:
        """Executa uma rota, respondendo JSON (ou erro 500)."""
        try:
            out = fn()
        except Exception as exc:  # noqa: BLE001 — vira resposta de erro p/ o front
            self._send(self._err(exc), JSON_CT, 500)
            return
        if isinstance(out, tuple):
            data, status = out
        else:
            data, status = out, 200
        self._send(data, JSON_CT, status)

    # ------------------------------------------------------------- auth

    # ---- Autenticao ----
    def _auth_user(self) -> dict:
        """Verifica usuario logado via token."""
        token = self.headers.get("X-User-Token")
        if not token:
            return None
        import hashlib
        conn = db.connect()
        row = conn.execute("SELECT id, username, password_hash, role FROM users WHERE username = ?", (token,)).fetchone()
        conn.close()
        # Verifica se o usuário existe e o username bate com o token
        if row and row["username"] == token:
            return {"id": row["id"], "username": row["username"], "role": row["role"]}
        return None

    def _api_login_failed(self, msg: str) -> bytes:
        return self._json({"erro": msg, "login": True})

    # Rotas publicas: /api/login, /api/logout, /api/me

    # ------------------------------------------------------------- GET / API

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

# página
        if path in ("/", "/index.html"):
            self._send((Path("web") / "index.html").read_bytes(), HTML_CT)
            return

        # Autenticao: verificar se usuario esta logado
        # Rotas publicas: /api/login, /api/logout, /api/me, /api/password_reset_request
        if path not in ("/api/login", "/api/logout", "/api/me", "/api/password_reset_request"):
            user = self._auth_user()
            if not user:
                return self._send(json.dumps({"erro": "Nao autenticado", "login": True}).encode(), JSON_CT, 401)

        rotas = {
            "/api/painel": lambda: self.api_painel(qs),
            "/api/leads": lambda: self.api_leads(qs),
            "/api/modulos": lambda: self.api_modulos(),
            "/api/modulo": lambda: self.api_modulo_conteudo(qs),
            "/api/conhecimento": lambda: self.api_conhecimento_get(qs),
            "/api/conhecimento/template": lambda: self.api_conhecimento_template(qs),
            "/api/conversa": lambda: self.api_conversa(qs),
            "/api/followup": lambda: self.api_followup(qs),
            "/api/ping": lambda: self.api_ping(),
            "/api/exemplo": lambda: self.api_exemplo(),
            "/api/whatsapp/status": lambda: self.api_whatsapp_status(),
            "/api/whatsapp/qr": lambda: self.api_whatsapp_qr(),
            "/api/pabx": lambda: self.api_pabx_listar(),
            "/api/discador": lambda: self.api_discador(),
            "/api/login": lambda: self.api_login(),
            "/api/logout": lambda: self.api_logout(),
            "/api/me": lambda: self.api_me(),
        }
        if path in rotas:
            self._run(rotas[path])
            return

        m = re.fullmatch(r"/api/leads/(\d+)", path)
        if m:
            self._run(lambda: self.api_lead(int(m.group(1))))
            return

        m = re.fullmatch(r"/voz/([\w.-]+\.(?:mp3|ogg|opus|mp4|m4a|wav|webm|aac|flac|amr|oga))",
                         path, re.I)
        if m:
            data, status, tipo = self.api_voz_arquivo(m.group(1))
            self._send(data, tipo, status)
            return

        self._send(self._err("Não encontrado"), JSON_CT, 404)

    # ------------------------------------------------------------- POST / API

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        body = self._body()

        # Autenticao: verificar se usuario esta logado
        # Rotas publicas: /api/login, /api/logout, /api/me, /api/password_reset_request
        if path not in ("/api/login", "/api/logout", "/api/me", "/api/password_reset_request"):
            user = self._auth_user()
            if not user:
                return self._send(json.dumps({"erro": "Nao autenticado", "login": True}).encode(), JSON_CT, 401)

        post_simple = {
            "/api/followup_todos": lambda: self.api_followup_todos(body),
            "/api/voz": lambda: self.api_voz(body),
            "/api/conhecimento": lambda: self.api_conhecimento_post(body),
            "/api/importar": lambda: self.api_importar(body),
            "/api/whatsapp/conectar": lambda: self.api_whatsapp_conectar(),
            "/api/whatsapp/desconectar": lambda: self.api_whatsapp_desconectar(),
            "/api/whatsapp/enviar": lambda: self.api_whatsapp_enviar(body),
            "/api/pabx": lambda: self.api_pabx_salvar(body),
            "/api/pabx/ativar": lambda: self.api_pabx_ativar(body),
            "/api/pabx/remover": lambda: self.api_pabx_remover(body),
            "/api/discador/iniciar": lambda: self.api_discador_iniciar(body),
            "/api/discador/parar": lambda: self.api_discador_parar(),
            "/api/discador/qualificar": lambda: self.api_discador_qualificar(body),
            "/api/discador/atendimento": lambda: self.api_discador_atendimento(body),
            "/api/discador/descartar": lambda: self.api_discador_descartar(body),
            "/api/discador/webhook": lambda: self.api_discador_webhook(body),
            "/api/login": lambda: self.api_login(body),
            "/api/logout": lambda: self.api_logout(body),
            "/api/me": lambda: self.api_me(body),
            "/api/password_reset_request": lambda: self.api_password_reset_request(body),
        }
        if path in post_simple:
            self._run(post_simple[path])
            return

        m = re.fullmatch(r"/api/qualificar/(\d+)", path)
        if m:
            self._run(lambda: self.api_qualificar(int(m.group(1)), body))
            return
        m = re.fullmatch(r"/api/mensagem/(\d+)", path)
        if m:
            self._run(lambda: self.api_mensagem(int(m.group(1)), body))
            return
        m = re.fullmatch(r"/api/followup_msg/(\d+)", path)
        if m:
            self._run(lambda: self.api_followup_msg(int(m.group(1)), body))
            return
        m = re.fullmatch(r"/api/status/(\d+)", path)
        if m:
            self._run(lambda: self.api_status(int(m.group(1)), body))

        self._send(self._err("Não encontrado"), JSON_CT, 404)

    # ------------------------------------------------------------- API methods

    def api_login(self, body: dict = None) -> bytes:
        """Login de usuario com usuario/senha."""
        if body is None:
            body = {}
        username = body.get("username") or ""
        password = body.get("password") or ""
        if not username or not password:
            return self._api_login_failed("Usuario/senha invalidos")
        import hashlib
        conn = db.connect()
        row = conn.execute("SELECT id, username, password_hash, role FROM users WHERE username = ?", (username,)).fetchone()
        conn.close()
        if not row:
            return self._api_login_failed("Usuario nao encontrado")
        if hashlib.sha256(password.encode()).hexdigest() != row["password_hash"]:
            return self._api_login_failed("Senha incorreta")
        return self._json({"ok": True, "token": username, "role": row["role"]})

    def api_logout(self, body=None) -> bytes:
        """Logout do usuario."""
        return self._json({"ok": True, "logout": True})

    def api_me(self) -> bytes:
        """Retorna dados do usuario logado."""
        token = self.headers.get("X-User-Token")
        if not token:
            return self._json({"erro": "Nao autenticado", "login": True})
        import hashlib
        conn = db.connect()
        row = conn.execute("SELECT id, username, password_hash, role FROM users WHERE username = ?", (token,)).fetchone()
        conn.close()
        if not row:
            return self._json({"erro": "Token invalido", "login": True})
        return self._json({"ok": True, "user": {"id": row["id"], "username": row["username"], "role": row["role"]}})

    def api_register(self, body: dict) -> bytes:
        """Registro de novo usuario (somente admin)."""
        username = body.get("username") or ""
        password = body.get("password") or ""
        role = body.get("role", "attendant")
        if not username or not password:
            return self._json({"erro": "Usuario e senha obrigatorios"})
        if role not in ("admin", "attendant"):
            return self._json({"erro": "Role invalida"})
        import hashlib
        ph = hashlib.sha256(password.encode()).hexdigest()
        conn = db.connect()
        try:
            existing = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
            if existing:
                conn.close()
                return self._json({"erro": "Usuario ja existe"})
            conn.execute("INSERT INTO users (username, password_hash, role, criado_em) VALUES (?, ?, ?, datetime('now'))",
                        (username, ph, role))
            conn.commit()
            conn.close()
            return self._json({"ok": True, "username": username, "role": role})
        except Exception as e:
            conn.close()
            return self._json({"erro": str(e)})

    def api_password_reset_request(self, body: dict) -> bytes:
        """Solicitacao de reset de senha."""
        username = body.get("username") or ""
        if not username:
            return self._json({"erro": "Usuario informado"})
        import hashlib
        conn = db.connect()
        row = conn.execute("SELECT id, username, role FROM users WHERE username = ?", (username,)).fetchone()
        conn.close()
        if not row:
            return self._json({"erro": "Usuario nao encontrado"})
        return self._json({
            "ok": True,
            "username": username,
            "mensagem": "O admin pode definir uma nova senha atraves do painel administrativo",
            "temp_token": username
        })

    def api_list_users(self, qs: dict = None) -> bytes:
        """Lista todos os usuarios (somente admin)."""
        import hashlib
        conn = db.connect()
        rows = conn.execute("SELECT id, username, role, criado_em FROM users").fetchall()
        conn.close()
        user_list = [{"id": r["id"], "username": r["username"], "role": r["role"], "criado_em": r["criado_em"]} for r in rows]
        return self._json({"ok": True, "users": user_list})

    def api_set_attendant_leads(self, body: dict) -> bytes:
        """Admin atribui leads ao atendente. body: {attendant_id, lead_ids}."""
        import hashlib
        conn = db.connect()
        attendant_id = body.get("attendant_id")
        lead_ids = body.get("lead_ids", [])
        try:
            conn.execute("DELETE FROM lead_attendant_assignment WHERE attendant_id = ?", (attendant_id,))
            for lead_id in lead_ids:
                conn.execute("INSERT INTO lead_attendant_assignment (lead_id, attendant_id) VALUES (?, ?)",
                           (lead_id, attendant_id))
            conn.commit()
            conn.close()
            return self._json({"ok": True, "attendant_id": attendant_id, "lead_ids": lead_ids})
        except Exception as e:
            conn.close()
            return self._json({"erro": str(e)})

    # Keep existing API methods that were in the original file
    def api_painel(self, qs) -> bytes:
        cfg = config.load_config()
        modulo = self._modulo(qs=qs)
        s = schedule.summary(cfg, modulo=modulo)
        return self._dump({
            "modulo_ativo": modulo or config.active_module_name(cfg),
            "totais": s["totais"],
            "por_status": s["por_status"],
            "followups_hoje": s["followups_hoje"],
            "lista_followups": [
                {"id": r["id"], "nome": r["nome"], "faixa": r["faixa"],
                 "followup_em": r["followup_em"], "observacao": r["observacao"]}
                for r in s["lista_followups"]
            ],
            "canais": cfg.get("canais", []),
        })

    def api_leads(self, qs) -> bytes:
        status = self._q(qs, "status")
        modulo = self._q(qs, "modulo")
        busca = (self._q(qs, "q") or "").strip().lower()
        
        # Get authenticated user for lead filtering
        user = self._auth_user()
        attendant_id = None
        if user:
            # Admin sees all leads; attendant only sees assigned leads
            if user.get("role") != "admin":
                attendant_id = user.get("id")
        
        rows = db.all_leads(status=status, modulo=modulo, attendant_id=attendant_id)
        if busca:
            rows = [
                r for r in rows
                if busca in (r.get("nome") or "").lower()
                or busca in (r.get("email") or "").lower()
                or busca in (r.get("telefone") or "").lower()
                or busca in (r.get("empresa") or "").lower()
            ]
        return self._dump({"leads": rows, "total": len(rows)})

    def api_lead(self, lead_id: int) -> tuple:
        lead = db.get_lead(lead_id)
        if not lead:
            return (self._err("Lead nao encontrado"), 404)
        try:
            lead["respostas_obj"] = json.loads(lead.get("respostas") or "{}")
        except json.JSONDecodeError:
            lead["respostas_obj"] = {}
        return (self._dump(lead), 200)

    def api_modulos(self) -> bytes:
        cfg = config.load_config()
        return self._dump({
            "ativos": config.list_modules(),
            "ativo": config.active_module_name(cfg),
        })

    def api_modulo_conteudo(self, qs) -> bytes:
        modulo = self._modulo(qs=qs)
        if modulo:
            return self._dump({"conteudo": modulo})
        return self._dump({"conteudos": []})

    def api_conhecimento_get(self, qs) -> bytes:
        modulo = self._modulo(qs=qs)
        if modulo:
            return self._dump(knowledge.get(modulo))
        return self._dump(knowledge.get())

    def api_conhecimento_template(self, qs) -> bytes:
        modulo = self._modulo(qs=qs)
        if modulo:
            return self._dump(knowledge.template(modulo))
        return self._dump({})

    def api_conversa(self, qs) -> bytes:
        lead_id = self._q(qs, "lead_id")
        if not lead_id:
            return self._dump({"erro": "lead_id obrigatório."})
        try:
            lead_id = int(lead_id)
        except (TypeError, ValueError):
            return self._dump({"erro": "lead_id inválido."})
        lead = db.get_lead(lead_id)
        if not lead:
            return self._dump({"erro": "Lead não encontrado."})
        return self._dump({
            "lead": lead,
            "historico": db.historico(lead_id),
            "pergunta_escolha": atendimento.pergunta_escolha(lead),
        })

    def api_followup(self, qs) -> bytes:
        modulo = self._modulo(qs=qs)
        cfg = config.load_config()
        s = schedule.summary(cfg, modulo=modulo)
        return self._dump({
            "modulo_ativo": modulo or config.active_module_name(cfg),
            "totais": s["totais"],
            "por_status": s["por_status"],
            "followups_hoje": s["followups_hoje"],
            "lista_followups": [
                {"id": r["id"], "nome": r["nome"], "faixa": r["faixa"],
                 "followup_em": r["followup_em"], "observacao": r["observacao"]}
                for r in s["lista_followups"]
            ],
            "canais": cfg.get("canais", []),
        })

    def api_ping(self) -> bytes:
        return self._dump({"ok": True})

    def api_exemplo(self) -> bytes:
        return self._dump({"mensagem": "Exemplo de API"})

    def api_voz_arquivo(self, nome: str) -> tuple:
        # Implementacao simplificada
        import os
        path = Path("vozes") / nome
        if path.exists():
            data = path.read_bytes()
            return (data, 200, "audio/mpeg")
        return (self._err("Arquivo nao encontrado"), 404)

    def api_qualificar(self, lead_id: int, body: dict) -> bytes:
        import json
        r = dialer.qualificar(int(lead_id), respostas=body.get("respostas"))
        return self._dump({"ok": True, "ligacao": r, "resumo": dialer.resumo()})

    def api_mensagem(self, lead_id: int, body: dict) -> bytes:
        texto = str(body.get("texto") or "")
        out = atendimento.registrar_envio(lead_id, texto)
        out["id"] = lead_id
        return self._dump(out)

    def api_voz(self, body: dict) -> bytes:
        texto = str(body.get("texto") or "")
        nome_voz = str(body.get("voz") or "francisca")
        return self._dump(voz.sintetizar(texto, voz=nome_voz))

    def api_conhecimento_post(self, body: dict) -> bytes:
        modulo = self._modulo(body)
        conteudo = str(body.get("conteudo") or "")
        fonte = str(body.get("fonte") or "editor")
        arquivo = str(body.get("filename") or "")
        return self._dump(knowledge.write(modulo, conteudo, fonte=fonte,
                                          arquivo=arquivo))

    def api_importar(self, body: dict) -> bytes:
        texto = str(body.get("csv") or body.get("texto") or "")
        modulo = str(body.get("modulo") or "").strip() or None
        if not texto.strip():
            return self._err("CSV vazio.")
        reader = csv.DictReader(io.StringIO(texto))
        if not reader.fieldnames:
            return self._err("CSV invalido.")
        count = 0
        for row in reader:
            modulo_atual = row.get("modulo") or modulo
            try:
                lead = db.insert_lead(
                    nome=row.get("nome") or "",
                    email=row.get("email") or "",
                    telefone=row.get("telefone") or "",
                    empresa=row.get("empresa") or "",
                    modulo=modulo_atual,
                    status=row.get("status") or "novo",
                )
                count += 1
            except Exception:
                pass
        return self._dump({"ok": True, "importados": count})

    def api_pabx_listar(self) -> bytes:
        return self._dump({"pabx": dialer.listar_pabx(), "ativo": dialer.pabx_ativo()})

    def api_pabx_salvar(self, body: dict) -> bytes:
        reg = dialer.salvar_pabx(body)
        return self._dump({"pabx": reg, "pabx_list": dialer.listar_pabx()})

    def api_pabx_ativar(self, body: dict) -> bytes:
        reg = dialer.ativar_pabx(int(body.get("id") or 0))
        return self._dump({"pabx": reg, "pabx_list": dialer.listar_pabx()})

    def api_pabx_remover(self, body: dict) -> bytes:
        dialer.remover_pabx(int(body.get("id") or 0))
        return self._dump({"ok": True, "pabx_list": dialer.listar_pabx(),
                           "ativo": dialer.pabx_ativo()})

    def api_discador(self) -> bytes:
        return self._dump({
            "resumo": dialer.resumo(),
            "ativo": dialer.pabx_ativo(),
        })

    def api_discador_iniciar(self, body: dict) -> bytes:
        r = dialer.iniciar_campanha(
            filtro={
                "modulo": body.get("modulo"),
                "status": body.get("status"),
                "faixa": body.get("faixa"),
            }
        )
        return self._dump({"ok": True, "ligacao": r, "resumo": dialer.resumo()})

    def api_discador_parar(self) -> bytes:
        dialer.parar_campanha()
        return self._dump({"ok": True})

    def api_discador_qualificar(self, body: dict) -> bytes:
        r = dialer.qualificar(int(body.get("ligacao_id") or 0),
                              respostas=body.get("respostas"))
        return self._dump({"ok": True, "ligacao": r,
                           "resumo": dialer.resumo(),
                           "ligacao": dialer.ligacao(r["ligacao_id"])})

    def api_discador_atendimento(self, body: dict) -> bytes:
        r = dialer.enviar_atendimento(int(body.get("ligacao_id") or 0),
                                      com_voz=body.get("com_voz"),
                                      destino=body.get("destino"))
        return self._dump({"ok": True, "resumo": dialer.resumo()})

    def api_discador_descartar(self, body: dict) -> bytes:
        r = dialer.descartar(int(body.get("ligacao_id") or 0))
        return self._dump({"ok": True, "ligacao": r, "resumo": dialer.resumo()})

    def api_discador_webhook(self, body: dict) -> bytes:
        return self._dump(dialer.webhook(body))

    def api_whatsapp_status(self) -> bytes:
        return self._dump(whatsapp.status())

    def api_whatsapp_qr(self) -> bytes:
        return self._dump(whatsapp.qr())

    def api_whatsapp_conectar(self) -> bytes:
        return self._dump(whatsapp.conectar())

    def api_whatsapp_desconectar(self) -> bytes:
        return self._dump(whatsapp.desconectar())

    def api_whatsapp_enviar(self, body: dict) -> bytes:
        """Envia texto/voz pro WhatsApp (usa numero principal configurado)."""
        lead_id = body.get("lead_id")
        texto = (body.get("texto") or "").strip()
        voz = bool(body.get("voz"))
        if not lead_id:
            raise ValueError("lead_id ausente.")
        lead = db.get_lead(int(lead_id))
        if not lead:
            raise ValueError("Lead nao encontrado.")
        if not texto:
            try:
                r = atendimento.responder(int(lead_id), "", modulo=self._modulo(),
                                          modo_automatico=voz)
                texto = r.get("resposta", "")
                audio = r.get("audio_gerado", "")
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"Erro ao gerar resposta IA: {exc}")
        else:
            audio = ""
        destino = lead.get("telefone") or None
        try:
            send_r = whatsapp.enviar_texto(texto, destino)
        except Exception as exc:  # noqa: BLE001
            print(f"discador: falha ao enviar WhatsApp: {exc}")
        return self._dump({
            "ok": True,
            "lead_id": lead_id,
            "texto": texto,
            "audio": audio,
            "enviado": bool(destino),
        })

    def log_message(self, fmt: str, *args) -> None:
        print("%s - %s" % (self.address_string(), fmt % args),
              file=sys.stderr, flush=True)


def _ticker() -> None:
    """Avança o discador a cada 2s (só quando há ligações ativas)."""
    import time as _time
    while True:
        try:
            from engine import dialer as _d
            if _d.fila() or _d.resumo().get("em_andamento"):
                _d.tick()
        except Exception:  # noqa: BLE001 — nunca derruba o servidor
            pass
        _time.sleep(2)
if __name__ == "__main__":
    PORT = 8088
    if len(sys.argv) > 1:
        try:
            PORT = int(sys.argv[1])
        except ValueError:
            pass
    import threading
    # Initialize database tables
    conn = db.connect()
    # Ensure users table exists
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            username TEXT UNIQUE,
            password_hash TEXT,
            role TEXT,
            criado_em TEXT
        )
    """)
    # Ensure lead_attendant_assignment table exists
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lead_attendant_assignment (
            lead_id INTEGER,
            attendant_id INTEGER,
            FOREIGN KEY (lead_id) REFERENCES leads(id),
            FOREIGN KEY (attendant_id) REFERENCES users(id)
        )
    """)
    conn.close()
    threading.Thread(target=_ticker, daemon=True).start()
    print(f"SDR iniciado em http://localhost:{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


