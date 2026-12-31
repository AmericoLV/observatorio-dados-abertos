"""Linha de comando: `python -m observatorio executar` roda o observatório inteiro."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .pipeline import Opcoes, executar, regerar_painel


def main(argumentos: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="observatorio", description=__doc__)
    sub = parser.add_subparsers(dest="comando", required=True)
    rodar = sub.add_parser("executar", help="coleta, verifica, calcula os indicadores e gera o painel")
    rodar.add_argument("--lakehouse", type=Path, default=Path("dados/lakehouse"),
                       help="pasta do lakehouse Iceberg (padrão: dados/lakehouse)")
    rodar.add_argument("--site", type=Path, default=Path("site"), help="pasta do painel gerado (padrão: site)")
    rodar.add_argument("--portais", help="ids separados por vírgula, por exemplo ons,cvm (padrão: todos)")
    rodar.add_argument("--limite-verificacoes", type=int, default=2500,
                       help="máximo de arquivos verificados nesta execução (padrão: 2500)")
    rodar.add_argument("--tempo-maximo", type=float, default=25,
                       help="minutos dedicados às verificações (padrão: 25)")
    rodar.add_argument("--sem-verificacoes", action="store_true", help="só coleta os metadados")
    rodar.add_argument("--sem-enderecos", action="store_true",
                       help="não faz as amostras de endereços nem procura os endereços no CNEFE")
    rodar.add_argument("--limite-enderecos", type=int, default=150,
                       help="máximo de conjuntos com amostra de endereços nesta execução (padrão: 150)")
    rodar.add_argument("--tempo-maximo-enderecos", type=float, default=8,
                       help="minutos dedicados à leitura das amostras de endereços (padrão: 8)")
    rodar.add_argument("-v", "--detalhado", action="store_true", help="mostra mais mensagens")
    painel = sub.add_parser("painel", help="gera o painel de novo a partir do lakehouse, sem coletar nada")
    painel.add_argument("--lakehouse", type=Path, default=Path("dados/lakehouse"))
    painel.add_argument("--site", type=Path, default=Path("site"))
    painel.add_argument("-v", "--detalhado", action="store_true", help="mostra mais mensagens")
    args = parser.parse_args(argumentos)

    logging.basicConfig(level=logging.DEBUG if args.detalhado else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    logging.getLogger("urllib3").setLevel(logging.ERROR)  # as novas tentativas já aparecem no resultado
    for barulhento in ("pyiceberg", "fsspec"):
        logging.getLogger(barulhento).setLevel(logging.WARNING)

    if args.comando == "painel":
        regerar_painel(args.lakehouse, args.site)
        print(f"Painel gerado em {args.site}")
        return 0

    opcoes = Opcoes(
        lakehouse=args.lakehouse,
        site=args.site,
        portais=[p.strip() for p in args.portais.split(",")] if args.portais else None,
        limite_verificacoes=args.limite_verificacoes,
        verificar=not args.sem_verificacoes,
        tempo_maximo_verificacoes=args.tempo_maximo * 60,
        amostrar_enderecos=not args.sem_enderecos,
        limite_enderecos=args.limite_enderecos,
        tempo_maximo_enderecos=args.tempo_maximo_enderecos * 60,
    )
    resumo = executar(opcoes)
    print(json.dumps(resumo, ensure_ascii=False, indent=2, default=str))
    falhas = [pid for pid, info in resumo["portais"].items() if "erro" in info]
    return 1 if falhas and len(falhas) == len(resumo["portais"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
