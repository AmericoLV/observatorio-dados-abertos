"""Configuração: portais monitorados e constantes compartilhadas."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from zoneinfo import ZoneInfo

URL_PROJETO = "https://github.com/AmericoLV/observatorio-dados-abertos"
URL_PAINEL = "https://americolv.github.io/observatorio-dados-abertos/"
USER_AGENT = f"ObservatorioDadosAbertos/0.3 (+{URL_PROJETO})"
FUSO = ZoneInfo("America/Sao_Paulo")


@dataclass(frozen=True)
class Portal:
    id: str
    nome: str
    orgao: str
    esfera: str
    url: str
    # Estado e município de todos os endereços do portal, quando ele é de um só estado ou município.
    # Servem para geolocalizar endereços de arquivos que não têm as colunas de UF ou de município.
    uf: str | None = None
    municipio: str | None = None


def carregar_portais(caminho: str | Path | None = None) -> list[Portal]:
    """Lê a lista de portais do arquivo portais.toml do pacote ou de outro caminho."""
    if caminho:
        texto = Path(caminho).read_text(encoding="utf-8")
    else:
        texto = resources.files("observatorio").joinpath("portais.toml").read_text(encoding="utf-8")
    dados = tomllib.loads(texto)
    portais = [Portal(**{**p, "url": p["url"].rstrip("/")}) for p in dados["portal"]]
    ids = [p.id for p in portais]
    if len(ids) != len(set(ids)):
        raise ValueError("Há portais com o mesmo id em portais.toml")
    return portais
