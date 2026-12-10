"""Voz — síntese de fala (TTS) para enviar como nota de voz no WhatsApp.

Usa edge-tts (vozes neurais da Microsoft, grátis, sem chave de API).
O arquivo sai em MP3 — formato aceito pelo WhatsApp ao anexar como áudio.

Fluxo: texto da IA → mp3 em data/voz/ → botão tocar/baixar no painel.
Human-in-the-loop: você baixa e manda na mão (sem envio automático).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path

from .config import ROOT

VOZ_DIR = ROOT / "data" / "voz"

# Vozes pt-BR do edge-tts (grátis)
VOZES = {
    "francisca": "pt-BR-FranciscaNeural",   # feminina, padrão
    "antonio": "pt-BR-AntonioNeural",       # masculina
}


class VozErro(RuntimeError):
    pass


def _slug(texto: str) -> str:
    """Nome curto e estável para o arquivo (hash + pedaço do texto)."""
    h = hashlib.sha1(texto.encode("utf-8")).hexdigest()[:10]
    base = re.sub(r"[^a-z0-9]+", "-", texto.lower()).strip("-")[:30]
    return f"{base}-{h}" if base else h


def sintetizar(texto: str, voz: str = "francisca") -> dict:
    """Gera MP3 a partir do texto. Retorna {'arquivo', 'url', 'bytes'}.

    Cache: mesmo texto → mesmo arquivo (não regenera).
    """
    texto = (texto or "").strip()
    if not texto:
        raise VozErro("Nada para sintetizar.")
    if len(texto) > 4000:
        raise VozErro("Texto longo demais para uma nota de voz (máx. 4000 caracteres).")

    nome_voz = VOZES.get(voz) or VOZES["francisca"]
    VOZ_DIR.mkdir(parents=True, exist_ok=True)

    arquivo = VOZ_DIR / f"{_slug(texto)}.mp3"
    if not arquivo.exists() or arquivo.stat().st_size < 500:
        _gerar(texto, nome_voz, arquivo)

    if not arquivo.exists() or arquivo.stat().st_size < 500:
        raise VozErro("Falha ao gerar o áudio.")

    return {
        "arquivo": arquivo.name,
        "url": f"/voz/{arquivo.name}",
        "bytes": arquivo.stat().st_size,
        "voz": voz if voz in VOZES else "francisca",
    }


def _gerar(texto: str, nome_voz: str, destino: Path) -> None:
    try:
        import edge_tts
    except ImportError:
        raise VozErro("edge-tts não instalado (pip install edge-tts).")

    async def _run():
        tts = edge_tts.Communicate(texto, nome_voz)
        await tts.save(str(destino))

    try:
        asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 — rede/timeout do serviço da Microsoft
        raise VozErro(f"TTS indisponível agora: {exc}")


def listar() -> list[str]:
    """Arquivos de áudio já gerados (para limpeza/auditoria)."""
    if not VOZ_DIR.is_dir():
        return []
    return sorted(p.name for p in VOZ_DIR.glob("*.mp3"))
