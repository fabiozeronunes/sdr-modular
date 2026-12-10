#!/usr/bin/env python3
"""Script para exportar o projeto SDR para deploy em hospedagens como PythonAnywhere/Render.

Gera um arquivo zip contendo todos os arquivos necessários para rodar o projeto.
"""

import zipfile
import os
from pathlib import Path

PROJECT_DIR = Path(__file__).parent
ZIP_PATH = PROJECT_DIR / "sdr_project_export.zip"

# Arquivos e pastas essenciais para o projeto funcionar
ESSENTIAL_FILES = [
    # Main server
    "web.py",

    # HTML files (primary index)
    "web/index.html",

    # Database and engine
    "engine/db.py",
    "engine/atendimento.py",
    "engine/leads.py",
    "engine/config.py",

    # Features
    "engine/dialer.py",
    "engine/whatsapp.py",
    "engine/qualify.py",
    "engine/voice.py",

    # Config and extras
    "config.yaml",
    "exemplo-leads.csv",
]

# Pasta modules (se houver __init__.py ou arquivos relevantes)
ESSENTIAL_FOLDERS = [
    "modules",
    "data",
]


def collect_files():
    """Collect all essential files and folders for the zip."""
    collected = []

    # Add individual files
    for filename in ESSENTIAL_FILES:
        filepath = PROJECT_DIR / filename
        if filepath.exists():
            collected.append(filepath)
            print(f"[OK] {filename}")
        else:
            print(f"[MISS] {filename} (não encontrado)")

    # Add folders with their contents
    for foldername in ESSENTIAL_FOLDERS:
        folderpath = PROJECT_DIR / foldername
        if folderpath.is_dir():
            for root, dirs, files in os.walk(folderpath):
                for f in files:
                    fp = Path(root) / f
                    # Skip pycache and temporary files
                    if "__pycache__" not in str(fp) and not f.endswith(".pyc"):
                        collected.append(fp)
                        print(f"[OK] {fp.relative_to(PROJECT_DIR)}")
            # Also add the folder itself marker (empty folders still need structure)
            collected.append(folderpath)

    return collected


def create_zip(files):
    """Create a zip file containing the project files."""
    print(f"\nCriando ZIP em: {ZIP_PATH}...")
    
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as zf:
        for filepath in files:
            # Store relative path inside the zip
            arcname = filepath.relative_to(PROJECT_DIR)
            zf.write(filepath, arcname)
            print(f"  Adicionado: {arcname}")


def main():
    print("=" * 60)
    print("Exportador de Projeto SDR para Deploy")
    print("=" * 60)
    print()

    files = collect_files()

    if not files:
        print("\nNenhum arquivo encontrado para exportar!")
        return

    print(f"\nTotal de itens: {len(files)}")
    confirm = input("\nDeseja criar o arquivo ZIP? (s/n): ").strip().lower()
    
    if confirm in ("s", "sim", "y", "yes"):
        create_zip(files)
        print(f"\n✅ ZIP criado com sucesso em: {ZIP_PATH}")
        print("\nPara fazer deploy:")
        print("  1. Faça upload do arquivo sdr_project_export.zip para sua hospedagem")
        print("  2. Descompacte e execute: python web.py")
        print("  3. Ou use o painel da hospedadora (PythonAnywhere, Render, etc.)")
    else:
        print("Operação cancelada.")


if __name__ == "__main__":
    main()