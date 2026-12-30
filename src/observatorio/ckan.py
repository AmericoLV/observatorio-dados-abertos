"""Coleta dos metadados de um portal CKAN pela API de busca (package_search)."""

from __future__ import annotations

import logging
import time

import requests

from .config import Portal

log = logging.getLogger(__name__)

LINHAS_POR_PAGINA = 500  # páginas menores e uma pausa entre elas pesam menos para o servidor do portal


class ErroColeta(RuntimeError):
    """A API do portal não devolveu os metadados esperados."""


def coletar_pacotes(
    portal: Portal,
    sessao: requests.Session,
    linhas: int = LINHAS_POR_PAGINA,
    pausa: float = 1.0,
) -> list[dict]:
    """Devolve todos os conjuntos públicos do portal, com os recursos de cada um.

    A paginação usa ordem fixa por nome, para que um conjunto alterado durante a coleta
    não mude de página. Repetições são removidas pelo id do conjunto.
    """
    url = f"{portal.url}/api/3/action/package_search"
    pacotes: list[dict] = []
    inicio = 0
    total: int | None = None
    while total is None or inicio < total:
        resposta = sessao.get(
            url,
            params={"rows": linhas, "start": inicio, "sort": "name asc"},
            timeout=(15, 180),
        )
        resposta.raise_for_status()
        corpo = resposta.json()
        if not corpo.get("success"):
            raise ErroColeta(f"{portal.id}: a API respondeu sem sucesso: {str(corpo)[:200]}")
        resultado = corpo["result"]
        total = int(resultado["count"])
        lote = resultado.get("results") or []
        if not lote:
            break
        pacotes.extend(lote)
        inicio += len(lote)
        if inicio < total:
            time.sleep(pausa)

    unicos = {p["id"]: p for p in pacotes}
    if total and len(unicos) < total:
        log.warning("%s: a API informou %d conjuntos, mas vieram %d", portal.id, total, len(unicos))
    return list(unicos.values())
