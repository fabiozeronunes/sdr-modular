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
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from engine import (db, config, schedule, atendimento, whatsapp, dialer, knowledge,
                    qualify, compose, instagram, templates, escassez)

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
            "/api/conhecimento": self._so_admin(lambda: self.api_conhecimento_get(qs)),
            "/api/conhecimento/template": self._so_admin(lambda: self.api_conhecimento_template(qs)),
            "/api/templates": self._so_admin(lambda: self.api_templates_get(qs)),
            "/api/templates/messages": self._so_admin(lambda: self.api_templates_messages_get(qs)),
            "/api/templates/qualify": self._so_admin(lambda: self.api_templates_qualify_get(qs)),
            "/api/escassez": self._so_admin(lambda: self.api_escassez_list()),
            "/api/conversa": lambda: self.api_conversa(qs),
            "/api/followup": lambda: self.api_followup(qs),
            "/api/followup_calendario": lambda: self.api_followup_calendario(qs),
            "/api/ping": lambda: self.api_ping(),
            "/api/exemplo": lambda: self.api_exemplo(),
            "/api/whatsapp/status": self._so_admin(self.api_whatsapp_status),
            "/api/whatsapp/qr": self._so_admin(self.api_whatsapp_qr),
            "/api/pabx": self._so_admin(self.api_pabx_listar),
            "/api/discador": self._so_admin(self.api_discador),
            "/api/instagram/connect": self._action_instagram_connect,
            "/api/instagram/webhook": self._action_instagram_webhook,
            "/api/login": lambda: self.api_login(),
            "/api/logout": lambda: self.api_logout(),
            "/api/me": lambda: self.api_me(),
            "/api/users": lambda: self.api_list_users(qs),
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
            "/api/followup_msg_todos": lambda: self.api_followup_msg_todos(body),
            "/api/followup_enviar": lambda: self.api_followup_enviar(body),
            "/api/voz": lambda: self.api_voz(body),
            "/api/conhecimento": self._so_admin(lambda: self.api_conhecimento_post(body)),
            "/api/templates/messages": self._so_admin(lambda: self.api_templates_messages_post(body)),
            "/api/templates/qualify": self._so_admin(lambda: self.api_templates_qualify_post(body)),
            "/api/escassez": self._so_admin(lambda: self.api_escassez_post(body)),
            "/api/escassez/remover": self._so_admin(lambda: self.api_escassez_remover(body)),
            "/api/importar": lambda: self.api_importar(body),
            "/api/whatsapp/conectar": self._so_admin(lambda: self.api_whatsapp_conectar()),
            "/api/whatsapp/desconectar": self._so_admin(lambda: self.api_whatsapp_desconectar()),
            "/api/whatsapp/enviar": self._so_admin(lambda: self.api_whatsapp_enviar(body)),
            "/api/pabx": self._so_admin(lambda: self.api_pabx_salvar(body)),
            "/api/pabx/ativar": self._so_admin(lambda: self.api_pabx_ativar(body)),
            "/api/pabx/remover": self._so_admin(lambda: self.api_pabx_remover(body)),
            "/api/discador/iniciar": self._so_admin(lambda: self.api_discador_iniciar(body)),
            "/api/discador/manual": self._so_admin(lambda: self.api_discador_manual(body)),
            "/api/discador/manual/encerrar": self._so_admin(lambda: self.api_discador_manual_encerrar(body)),
            "/api/discador/parar": self._so_admin(lambda: self.api_discador_parar()),
            "/api/discador/qualificar": self._so_admin(lambda: self.api_discador_qualificar(body)),
            "/api/discador/atendimento": self._so_admin(lambda: self.api_discador_atendimento(body)),
            "/api/discador/descartar": self._so_admin(lambda: self.api_discador_descartar(body)),
            "/api/discador/webhook": self._so_admin(lambda: self.api_discador_webhook(body)),
            "/api/login": lambda: self.api_login(body),
            "/api/logout": lambda: self.api_logout(body),
            "/api/me": lambda: self.api_me(body),
            "/api/password_reset_request": lambda: self.api_password_reset_request(body),
            "/api/users": lambda: self.api_register(body),
            "/api/users/update": lambda: self.api_user_update(body),
            "/api/users/password": lambda: self.api_user_password(body),
            "/api/users/delete": lambda: self.api_user_delete(body),
            "/api/password_change": lambda: self.api_password_change(body),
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
            return
        m = re.fullmatch(r"/api/followup_msg_edit/(\d+)", path)
        if m:
            self._run(lambda: self.api_followup_msg_edit(int(m.group(1)), body))
            return
        m = re.fullmatch(r"/api/agendar/(\d+)", path)
        if m:
            self._run(lambda: self.api_agendar(int(m.group(1)), body))
            return
        m = re.fullmatch(r"/api/leads/(\d+)/(?:atender|enviado|preferencia)", path)
        if m:
            lid = int(m.group(1))
            acao = path.rsplit("/", 1)[-1]
            if acao == "atender":
                self._run(lambda: self.api_lead_atender(lid, body))
            elif acao == "enviado":
                self._run(lambda: self.api_lead_enviado(lid, body))
            else:
                self._run(lambda: self.api_lead_preferencia(lid, body))
            return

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

    def _require_admin(self) -> dict | None:
        """Retorna o usuario logado se for admin, senao None."""
        user = self._auth_user()
        if user and user.get("role") == "admin":
            return user
        return None

    def _so_admin(self, fn):
        """Envolve um handler: executa apenas para admin (403 caso contrario)."""
        def wrap(*args, **kwargs):
            if not self._require_admin():
                return (self._json({"erro": "Acesso restrito ao admin"}), 403)
            return fn(*args, **kwargs)
        return wrap

    def _lead_check(self, lead_id, user: dict | None = None):
        """Bloqueia atendente sem designacao no lead. None = liberado, tuple = resposta."""
        user = user or self._auth_user()
        if not user:
            return (self._json({"erro": "Nao autenticado", "login": True}), 401)
        if user.get("role") == "admin":
            return None
        conn = db.connect()
        row = conn.execute(
            "SELECT 1 FROM lead_attendant_assignment WHERE lead_id = ? AND attendant_id = ?",
            (lead_id, user["id"]),
        ).fetchone()
        conn.close()
        if not row:
            return (self._json({"erro": "Lead nao designado para voce"}), 403)
        return None

    @staticmethod
    def _attendant_scope(user: dict | None) -> int | None:
        """attendant_id se for atendente, None se admin (escopo de listagens)."""
        if user and user.get("role") != "admin":
            return user["id"]
        return None

    def api_register(self, body: dict) -> bytes:
        """Registro de novo usuario (somente admin)."""
        if not self._require_admin():
            return (self._json({"erro": "Acesso restrito ao admin"}), 403)
        username = (body.get("username") or "").strip()
        password = body.get("password") or ""
        role = body.get("role", "attendant")
        if not username or not password:
            return self._json({"erro": "Usuario e senha obrigatorios"})
        if len(password) < 4:
            return self._json({"erro": "Senha deve ter ao menos 4 caracteres"})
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
        if not self._require_admin():
            return (self._json({"erro": "Acesso restrito ao admin"}), 403)
        conn = db.connect()
        rows = conn.execute("SELECT id, username, role, criado_em FROM users ORDER BY id").fetchall()
        conn.close()
        user_list = [{"id": r["id"], "username": r["username"], "role": r["role"], "criado_em": r["criado_em"]} for r in rows]
        return self._json({"ok": True, "users": user_list})

    def api_user_update(self, body: dict) -> bytes:
        """Admin edita dados do usuario: username e role."""
        if not self._require_admin():
            return (self._json({"erro": "Acesso restrito ao admin"}), 403)
        user_id = body.get("id")
        username = (body.get("username") or "").strip()
        role = body.get("role")
        if not user_id:
            return self._json({"erro": "id obrigatorio"})
        if not username:
            return self._json({"erro": "Usuario obrigatorio"})
        if role not in ("admin", "attendant"):
            return self._json({"erro": "Role invalida (admin | attendant)"})
        conn = db.connect()
        try:
            existing = conn.execute("SELECT id FROM users WHERE username = ? AND id != ?", (username, user_id)).fetchone()
            if existing:
                conn.close()
                return self._json({"erro": "Usuario ja existe"})
            conn.execute("UPDATE users SET username = ?, role = ? WHERE id = ?", (username, role, user_id))
            conn.commit()
            conn.close()
            return self._json({"ok": True, "id": user_id, "username": username, "role": role})
        except Exception as e:
            conn.close()
            return self._json({"erro": str(e)})

    def api_user_password(self, body: dict) -> bytes:
        """Admin redefine a senha de qualquer usuario."""
        if not self._require_admin():
            return (self._json({"erro": "Acesso restrito ao admin"}), 403)
        user_id = body.get("id")
        password = body.get("password") or ""
        if not user_id:
            return self._json({"erro": "id obrigatorio"})
        if len(password) < 4:
            return self._json({"erro": "Senha deve ter ao menos 4 caracteres"})
        import hashlib
        ph = hashlib.sha256(password.encode()).hexdigest()
        conn = db.connect()
        try:
            row = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                conn.close()
                return self._json({"erro": "Usuario nao encontrado"})
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (ph, user_id))
            conn.commit()
            conn.close()
            return self._json({"ok": True, "id": user_id})
        except Exception as e:
            conn.close()
            return self._json({"erro": str(e)})

    def api_user_delete(self, body: dict) -> bytes:
        """Admin exclui usuario (nao pode excluir a si mesmo)."""
        admin = self._require_admin()
        if not admin:
            return (self._json({"erro": "Acesso restrito ao admin"}), 403)
        user_id = body.get("id")
        if not user_id:
            return self._json({"erro": "id obrigatorio"})
        if int(user_id) == int(admin["id"]):
            return self._json({"erro": "Voce nao pode excluir o proprio usuario"})
        conn = db.connect()
        try:
            conn.execute("DELETE FROM lead_attendant_assignment WHERE attendant_id = ?", (user_id,))
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            conn.commit()
            conn.close()
            return self._json({"ok": True, "id": user_id})
        except Exception as e:
            conn.close()
            return self._json({"erro": str(e)})

    def api_password_change(self, body: dict) -> bytes:
        """Usuario logado muda a propria senha."""
        user = self._auth_user()
        if not user:
            return (self._json({"erro": "Nao autenticado", "login": True}), 401)
        old = body.get("old_password") or ""
        new = body.get("new_password") or ""
        if not old or not new:
            return self._json({"erro": "Senha atual e nova senha obrigatorias"})
        if len(new) < 4:
            return self._json({"erro": "Nova senha deve ter ao menos 4 caracteres"})
        import hashlib
        conn = db.connect()
        try:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
            if not row or hashlib.sha256(old.encode()).hexdigest() != row["password_hash"]:
                conn.close()
                return self._json({"erro": "Senha atual incorreta"})
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                        (hashlib.sha256(new.encode()).hexdigest(), user["id"]))
            conn.commit()
            conn.close()
            return self._json({"ok": True})
        except Exception as e:
            conn.close()
            return self._json({"erro": str(e)})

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
        user = self._auth_user()
        s = schedule.summary(cfg, modulo=modulo, attendant_id=self._attendant_scope(user))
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
        canal = self._q(qs, "canal")
        origin = self._q(qs, "origem")
        busca = (self._q(qs, "q") or "").strip().lower()

        # Get authenticated user for lead filtering
        user = self._auth_user()
        attendant_id = None
        if user:
            # Admin sees all leads; attendant only sees assigned leads
            if user.get("role") != "admin":
                attendant_id = user.get("id")

        rows = db.all_leads(status=status, modulo=modulo, canal=canal, origin=origin, attendant_id=attendant_id)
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
        denied = self._lead_check(lead_id)
        if denied:
            return denied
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

    def api_templates_get(self, qs) -> bytes:
        modulo = self._modulo(qs=qs)
        return self._dump(templates.list_templates(modulo))

    def api_templates_messages_get(self, qs) -> bytes:
        modulo = self._modulo(qs=qs)
        return self._dump(templates.get_messages(modulo))

    def api_templates_messages_post(self, body: dict) -> bytes:
        modulo = self._modulo(body)
        content = body.get("content")
        if not isinstance(content, dict):
            return self._dump({"erro": "content obrigatorio (objeto)"})
        return self._dump(templates.save_messages(content, modulo))

    def api_templates_qualify_get(self, qs) -> bytes:
        modulo = self._modulo(qs=qs)
        q = templates.get_template("qualify.yaml", modulo)
        return self._dump({"negocio": q.get("negocio", {})})

    def api_templates_qualify_post(self, body: dict) -> bytes:
        modulo = self._modulo(body)
        negocio = body.get("negocio")
        if not isinstance(negocio, dict):
            return self._dump({"erro": "negocio obrigatorio (objeto)"})
        q = templates.get_template("qualify.yaml", modulo)
        q["negocio"] = negocio
        templates.save_template("qualify.yaml", q, modulo)
        return self._dump({"ok": True, "negocio": negocio})

    def api_escassez_list(self) -> bytes:
        hoje = datetime.now().strftime("%Y-%m-%d")
        return self._dump({
            "ok": True,
            "itens": escassez.listar(),
            "ativas": escassez.ativas(hoje),
            "overrides": escassez.overrides(),
            "variaveis": list(escassez.VARIAVEIS),
        })

    def api_escassez_post(self, body: dict) -> bytes:
        try:
            item = body.get("item")
            if not isinstance(item, dict):
                return self._dump({"erro": "item obrigatorio (objeto)"})
            if item.get("id"):
                salvo = escassez.atualizar(int(item["id"]), item)
                if not salvo:
                    return self._dump({"erro": "Condicao nao encontrada."})
            else:
                salvo = escassez.adicionar(item)
            return self._dump({"ok": True, "item": salvo})
        except ValueError as exc:
            return self._dump({"erro": str(exc)})

    def api_escassez_remover(self, body: dict) -> bytes:
        try:
            item_id = int(body.get("id"))
        except (TypeError, ValueError):
            return self._dump({"erro": "id obrigatorio."})
        if not escassez.remover(item_id):
            return self._dump({"erro": "Condicao nao encontrada."})
        return self._dump({"ok": True})

    def api_conversa(self, qs) -> bytes:
        lead_id = self._q(qs, "lead_id")
        if not lead_id:
            return self._dump({"erro": "lead_id obrigatório."})
        try:
            lead_id = int(lead_id)
        except (TypeError, ValueError):
            return self._dump({"erro": "lead_id inválido."})
        denied = self._lead_check(lead_id)
        if denied:
            return denied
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
        user = self._auth_user()
        s = schedule.summary(cfg, modulo=modulo, attendant_id=self._attendant_scope(user))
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
        denied = self._lead_check(lead_id)
        if denied:
            return denied
        result = qualify.qualify_lead(int(lead_id))
        result["status"] = "qualificado"
        return self._dump(result)

    def api_mensagem(self, lead_id: int, body: dict) -> bytes:
        denied = self._lead_check(lead_id)
        if denied:
            return denied
        canal = str(body.get("canal") or "whatsapp")
        texto = compose.compose(int(lead_id), canal=canal)
        return self._dump({"ok": True, "mensagem": texto, "canal": canal})

    def api_status(self, lead_id: int, body: dict) -> bytes:
        denied = self._lead_check(lead_id)
        if denied:
            return denied
        novo = str(body.get("status") or "").strip()
        if not novo:
            return self._dump({"erro": "status obrigatorio"})
        schedule.mark(lead_id, novo)
        return self._dump({"ok": True, "status": novo})

    def api_followup_msg_edit(self, lead_id: int, body: dict) -> bytes:
        """Salva mensagem de follow-up editada pelo operador."""
        denied = self._lead_check(lead_id)
        if denied:
            return denied
        texto = str(body.get("mensagem") or "").strip()
        if not texto:
            return self._dump({"erro": "Mensagem vazia."})
        db.update_lead(lead_id, mensagem=texto, status="followup_pronto")
        return self._dump({"ok": True, "mensagem": texto})

    def api_agendar(self, lead_id: int, body: dict) -> bytes:
        denied = self._lead_check(lead_id)
        if denied:
            return denied
        cfg = config.load_config()
        data = str(body.get("data") or "").strip() or None
        dias = body.get("dias")
        try:
            days = int(dias) if dias not in (None, "") else None
        except (TypeError, ValueError):
            days = None
        data = schedule.schedule_followup(lead_id, cfg, days=days, data=data)
        return self._dump({"ok": True, "data": data})

    def api_followup_msg(self, lead_id: int, body: dict) -> bytes:
        denied = self._lead_check(lead_id)
        if denied:
            return denied
        canal = str(body.get("canal") or "whatsapp")
        msg = compose.followup_message(int(lead_id), canal=canal)
        return self._dump({"ok": True, "mensagem": msg})

    @staticmethod
    def _janelas_periodo(periodo: str) -> tuple[str | None, str | None]:
        """(inicio, fim) YYYY-MM-DD para hoje/semana/mes; (None, None) se vazio."""
        if periodo in ("hoje", "semana", "mes"):
            hoje = datetime.now().strftime("%Y-%m-%d")
            if periodo == "hoje":
                fim = hoje
            elif periodo == "semana":
                fim = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")
            else:
                fim = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
            return hoje, fim
        return None, None

    def api_followup_todos(self, body: dict) -> bytes:
        user = self._auth_user()
        if not user:
            return (self._json({"erro": "Nao autenticado", "login": True}), 401)
        modulo = str(body.get("modulo") or "").strip() or None
        data = str(body.get("data") or "").strip() or None
        periodo = str(body.get("periodo") or "").strip().lower()
        inicio = fim = None
        if not data:
            inicio, fim = self._janelas_periodo(periodo)
        due = schedule.due_followups(modulo=modulo, attendant_id=self._attendant_scope(user),
                                     data=data, inicio=inicio, fim=fim)
        fila = []
        for lead in due:
            item = {
                "id": lead["id"], "nome": lead.get("nome"), "faixa": lead.get("faixa"),
                "followup_em": lead.get("followup_em"), "observacao": lead.get("observacao"),
                "followup_etapa": lead.get("followup_etapa") or 1,
                "mensagem_pronta": lead.get("mensagem") or "",
            }
            if not item["mensagem_pronta"] and data is None and periodo not in ("semana", "mes"):
                # gera msg da IA só na lista vencida/hoje e se ainda não há msg salva
                try:
                    item["mensagem_pronta"] = compose.followup_message(lead["id"])
                except Exception:  # noqa: BLE001 — IA indisponível: fila mesmo sem msg
                    item["mensagem_pronta"] = ""
            fila.append(item)
        return self._dump({"ok": True, "fila": fila})

    def api_followup_msg_todos(self, body: dict) -> bytes:
        """Gera mensagem de follow-up para todos os leads do período indicado."""
        user = self._auth_user()
        if not user:
            return (self._json({"erro": "Nao autenticado", "login": True}), 401)
        modulo = str(body.get("modulo") or "").strip() or None
        periodo = str(body.get("periodo") or "").strip().lower()
        inicio, fim = self._janelas_periodo(periodo)
        due = schedule.due_followups(modulo=modulo, attendant_id=self._attendant_scope(user),
                                     inicio=inicio, fim=fim)
        mensagens: dict[str, str] = {}
        erros: list[int] = []
        for lead in due:
            try:
                msg = compose.followup_message(lead["id"])
            except Exception:  # noqa: BLE001 — IA falhou: segue com os demais
                erros.append(lead["id"])
                continue
            db.update_lead(lead["id"], mensagem=msg)
            mensagens[str(lead["id"])] = msg
        return self._dump({"ok": True, "total": len(mensagens),
                           "mensagens": mensagens, "erros": erros})

    def api_followup_enviar(self, body: dict) -> bytes:
        """Envia a mensagem de follow-up pelo canal escolhido."""
        try:
            lead_id = int(body.get("lead_id"))
        except (TypeError, ValueError):
            return self._dump({"erro": "lead_id obrigatorio"})
        denied = self._lead_check(lead_id)
        if denied:
            return (denied[0], denied[1])
        texto = str(body.get("mensagem") or "").strip()
        if not texto:
            return self._dump({"erro": "Mensagem vazia."})
        canal = str(body.get("canal") or "whatsapp").strip().lower()
        lead = db.get_lead(lead_id)
        if not lead:
            return self._dump({"erro": "Lead nao encontrado."})
        db.update_lead(lead_id, mensagem=texto)
        if canal == "whatsapp":
            try:
                from engine import whatsapp
                whatsapp.enviar_texto(lead.get("telefone") or "", texto)
            except Exception as exc:  # noqa: BLE001 — Evolution API fora do ar
                return self._dump({"erro": f"Falha no WhatsApp: {exc}"})
            schedule.mark(lead_id, "enviado")
            return self._dump({"ok": True, "canal": canal})
        if canal == "instagram":
            from engine import instagram
            ig_user_id = lead.get("instagram_user_id") or ""
            if not ig_user_id:
                return self._dump({"erro": "Lead sem ID do Instagram configurado. Adicione em /api/users/update ou config."})
            try:
                resp = instagram.enviar_mensagem(ig_user_id, texto)
                if resp.get("sucesso"):
                    schedule.mark(lead_id, "enviado")
                    return self._dump({"ok": True, "canal": canal, "instagram_resp": resp})
                return self._dump({"erro": resp.get("erro", "Falha ao enviar no Instagram"), "sucesso": False})
            except Exception as exc:  # noqa: BLE001
                return self._dump({"erro": f"Erro ao enviar no Instagram: {exc}"})
        # canais sem integração: salva, marca enviado e devolve aviso p/ copiar
        schedule.mark(lead_id, "enviado")
        return self._dump({
            "ok": True, "canal": canal,
            "aviso": f"Canal {canal} sem integração — mensagem salva e lead marcado como enviado.",
        })

    def _action_instagram_connect(self) -> None:
        """GET /api/instagram/connect — retorna URL de autorização do Facebook."""
        import urllib.parse as urlparse
        cfg = instagram._load_cfg()
        redirect_uri = cfg.get("redirect_uri") or "http://localhost:8088/api/instagram/callback"
        url = instagram.auth_url(redirect_uri)
        self._json({"ok": True, "auth_url": url})

    def _action_instagram_webhook(self) -> None:
        """GET|POST /api/instagram/webhook — valida handshake e processa mensagens.

        GET: Facebook envia hub.mode, hub.verify_token, hub.challenge → retorna challenge
        POST: Facebook envia evento de mensagem → processa e responde
        """
        if self.command == "GET":
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            data = {k: v[0] if len(v) == 1 else v for k, v in qs.items()}
            verify_token = data.get("verify_token") or instagram._load_cfg().get("verify_token", "sdr-secret")
            challenge = data.get("challenge")
            if challenge and data.get("mode") == "subscribe":
                result = validate_webhook(data, verify_token)
                if isinstance(result, str):
                    self._send(result.encode(), "text/plain")
                else:
                    self._send(json.dumps(result, ensure_ascii=False).encode("utf-8"), JSON_CT, 403)
                return
            self._json({"erro": "handshake incompleto"})
        else:
            body = self._body()
            data = json.loads(body) if body else {}
            process_webhook(data, instagram._load_cfg().get("verify_token", "sdr-secret"))
            self._json({"ok": True})

    def _action_instagram_status(self) -> None:
        cfg = instagram._load_cfg()
        user_id = cfg.get("ig_user_id") or ""
        online = bool(cfg.get("access_token"))
        aviso = cfg.get("aviso") or ""
        self._json({
            "ok": True,
            "online": online,
            "user_id": user_id,
            "aviso": aviso,
        })

    # Convenções para o dispatcher GET/POST
        """Todos os follow-ups agendados (datas) para montar o calendário."""
        user = self._auth_user()
        if not user:
            return (self._json({"erro": "Nao autenticado", "login": True}), 401)
        modulo = self._modulo(qs=qs)
        sql = ("SELECT id, nome, faixa, followup_em FROM leads "
               "WHERE followup_em != ''")
        args: list = []
        if modulo:
            sql += " AND modulo = ?"
            args.append(modulo)
        if self._attendant_scope(user) is not None:
            sql += " AND id IN (SELECT lead_id FROM lead_attendant_assignment WHERE attendant_id = ?)"
            args.append(user["id"])
        sql += " ORDER BY followup_em"
        conn = db.connect()
        try:
            rows = conn.execute(sql, args).fetchall()
        finally:
            conn.close()
        return self._dump({
            "ok": True,
            "leads": [
                {"id": r["id"], "nome": r["nome"], "faixa": r["faixa"], "followup_em": r["followup_em"]}
                for r in rows
            ],
        })

    def api_lead_atender(self, lead_id: int, body: dict) -> bytes:
        denied = self._lead_check(lead_id)
        if denied:
            return denied
        texto = str(body.get("texto") or "")
        modulo = body.get("modulo")
        modo = bool(body.get("modo_automatico"))
        r = atendimento.responder(int(lead_id), texto, modulo=modulo, modo_automatico=modo)
        return self._dump(r)

    def api_lead_enviado(self, lead_id: int, body: dict) -> bytes:
        denied = self._lead_check(lead_id)
        if denied:
            return denied
        out = atendimento.registrar_envio(int(lead_id), str(body.get("texto") or ""))
        out["id"] = lead_id
        return self._dump(out)

    def api_lead_preferencia(self, lead_id: int, body: dict) -> bytes:
        denied = self._lead_check(lead_id)
        if denied:
            return denied
        pref = str(body.get("preferencia") or "")
        if pref not in ("", "texto", "voz"):
            return self._dump({"erro": "preferencia invalida"})
        db.set_preferencia(int(lead_id), pref)
        return self._dump({"ok": True, "preferencia": pref})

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
            "ultimas_manuais": dialer.ultimas_manuais(),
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

    def api_discador_manual(self, body: dict) -> bytes:
        r = dialer.discar_manual(
            body.get("numero") or "",
            nome=body.get("nome") or "",
            lead_id=int(body.get("lead_id") or 0),
        )
        return self._dump(r)

    def api_discador_manual_encerrar(self, body: dict) -> bytes:
        r = dialer.encerrar_manual(int(body.get("ligacao_id") or 0))
        return self._dump(r)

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


