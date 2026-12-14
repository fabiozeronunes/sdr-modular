"""Integração Instagram Graph API — automação total.

Requisitos:
- Access token de longo prazo do Facebook/Meta (gerenciado no painel).
- Instagram Business/Professional account conectado ao app.
- Webhook configurado para receber mensagens entrantes.

Endpoints esperados (já registrados em web.py):
- GET  /api/instagram/connect      — URL de autorização do Facebook
- GET  /api/instagram/webhook      — validação do verify_token (handshake)
- POST /api/instagram/webhook      — recebe eventos (message, etc.)
- POST /api/followup_enviar        — envio por canal (já existe, usa este módulo)
"""
import json
import logging
import os
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import requests

from engine import db, config

log = logging.getLogger("instagram")
log.setLevel(logging.INFO)
_handler = logging.StreamHandler()
_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(_handler)

# ── config helpers ──────────────────────────────────────────────────────────
INSTA_CFG_PATH = Path("config.yaml")


def _load_cfg() -> dict:
    """Carrega config Instagram de config.yaml (chaves: access_token, ig-user-id, verify_token)."""
    try:
        import yaml
        cfg = yaml.safe_load(INSTA_CFG_PATH.read_text(encoding="utf-8"))
    except Exception:
        cfg = {}
    return cfg.get("instagram", {})


def _save_cfg(cfg: dict) -> None:
    """Persiste apenas o bloco instagram no config.yaml (mantém outras chaves)."""
    full = {}
    if INSTA_CFG_PATH.exists():
        try:
            full = yaml.safe_load(INSTA_CFG_PATH.read_text(encoding="utf-8")) or {}
        except Exception:
            full = {}
    full["instagram"] = cfg
    # reescreve mantendo ordem/estrutura
    out = yaml.dump(full, sort_keys=False, allow_unicode=True)
    INSTA_CFG_PATH.write_text(out, encoding="utf-8")


# ── URLs da Instagram Graph API ─────────────────────────────────────────────
IG_BASE = "https://graph.instagram.com"
IG_VERSION = "v22.0"  # pode ser ajustado; o token dita a versão compatível


# ── 1. Gerar URL de autorização (OAuth) ─────────────────────────────────────
def auth_url(redirect_uri: str, scope: str = "instagram_basic,pages_messaging,pages_read_engagement",
             state: str | None = None) -> str:
    """Retorna URL para o usuário autorizar o app no Facebook/Meta.

    O usuário deve ser redirecionado a esta URL, autorizar e o Facebook vai
    redirectar de volta para `redirect_uri` com `code` e `state` parâmetros.
    """
    params = {
        "client_id": os.getenv("IG_CLIENT_ID", ""),
        "redirect_uri": redirect_uri,
        "scope": scope,
        "response_type": "code",
        "state": state or "",
    }
    qs = urllib.parse.urlencode(params)
    return f"https://www.facebook.com/v{IG_VERSION}/dialog/oauth?{qs}"


# ── 2. Trocar código por token de acesso ───────────────────────────────────
def exchange_code_for_token(code: str, redirect_uri: str) -> dict:
    """Troca o `code` retornado pelo Facebook por um `access_token`."""
    params = {
        "client_id": os.getenv("IG_CLIENT_ID", ""),
        "client_secret": os.getenv("IG_CLIENT_SECRET", ""),
        "redirect_uri": redirect_uri,
        "code": code,
    }
    url = f"https://graph.instagram.com/oauth/access_token?{urllib.parse.urlencode(params)}"
    r = requests.get(url, timeout=15)
    r.raise_for_status()
    return r.json()


# ── 3. Enviar mensagem de texto ────────────────────────────────────────────
def enviar_mensagem(ig_user_id: str, texto: str, access_token: str | None = None) -> dict:
    """Envia uma mensagem de texto para o Instagram do usuário.

    Args:
        ig_user_id: ID do Instagram User (formatado como `17841407350123456`).
        texto: Texto da mensagem (máx ~2000 chars, mas o WhatsApp/IG costuma limitar).
        access_token: Token de longo prazo. Se None, lê de config.yaml.

    Returns:
        dict do JSON da resposta da API.
    """
    token = access_token or _load_cfg().get("access_token")
    if not token:
        raise ValueError("Access token do Instagram não configurado.")

    url = f"{IG_BASE}/{IG_VERSION}/{ig_user_id}/messages"
    payload = {
        "access_token": token,
        "message": {"text": texto},
    }
    try:
        r = requests.post(url, json=payload, timeout=20)
        r.raise_for_status()
        return r.json()
    except requests.RequestException as exc:
        log.error(f"Erro ao enviar mensagem Instagram: {exc}")
        return {"erro": str(exc), "sucesso": False}


