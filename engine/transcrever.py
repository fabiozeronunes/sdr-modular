"""
Transcrição de áudio do lead — Groq Whisper (grátis).
O áudio vai pra nuvem deles, você precisa de uma chave em console.groq.com.
Formatos aceitos: ogg/opus (nota de voz do WhatsApp), mp3, m4a, wav, webm...
"""

import base64
import json
import mimetypes
import os
import re
import urllib.error
import urllib.request
import uuid

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MODELO = "whisper-large-v3"
MAX_BYTES = 25 * 1024 * 1024  # limite da Groq
EXTENSOES_OK = {".ogg", ".opus", ".mp3", ".mp4", ".m4a", ".wav", ".webm",
                ".aac", ".flac", ".amr", ".oga", ".m4b"}


def _groq_key() -> str:
    """Chave da Groq: variável de ambiente GROQ_API_KEY ou config.yaml (groq.api_key)."""
    chave = os.environ.get("GROQ_API_KEY", "").strip()
    if chave:
        return chave
    try:
        import yaml
        cfg_path = os.path.join(os.path.dirname(__file__), "..", "config.yaml")
        with open(cfg_path, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        return str((cfg.get("groq") or {}).get("api_key") or "").strip()
    except Exception:
        return ""


def transcrever_bytes(dados: bytes, filename: str = "audio.ogg") -> dict:
    """Manda o áudio pra Groq e devolve o texto transcrito."""
    chave = _groq_key()
    if not chave:
        raise RuntimeError(
            "Chave Groq não configurada. Crie uma grátis em console.groq.com "
            "e cole em groq.api_key no config.yaml (ou exporte GROQ_API_KEY)."
        )
    ext = os.path.splitext(filename or "")[1].lower()
    if ext and ext not in EXTENSOES_OK:
        raise RuntimeError(f"Formato de áudio não suportado: {ext}. "
                           f"Use um dos: {', '.join(sorted(EXTENSOES_OK))}")
    if not dados:
        raise RuntimeError("Áudio vazio.")
    if len(dados) > MAX_BYTES:
        raise RuntimeError(f"Áudio muito grande ({len(dados)//1024//1024} MB, máx 25 MB).")

    boundary = uuid.uuid4().hex
    ctype = mimetypes.guess_type(filename)[0] or "audio/ogg"

    def campo(nome: str, valor: str) -> bytes:
        return (f'--{boundary}\r\nContent-Disposition: form-data; '
                f'name="{nome}"\r\n\r\n{valor}\r\n').encode()

    corpo = bytearray()
    corpo += campo("model", MODELO)
    corpo += campo("response_format", "json")
    corpo += campo("language", "pt")
    corpo += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
              f'filename="{os.path.basename(filename)}"\r\n'
              f'Content-Type: {ctype}\r\n\r\n').encode()
    corpo += dados + b"\r\n"
    corpo += f"--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        GROQ_URL, data=bytes(corpo),
        headers={"Authorization": f"Bearer {chave}",
                 "Content-Type": f"multipart/form-data; boundary={boundary}",
                 "User-Agent": "sdr-modular/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            resp = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        corpo_erro = e.read().decode("utf-8", "replace")[:300]
        if e.code == 401:
            raise RuntimeError("Chave Groq inválida (401). Confira groq.api_key no config.yaml.")
        if e.code == 429:
            raise RuntimeError("Limite de uso da Groq atingido (429). Aguarde alguns minutos.")
        if e.code == 413:
            raise RuntimeError("Áudio grande demais para a Groq (máx 25 MB).")
        raise RuntimeError(f"Groq erro {e.code}: {corpo_erro}")
    except Exception as e:
        raise RuntimeError(f"Falha ao falar com a Groq: {e}")

    texto = str(resp.get("text") or "").strip()
    if not texto:
        raise RuntimeError("Groq não conseguiu entender o áudio (transcrição vazia).")
    return {"texto": texto,
            "duracao": resp.get("duration"),
            "lingua": resp.get("language") or "pt",
            "arquivo": filename}


def extrair_multipart_arquivo(raw: bytes, boundary: str) -> tuple[str, bytes]:
    """Pega o primeiro arquivo de um multipart/form-data (enviado pelo navegador)."""
    sep = ("--" + boundary).encode()
    for parte in raw.split(sep):
        if b'filename="' not in parte:
            continue
        m = re.search(rb'filename="([^"]+)"', parte)
        nome = m.group(1).decode("utf-8", "replace") if m else "audio.ogg"
        corpo = parte.split(b"\r\n\r\n", 1)
        if len(corpo) == 2:
            dados = corpo[1]
            if dados.endswith(b"\r\n"):
                dados = dados[:-2]
            return os.path.basename(nome), dados
    raise ValueError("Arquivo de áudio não encontrado no envio.")
