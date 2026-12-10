#!/usr/bin/env python3
"""SDR Modular — linha de comando.

Uso:
  python3 sdr.py importar leads.csv
  python3 sdr.py listar
  python3 sdr.py qualificar 1
  python3 sdr.py qualificar --todos
  python3 sdr.py mensagem 1 --canal whatsapp
  python3 sdr.py objecao 1 "tá caro"
  python3 sdr.py agendar 1
  python3 sdr.py followup
  python3 sdr.py status 1 enviado
  python3 sdr.py painel
  python3 sdr.py módulos
"""

from __future__ import annotations

import argparse
import sys
import textwrap

from engine import compose, config, db, leads, qualify, schedule

CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"

FAIXA_COR = {"quente": RED, "morno": YELLOW, "frio": DIM}


def cor(txt: str, c: str) -> str:
    if not sys.stdout.isatty():
        return txt
    return f"{c}{txt}{RESET}"


def wrap(txt: str, indent: str = "  ") -> str:
    return textwrap.fill(
        txt, width=78, initial_indent=indent, subsequent_indent=indent
    )


def _get_module():
    return config.load_module()


# ---------------------------------------------------------------- comandos

def cmd_importar(args):
    res = leads.import_csv(args.csv, origem=args.origem)
    print(cor(f"\n✔ {res['inseridos']} lead(s) importado(s)", GREEN))
    if res["pulados"]:
        print(cor(f"  {res['pulados']} pulado(s)", YELLOW))
    for e in res["erros"][:10]:
        print(cor(f"    - {e}", DIM))
    print()


def cmd_listar(args):
    rows = db.all_leads(status=args.status)
    if not rows:
        print(cor("\nNenhum lead no banco. Use: python3 sdr.py importar arquivo.csv\n", DIM))
        return
    print(cor(f"\n{len(rows)} lead(s):\n", BOLD))
    print(f"  {'ID':>3}  {'FAIXA':<7} {'SCORE':>5}  {'STATUS':<16} NOME")
    print(f"  {'--':>3}  {'-----':<7} {'-----':>5}  {'------':<16} ----")
    for r in rows:
        fx = r.get("faixa") or "-"
        c = FAIXA_COR.get(fx, "")
        print(
            f"  {r['id']:>3}  {cor(f'{fx:<7}', c)} {r['score']:>5}  "
            f"{(r.get('status') or '-'):<16} {r.get('nome','')}"
        )
    print()


def cmd_qualificar(args):
    module = _get_module()
    if args.todos:
        print(cor("\nQualificando todos os leads novos...\n", DIM))
        results = qualify.qualify_all(module, only_new=True)
        quentes = sum(1 for r in results if r.get("faixa") == "quente")
        print(cor(f"✔ {len(results)} qualificado(s), {quentes} quente(s)\n", GREEN))
        return

    if not args.id:
        print(cor("Informe o ID do lead ou use --todos", RED))
        return

    print(cor(f"\nQualificando lead {args.id}...", DIM))
    r = qualify.qualify_lead(args.id, module)
    c = FAIXA_COR.get(r["faixa"], "")
    print(cor(f"\n  {r['nome']}", BOLD))
    print(f"  Score: {cor(str(r['score']), c)}  →  {cor(r['faixa'].upper(), c)}")
    print(f"  Motivo: {r['motivo']}")
    print(f"  Resumo: {r['resumo']}")
    if r["respostas"]:
        print(cor("\n  Respostas:", DIM))
        for k, v in r["respostas"].items():
            print(f"    {k}: {v}")
    print()


def cmd_mensagem(args):
    module = _get_module()
    print(cor(f"\nGerando mensagem ({args.canal})...\n", DIM))
    texto = compose.compose(args.id, canal=args.canal, module=module)

    print(cor("─" * 60, DIM))
    print(texto.strip())
    print(cor("─" * 60, DIM))
    print(cor("\n✔ Salvo no banco. Copie e envie na mão.\n", GREEN))


def cmd_objecao(args):
    module = _get_module()
    print(cor("\nGerando resposta...\n", DIM))
    texto = compose.objection_reply(args.id, args.texto, module=module)
    print(cor("─" * 60, DIM))
    print(texto.strip())
    print(cor("─" * 60, DIM))
    print()


def cmd_agendar(args):
    cfg = config.load_config()
    data = schedule.schedule_followup(args.id, cfg, days=args.dias)
    print(cor(f"\n✔ Lead {args.id} agendado para follow-up em {data}\n", GREEN))


def cmd_agenda_reuniao(args):
    data = schedule.agenda(args.id, args.quando, config.load_config())
    print(cor(f"\n✔ Reunião marcada: {data} (lead {args.id})\n", GREEN))


def cmd_followup(args):
    cfg = config.load_config()
    due = schedule.due_followups()
    if not due:
        print(cor("\n✔ Nenhum follow-up pendente hoje.\n", GREEN))
        return
    print(cor(f"\n{len(due)} follow-up(s) para hoje:\n", BOLD))
    for r in due:
        fx = r.get("faixa") or ""
        c = FAIXA_COR.get(fx, "")
        print(f"  [{cor(f'{fx:<7}', c)}] {r['nome']}")
        if r.get("mensagem"):
            print(wrap(f"msg: {r['mensagem'][:160]}", indent="      "))
        elif r.get("observacao"):
            print(wrap(f"obs: {r['observacao'][:160]}", indent="      "))
        print()
    print(cor("  Dica: python3 sdr.py mensagem <id> --canal whatsapp\n", DIM))


