#!/usr/bin/env python3
"""
Watchdog auto-continue para OpenCode.
Fica monitorando o log do OpenCode e, ao detectar 'Failed to drain Session'
ou 'upstream connection lost', reenvia automaticamente 'continue' à sessão.
Possui cooldown por sessão e limite de tentativas por hora para evitar loops.
"""

import re
import sys
import os
import time
import json
import signal
import subprocess
import hashlib
from datetime import datetime, timedelta
from pathlib import Path

# --- Configurações ---
LOG_PATH = Path("/home/fabionunes/.local/share/opencode/log/opencode.log")
SESSION_API = "http://127.0.0.1:49374/api/session"
PROMPT_API = "http://127.0.0.1:49374/api/session/{sessionID}/prompt"
PASSWORD_FILE = Path("/home/fabionunes/.config/ai.opencode.desktop/cli/2.4.5-x64/.service-password")  # fallback
COOLDOWN_SECONDS = 60        # min interval entre continuações por sessão
MAX_PER_HOUR = 5             # máximo de auto-continues por hora antes de desistir
CHECK_DELAY = 3              # segundos pra esperar estabilizar antes de enviar prompt
IGNORE_PATTERNS = [
    r'message="Failed to drain Session"',
    r'upstream connection lost',
    r'stream error',
]

# Cache de estado
_last_continue = {}  # sessionID -> timestamp do último continue
_hits_per_hour = {}  # sessionID -> lista de timestamps (últimos 60 min)
STOP = False


