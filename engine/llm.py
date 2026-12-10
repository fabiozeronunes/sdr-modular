"""Cliente de IA — usa o próprio OpenCode como cérebro (custo R$ 0).

Por que `opencode run` e não o roteador direto?
  O roteador em 127.0.0.1:20128 rejeita a chave que está no config
  (401 invalid_api_key), mas o CLI do OpenCode já está autenticado
  e resolve o provider sozinho. Então delegamos pra ele.

Formato: `opencode run --format json "<prompt>"` devolve linhas JSON;
a linha {"type":"text", ...} carrega a resposta.
"""

from __future__ import annotations

import json
import subprocess
import sys

from .config import ROOT

TIMEOUT = 180


def _run_opencode(prompt: str, timeout: int = TIMEOUT) -> str:
    """Envia um prompt ao OpenCode e devolve só o texto da resposta.

    Tenta até 3 vezes se o OpenCode falhar com erros transitórios
    (ex: 'upstream connection lost', timeouts, 429 rate limit).
    """
    cmd = ["opencode", "run", "--format", "json", prompt]
    max_tentativas = 3
    ultimo_erro = None

    for tentativa in range(1, max_tentativas + 1):
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(ROOT),
            )
        except subprocess.TimeoutExpired:
            ultimo_erro = f"IA demorou mais de {timeout}s para responder."
            if tentativa < max_tentativas:
                import time
                time.sleep(5)
                continue
            raise RuntimeError(ultimo_erro)
        except FileNotFoundError:
            raise RuntimeError("Comando 'opencode' não encontrado no PATH.")

        if proc.returncode == 0:
            return _extract_text(proc.stdout)

        err = (proc.stderr or proc.stdout or "").strip()
        ultimo_erro = f"OpenCode falhou (exit {proc.returncode}): {err[:400]}"

        # Erros transitórios: tenta de novo
        erros_transitorios = [
            "upstream connection lost",
            "connection reset",
            "ECONNRESET",
            "ETIMEDOUT",
            "timeout",
            "429",
            "rate limit",
            "FreeUsageLimit",
        ]
        if any(e.lower() in err.lower() for e in erros_transitorios):
            if tentativa < max_tentativas:
                import time
                time.sleep(5 * tentativa)  # backoff: 5s, 10s
                continue

        # Erro não transitório: não adianta tentar de novo
        raise RuntimeError(ultimo_erro)

    raise RuntimeError(ultimo_erro or "Falha desconhecida na IA.")


def _extract_text(stdout: str) -> str:
    """Pega o texto de resposta das linhas JSON do --format json."""
    chunks: list[str] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") == "text":
            part = obj.get("part") or {}
            txt = part.get("text")
            if txt:
                chunks.append(txt)

    if not chunks:
        # fallback: devolve tudo que parecer útil
        return stdout.strip()
    return "\n".join(chunks).strip()


def chat(system: str, user: str, temperature: float = 0.4) -> str:
    """Pede uma resposta em texto puro, com instrução de sistema."""
    prompt = f"{system.strip()}\n\n---\n\n{user.strip()}"
    return _run_opencode(prompt)


def chat_json(system: str, user: str, temperature: float = 0.3) -> dict:
    """Pede JSON e devolve o dict já parseado."""
    system = system.strip()
    system += (
        "\n\nIMPORTANTE: responda APENAS com JSON válido, "
        "sem comentários e sem texto fora do JSON. "
        "Não use blocos de código markdown."
    )
    raw = chat(system, user, temperature)
    return _parse_json(raw)


def _parse_json(raw: str) -> dict:
    text = raw.strip()

    # remove eventual bloco ```json
    if "```" in text:
        parts = text.split("```")
        for part in parts:
            part = part.strip()
            if part.startswith("json"):
                part = part[4:].strip()
            if part.startswith("{"):
                text = part
                break

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return json.loads(text[start:end + 1])

    raise ValueError(f"Não consegui interpretar o JSON da IA:\n{raw[:400]}")


def ping() -> tuple[bool, str]:
    """Testa se a IA responde. Retorna (ok, mensagem)."""
    try:
        out = chat("Responda exatamente: ok", "teste de conexão")
        return True, f"IA OK — OpenCode respondeu: {out.strip()[:60]}"
    except Exception as exc:  # noqa: BLE001
        return False, f"IA indisponível: {exc}"