def cmd_followup_msg(args):
    from engine import compose
    print(cor("\nGerando follow-up...\n", DIM))
    texto = compose.followup_message(args.id, canal=args.canal)
    print(cor("─" * 60, DIM))
    print(texto.strip())
    print(cor("─" * 60, DIM))
    print(cor("\n✔ Copie e envie na mão. Depois: python3 sdr.py status %s enviado\n"
              % args.id, GREEN))


def cmd_status(args):
    schedule.mark(args.id, args.status)
    print(cor(f"\n✔ Lead {args.id} → {args.status}\n", GREEN))


def cmd_painel(args):
    cfg = config.load_config()
    mod = config.active_module_name(cfg)
    s = schedule.summary(cfg)

    print()
    print(cor("  ╔══════════════════════════════════════╗", CYAN))
    print(cor("  ║         SDR MODULAR — PAINEL         ║", CYAN))
    print(cor("  ╚══════════════════════════════════════╝", CYAN))
    print(f"\n  Módulo ativo: {cor(mod, BOLD)}")
    tot = s["por_status"]
    print(f"  Total de leads: {s['totais']}")
    for st in ("novo", "qualificado", "mensagem_pronta", "enviado",
               "respondeu", "agendado", "reuniao_marcada", "fechado"):
        if tot.get(st):
            print(f"    {st:<18} {tot[st]}")
    print(cor(f"\n  Follow-ups para hoje: {s['followups_hoje']}", YELLOW))
    print()


def cmd_modulos(args):
    mods = config.list_modules()
    ativo = config.active_module_name()
    print(cor("\nMódulos disponíveis:\n", BOLD))
    for m in mods:
        mark = cor("  ← ATIVO", GREEN) if m == ativo else ""
        print(f"    {m}{mark}")
    print(cor("\n  Para trocar, edite config.yaml → modulo_ativo\n", DIM))


def llm_ping():
    from engine import llm
    return llm.ping()


def cmd_ping(args):
    ok, msg = llm_ping()
    print(cor(f"\n  {msg}\n", GREEN if ok else RED))


# ---------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sdr",
        description="SDR Modular — qualifica, redige e agenda seus leads.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="cmd", help="comandos")

    sp = sub.add_parser("importar", help="importar CSV de leads")
    sp.add_argument("csv", help="caminho do arquivo .csv")
    sp.add_argument("--origem", default="csv", help="tag de origem")
    sp.set_defaults(fn=cmd_importar)

    sp = sub.add_parser("listar", help="listar leads")
    sp.add_argument("--status", default=None, help="filtrar por status")
    sp.set_defaults(fn=cmd_listar)

    sp = sub.add_parser("qualificar", help="qualificar com IA")
    sp.add_argument("id", nargs="?", type=int, help="ID do lead")
    sp.add_argument("--todos", action="store_true", help="qualificar todos os novos")
    sp.set_defaults(fn=cmd_qualificar)

    sp = sub.add_parser("mensagem", help="gerar mensagem pronta")
    sp.add_argument("id", type=int, help="ID do lead")
    sp.add_argument("--canal", default="whatsapp",
                    choices=["whatsapp", "ligacao", "instagram", "linkedin"])
    sp.set_defaults(fn=cmd_mensagem)

    sp = sub.add_parser("objecao", help="responder a uma objeção")
    sp.add_argument("id", type=int)
    sp.add_argument("texto", help='ex: "tá caro"')
    sp.set_defaults(fn=cmd_objecao)

    sp = sub.add_parser("agendar", help="agendar follow-up")
    sp.add_argument("id", type=int)
    sp.add_argument("--dias", type=int, default=None, help="dias a partir de hoje")
    sp.set_defaults(fn=cmd_agendar)

    sp = sub.add_parser("reuniao", help="registrar reunião marcada")
    sp.add_argument("id", type=int)
    sp.add_argument("quando", help='ex: "2026-12-10" ou "quinta 14h"')
    sp.set_defaults(fn=cmd_agenda_reuniao)

    sp = sub.add_parser("followup", help="ver follow-ups de hoje")
    sp.set_defaults(fn=cmd_followup)

    sp = sub.add_parser("followup-msg", help="gerar mensagem de follow-up pronta")
    sp.add_argument("id", type=int, help="ID do lead")
    sp.add_argument("--canal", default=None,
                    choices=["whatsapp", "ligacao", "instagram", "linkedin"])
    sp.set_defaults(fn=cmd_followup_msg)

    sp = sub.add_parser("status", help="mudar status de um lead")
    sp.add_argument("id", type=int)
    sp.add_argument("status", choices=[
        "novo", "qualificado", "mensagem_pronta", "followup_pronto", "enviado",
        "respondeu", "agendado", "reuniao_marcada", "fechado", "perdido",
    ])
    sp.set_defaults(fn=cmd_status)

    sp = sub.add_parser("painel", help="resumo geral")
    sp.set_defaults(fn=cmd_painel)

    sp = sub.add_parser("modulos", help="listar módulos de negócio")
    sp.set_defaults(fn=cmd_modulos)

    sp = sub.add_parser("ping", help="testar a conexão com a IA")
    sp.set_defaults(fn=cmd_ping)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "fn", None):
        parser.print_help()
        return 1
    try:
        args.fn(args)
        return 0
    except FileNotFoundError as exc:
        print(cor(f"\n  Erro: {exc}\n", RED))
        return 1
    except ValueError as exc:
        print(cor(f"\n  Erro: {exc}\n", RED))
        return 1
    except KeyboardInterrupt:
        print(cor("\n  Cancelado.\n", YELLOW))
        return 130
    except Exception as exc:  # noqa: BLE001
        print(cor(f"\n  Erro inesperado: {exc}\n", RED))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