def get_password():
    """Lê a senha do serviço OpenCode."""
    # Tenta via opencode service get password
    try:
        result = subprocess.run(
            ["opencode", "service", "get", "password"],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception:
        pass
    # Fallback: ler arquivo (se houver)
    try:
        if PASSWORD_FILE.exists():
            return PASSWORD_FILE.read_text().strip()
    except Exception:
        pass
    # Tentativa via env
    env_pass = os.environ.get("OPENCODE_SERVICE_PASSWORD")
    if env_pass:
        return env_pass
    return None


def auth_header(password):
    import base64
    return f"Basic {base64.b64encode(f'opencode:{password}'.encode()).decode()}"


def call_api(method, path, password, body=None):
    """Faz chamada HTTP simples via curl."""
    import urllib.request
    import urllib.error
    url = f"{path}"
    if "{sessionID}" in url:
        # será substituído pelo caller
        pass
    full_url = url.replace("{sessionID}", path.split("/")[-1] if "{sessionID}" in url else path)
    # Simples: usa curl via subprocess pra evitar dependências
    cmd = ["curl", "-s", "-m", "10"]
    if password:
        cmd += ["-H", f"Authorization: Basic {__import__('base64').b64encode(f'opencode:{password}'.encode()).decode()}"]
    if body:
        cmd += ["-H", "Content-Type: application/json"]
        cmd += ["-d", json.dumps(body)]
    cmd += [full_url]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception as e:
        log_msg(f"API error {method} {url}: {e}")
    return None


def get_session_outcome(session_id, password):
    """Retorna o outcome da sessão (failed/succeeded/interrupted)."""
    raw = call_api("GET", f"{SESSION_API}/{session_id}", password)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        # A resposta pode ser {"data": {...}} ou direto
        if isinstance(data, dict) and "data" in data:
            info = data["data"]
        else:
            info = data
        if isinstance(info, dict):
            return info.get("outcome")
    except Exception:
        pass
    return None


def send_continue(session_id, password, body=None):
    """Envia mensagem 'continue' à sessão."""
    if body is None:
        body = {"text": "continue"}
    # Adiciona idempotência baseada em hash da sessão + tempo
    body.setdefault("id", session_id + "-" + str(int(time.time())))
    raw = call_api("POST", PROMPT_API, password, body)
    return raw


def log_msg(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        with open("/tmp/opencode/watchdog.log", "a") as f:
            f.write(line)
    except Exception:
        pass


def detect_patterns(line):
    """Retorna True se a linha bater com algum padrão de erro."""
    for pat in IGNORE_PATTERNS:
        if re.search(pat, line, re.IGNORECASE):
            return True
    return False


def extract_session_id(line):
    """Extrai sessionID da linha do log (formato: sessionID=ses_...)."""
    m = re.search(r'sessionID=([a-zA-Z0-9_-]+)', line)
    if m:
        return m.group(1)
    return None


def within_cooldown(session_id):
    """Verifica se já temos um continue recente para esta sessão."""
    now = time.time()
    last = _last_continue.get(session_id, 0)
    if now - last < COOLDOWN_SECONDS:
        return True
    return False


def can_auto_continue(session_id):
    """Verifica se ainda podemos auto-continue esta sessão no limite hourly."""
    now = time.time()
    # limpa timestamps velhos (> 60 min)
    window_start = now - 3600
    timestamps = _hits_per_hour.get(session_id, [])
    recent = [t for t in timestamps if t > window_start]
    if len(recent) >= MAX_PER_HOUR:
        return False
    # registra este hit
    _hits_per_hour[session_id] = recent + [now]
    return True


def graceful_exit(signum, frame):
    global STOP
    STOP = True
    log_msg("Watchdog: recebendo sinal de saída, finalizando...")


def main():
    global STOP
    signal.signal(signal.SIGTERM, graceful_exit)
    signal.signal(signal.SIGINT, graceful_exit)

    password = get_password()
    if not password:
        log_msg("ERRO: não consegui obter senha do OpenCode. Defina OPENCODE_SERVICE_PASSWORD ou coloque em .service-password")
        sys.exit(1)

    log_msg(f"Watchdog iniciado — monitorando {LOG_PATH}")
    log_msg(f"API: {SESSION_API} / {PROMPT_API}")
    log_msg(f"Cooldown: {COOLDOWN_SECONDS}s | Máx/hora: {MAX_PER_HOUR}")

    if not LOG_PATH.exists():
        log_msg(f"ERRO: log file {LOG_PATH} não existe")
        sys.exit(1)

    # Abre o log para tail - seguindo
    try:
        with open(LOG_PATH, "r") as log_file:
            # Vai ao final
            log_file.seek(0, 2)
            log_file.seek(0, 2)  # position already at end after seek(0,2) from start... actually need to seek to end properly
            # Correct: seek to end
            pass
        # Reabre corretamente
        log_file = open(LOG_PATH, "r")
        log_file.seek(0, 2)  # vai ao final do arquivo
    except Exception as e:
        log_msg(f"ERRO abrindo log: {e}")
        sys.exit(1)

    # Padrões regex compilados
    patterns_compiled = [re.compile(p, re.IGNORECASE) for p in IGNORE_PATTERNS]

    try:
        while not STOP:
            line = log_file.readline()
            if not line:
                time.sleep(0.5)
                continue

            if detect_patterns(line):
                session_id = extract_session_id(line)
                if not session_id:
                    # tenta achar em qualquer lugar
                    m = re.search(r'sessionID=([a-zA-Z0-9_-]+)', line)
                    if m:
                        session_id = m.group(1)

                if session_id:
                    log_msg(f"Erro detectado na sessão {session_id}: {line.strip()[:80]}")

                    # Verifica cooldown
                    if within_cooldown(session_id):
                        log_msg(f"  -> Em cooldown (aguarde {COOLDOWN_SECONDS}s)")
                    elif not can_auto_continue(session_id):
                        log_msg(f"  -> Limite hourly atingido ({MAX_PER_HOUR}/h) — pulando")
                    else:
                        # Espera um pouco pra estabilizar
                        log_msg(f"  -> Aguardando {CHECK_DELAY}s pra estabilizar...")
                        time.sleep(CHECK_DELAY)

                        # Checa outcome da sessão
                        outcome = get_session_outcome(session_id, password)
                        log_msg(f"  -> Outcome atual: {outcome}")

                        # Se outcome for 'failed', envia continue
                        if outcome == "failed":
                            log_msg(f"  -> Sessão com outcome=failed — enviando 'continue'")
                            result = send_continue(session_id, password)
                            log_msg(f"  -> Resposta API: {result[:200] if result else 'sem resposta'}")

                            # Atualiza cache
                            _last_continue[session_id] = time.time()
                            log_msg(f"  -> Cooldown aplicado até {datetime.fromtimestamp(_last_continue[session_id] + COOLDOWN_SECONDS)}")
                        elif outcome == "succeeded" or outcome == "interrupted":
                            log_msg(f"  -> Sessão já terminou ({outcome}) — não envia continue")
                        else:
                            # Outcome desconhecido ou erro ao consultar — tenta de qualquer jeito
                            log_msg(f"  -> Outcome incerto ({outcome}), tentando continue de qualquer forma...")
                            result = send_continue(session_id, password)
                            log_msg(f"  -> Resposta API: {result[:200] if result else 'sem resposta'}  (arriscado, outcome incerto)")
                            # Mesmo assim conta no cooldown
                            _last_continue[session_id] = time.time()
                    # Pequena pausa pra não afundar o CPU
                    time.sleep(1)
            # Pequena pausa entre leituras de linha
            time.sleep(0.2)

    except KeyboardInterrupt:
        pass
    finally:
        log_msg("Watchdog finalizado.")
        try:
            log_file.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()