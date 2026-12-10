"""Cliente da Evolution API — WhatsApp local (custo R$ 0).

Conecta em http://localhost:8081 (container Docker `evolution-api`) e
gerencia a instância usada pelo SDR para atender os leads.

Config em config.yaml → bloco `whatsapp:`.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .config import load_config


def _cfg() -> dict:
    cfg = load_config().get("whatsapp") or {}
    return {
        "url": (cfg.get("evolution_url") or "http://localhost:8081").rstrip("/"),
        "api_key": cfg.get("api_key") or "",
        "instancia": cfg.get("instancia") or "sdr-whatsapp",
    }


def _req(method: str, path: str, body: dict | None = None,
         timeout: int = 20) -> dict:
    c = _cfg()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(c["url"] + path, data=data, method=method)
    req.add_header("apikey", c["api_key"])
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    try:
        return json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return {"raw": raw}


def status() -> dict:
    """Status da API + da instância. Nunca lança exceção."""
    c = _cfg()
    out: dict = {
        "api_online": False,
        "versao": "",
        "url": c["url"],
        "instancia": c["instancia"],
        "estado": "desconhecido",
        "numero": "",
        "perfil": "",
    }
    try:
        health = _req("GET", "/", timeout=5)
        out["api_online"] = health.get("status") == 200
        out["versao"] = str(health.get("version", ""))
    except Exception as exc:  # noqa: BLE001
        out["erro_api"] = (
            f"Evolution API não respondeu em {c['url']}: {exc}"
        )
        return out

    try:
        insts = _req("GET", "/instance/fetchInstances") or []
        alvo = next(
            (i for i in insts if i.get("name") == c["instancia"]), None
        )
        if not alvo:
            out["estado"] = "nao_criada"
            return out
        out["estado"] = alvo.get("connectionStatus") or "desconhecido"
        out["numero"] = alvo.get("number") or ""
        out["perfil"] = alvo.get("profileName") or ""
        try:
            st = _req("GET", f"/instance/connectionState/{c['instancia']}")
            out["estado"] = (
                (st.get("instance") or {}).get("state") or out["estado"]
            )
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        out["erro_instancia"] = str(exc)
    return out


def conectar() -> dict:
    """Cria a instância (se preciso) e devolve o QR code em base64."""
    c = _cfg()
    st = status()
    if not st.get("api_online"):
        raise RuntimeError(st.get("erro_api") or "Evolution API offline.")

    if st.get("estado") == "nao_criada":
        _req("POST", "/instance/create", {
            "instanceName": c["instancia"],
            "integration": "WHATSAPP-BAILEYS",
            "qrcode": True,
            "rejectCall": True,
            "alwaysOnline": True,
        })

    if st.get("estado") in ("open", "connected"):
        return {"estado": "open", "qr": "", "numero": st.get("numero", "")}

    try:
        qr = _req("GET", f"/instance/connect/{c['instancia']}", timeout=15)
    except urllib.error.HTTPError:
        qr = {}
    return {
        "estado": (qr.get("instance") or {}).get("state") or "connecting",
        "qr": qr.get("base64") or "",
        "numero": st.get("numero", ""),
    }


def qr() -> dict:
    """QR atual — usado no polling enquanto o usuário escaneia."""
    try:
        r = _req("GET", "/instance/connect/" + _cfg()["instancia"],
                 timeout=15)
        return {
            "estado": (r.get("instance") or {}).get("state") or "connecting",
            "qr": r.get("base64") or "",
        }
    except Exception:  # noqa: BLE001
        return {"estado": "", "qr": ""}


def desconectar() -> dict:
    """Desconecta a instância (mantém os dados, dá pra reconectar)."""
    c = _cfg()
    try:
        _req("POST", f"/instance/disconnect/{c['instancia']}", timeout=15)
    except urllib.error.HTTPError as exc:
        if exc.code not in (400, 404):
            raise
    return {"ok": True, "estado": "close"}


def enviar_texto(telefone: str, texto: str) -> dict:
    """Envia uma mensagem de texto para um número (55DDD…)."""
    c = _cfg()
    return _req("POST", f"/message/sendText/{c['instancia']}", {
        "number": telefone,
        "text": texto,
    }, timeout=30)