# ── 4. Enviar mídia (foto/ vídeo) ─────────────────────────────────────────
def _upload_media(media_type: str, file_path: str, ig_user_id: str, access_token: str) -> Optional[str]:
    """Faz upload de mídia e retorna o media_id.

    Suporta tipos: 'IMAGE', 'VIDEO'.
    """
    url = f"https://graph.facebook.com/v{IG_VERSION}/{ig_user_id}/media"
    with open(file_path, "rb") as f:
        files = {"file": f}
        data = {"access_token": access_type} if False else {"access_token": access_token}
        # Novo endpoint de mídia (Graph API 21+):
        #   POST /{ig-user-id}/media?image_url=URL
        # Ou legado com upload de arquivo.
        # Aqui usamos o jeito legado com `file` field.
        resp = requests.post(url, data={"access_token": access_token}, files={"file": open(file_path, "rb")}, timeout=30)
    try:
        resp.raise_for_status()
        j = resp.json()
        return j.get("id")
    except Exception:
        log.error(f"Upload mídia erro: {resp.text}")
        return None


def enviar_arquivo(ig_user_id: str, media_type: str, file_path: str, access_token: str | None = None) -> dict:
    """Envia foto ou vídeo para o Instagram.

    Args:
        ig_user_id: ID do Instagram User.
        media_type: 'IMAGE' ou 'VIDEO'.
        file_path: caminho local do arquivo (jpg, mp4, etc.).
        access_token: se None, lê de config.

    Returns:
        dict resposta da API (conterá media_id se sucesso).
    """
    token = access_token or _load_cfg().get("access_token")
    if not token:
        raise ValueError("Access token do Instagram não configurado.")

    media_id = _upload_media(media_type, file_path, ig_user_id, token)
    if not media_id:
        return {"erro": "Falha no upload da mídia", "sucesso": False}

    url = f"{IG_BASE}/{IG_VERSION}/{ig_user_id}/messages"
    payload = {
        "access_token": token,
        "message": {"attachment": {"type": media_type.lower(), "media_id": media_id}},
    }
    try:
        r = requests.post(url, json=payload, timeout=20)
        r.raise_for_status()
        return r.json()
    except requests.RequestException as exc:
        log.error(f"Erro ao enviar arquivo Instagram: {exc}")
        return {"erro": str(exc), "sucesso": False}


# ── 5. Processar webhook entrantes (Facebook envia para este endpoint) ─────
def process_webhook(data: dict, verify_token: str | None = None) -> dict:
    """Recebe payload do Facebook/Instagram webhook e retorna resposta adequada.

    O Facebook envia POSTs para a URL configurada no app. Espera-se o modo `subscribe`
    no handshake inicial e eventos `message`, `postback`, etc. depois.
    """
    mode = data.get("mode")
    token = data.get("token")
    app_id = data.get("app_id")
    entries = data.get("entry", [])

    if mode == "subscribe":
        # Handshake de verificação
        challenges = []
        for entry in entries:
            changes = entry.get("changes", [])
            for change in changes:
                value = change.get("value", {})
                challenges.append(value.get("subscribe_fields", []))
        # Retorna o challenge para Facebook validar
        if challenges:
            return {"challenge": challenges[0][0] if challenges else ""}
        return {"error": "missing challenge"}

    # Processar mensagens recebidas
    for entry in entries:
        changes = entry.get("changes", [])
        for change in changes:
            value = change.get("value", {})
            if value.get("status") == "sent":
                # entrega confirmada (opcional)
                pass
            elif value.get("messaging_type") == "RESPONSE":
                # resposta a um usuário que mandou primeira mensagem
                pass
            msg = value.get("message", {})
            if msg:
                text = msg.get("text")
                # O user_id vem de value.sender.id (é o ID do perfil que mandou msg)
                sender_id = value.get("sender", {}).get("id")
                # Optional: responder automaticamente
                # enviar_mensagem(sender_id, "Oi! Recebi sua mensagem.", token)
                log.info(f"Mensagem recebida de {sender_id}: '{text}'")
    return {"ok": True}


# ── 6. Validar webhook (handshake GET) ─────────────────────────────────────
def validate_webhook(params: dict, verify_token: str | None = None) -> dict | str:
    """Valida o handshake GET do Facebook.

    O Facebook envia: hub.mode=subscribe&hub.verify_token=...&hub.challenge=...
    Retorna o challenge se o token bater, ou 403 se não.
    """
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    if mode == "subscribe" and token == verify_token:
        return challenge  # type: ignore[return-value]
    elif mode == "subscribe":
        return {"erro": "Token de verificação não confere"}, 403
    return {"erro": "Modo inválido"}, 400


# ── inicialização simples (chamado ao importar, sem efeito colateral forte) ─
_cfg = _load_cfg()
if not _cfg.get("access_token") and not os.getenv("IG_ACCESS_TOKEN"):
    log.warning(
        "Instagram: nenhum access_token configurado. "
        "Adicione 'access_token' em config.yaml under 'instagram:' "
        "ou defina IG_ACCESS_TOKEN."
    )