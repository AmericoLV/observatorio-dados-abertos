"""Indicadores de cada conjunto e de cada portal (a camada "ouro" do lakehouse)."""

from __future__ import annotations

import datetime as dt

import duckdb
import pyarrow as pa

from .config import FUSO
from .normalizacao import extensao_da_url, rotulo_periodicidade

# Endereços sem extensão de arquivo nesses formatos costumam ser APIs: a data registrada para o
# recurso é a do cadastro do endereço, e não a do dado.
_FORMATOS_DE_API = {"JSON", "ODATA", "API", "XML", "LINK", "HTML", "WSDL"}

# Rótulos usados no painel.
SITUACOES = {"em_dia": "Em dia", "atrasado": "Atrasado", "sem_periodicidade": "Sem periodicidade"}
RESULTADOS = {
    "ok": "No ar",
    "quebrado": "Fora do ar",
    "erro_servidor": "Erro no servidor",
    "inconclusivo": "Inconclusivo",
    "nao_verificado": "Não verificado",
}
FONTES = {
    "sgs": "data do último valor da série (API do SGS)",
    "servidor": "data do arquivo informada pelo servidor",
    "portal": "data do arquivo registrada no portal",
    "metadados": "data da última alteração dos metadados",
}


def dia_local(valor: dt.datetime | dt.date | None) -> dt.date | None:
    if valor is None:
        return None
    if isinstance(valor, dt.datetime):
        if valor.tzinfo is None:
            valor = valor.replace(tzinfo=dt.UTC)
        return valor.astimezone(FUSO).date()
    return valor


def limite_de_dias(periodicidade_dias: int, fonte: str) -> int:
    """Quantos dias sem atualização um conjunto pode ter antes de ser considerado atrasado.

    - datas de publicação (arquivo ou metadados): o dobro da periodicidade, com folga mínima de 3 dias;
    - séries do SGS, que trazem a data de referência do dado (e não a de publicação): três períodos,
      com mínimo de 7 dias, porque os dados costumam sair semanas depois do período a que se referem.
    """
    if fonte == "sgs":
        return max(3 * periodicidade_dias, 7)
    return max(2 * periodicidade_dias, periodicidade_dias + 3)


def e_api(conjunto: dict, principal: dict | None) -> bool:
    """O conjunto é servido por uma API, e não por arquivos."""
    if conjunto.get("codigo_sgs"):
        return True
    if not principal:
        return False
    return extensao_da_url(principal.get("url")) is None and principal.get("formato") in _FORMATOS_DE_API


def data_de_atualizacao(
    conjunto: dict, principal: dict | None, ultima: dict | None
) -> tuple[dt.date | None, str | None]:
    """A melhor evidência disponível de quando o conjunto foi atualizado pela última vez."""
    if ultima and ultima.get("ultimo_dado"):
        return ultima["ultimo_dado"], "sgs"
    if e_api(conjunto, principal):
        datas = [d for d in (dia_local(conjunto.get("data_arquivos")), dia_local(conjunto.get("modificado_em"))) if d]
        return (max(datas), "metadados") if datas else (None, None)
    data_portal = dia_local(conjunto.get("data_arquivos"))
    mesma_url = ultima and principal and ultima.get("url") == principal.get("url")
    if mesma_url and ultima.get("modificado_http"):
        data_servidor = dia_local(ultima["modificado_http"])
        verificado = dia_local(ultima.get("verificado_em"))
        # Se o portal registrou um arquivo novo depois da nossa última verificação, vale o portal.
        if data_portal and verificado and data_portal > verificado:
            return data_portal, "portal"
        return data_servidor, "servidor"
    if data_portal:
        return data_portal, "portal"
    return dia_local(conjunto.get("modificado_em")), "metadados"


def avaliar_conjunto(conjunto: dict, principal: dict | None, ultima: dict | None, hoje: dt.date) -> dict:
    data, fonte = data_de_atualizacao(conjunto, principal, ultima)
    dias = max((hoje - data).days, 0) if data else None
    periodicidade_dias = conjunto.get("periodicidade_dias")
    prazo = None
    if periodicidade_dias:
        prazo = limite_de_dias(periodicidade_dias, fonte or "")
        situacao = "em_dia" if dias is not None and dias <= prazo else "atrasado"
    else:
        situacao = "sem_periodicidade"
    atualizado = situacao == "em_dia" or (situacao == "sem_periodicidade" and dias is not None and dias <= 365)

    resultado = (ultima or {}).get("resultado") or "nao_verificado"
    no_ar = True if resultado == "ok" else (False if resultado in ("quebrado", "erro_servidor") else None)
    verificado_em = dia_local((ultima or {}).get("verificado_em"))
    formato_aberto = bool(conjunto.get("formato_aberto")) or (ultima or {}).get("esquema_tipo") == "zip"
    licenca_aberta = bool(conjunto.get("licenca_aberta"))
    if not licenca_aberta:
        estrelas = 0
    elif formato_aberto:
        estrelas = 3
    else:
        estrelas = max(1, min(int(conjunto.get("estrelas") or 1), 2))
    declara = conjunto.get("periodicidade") != "nao_declarada"

    return {
        "portal": conjunto["portal"],
        "conjunto_id": conjunto["conjunto_id"],
        "titulo": conjunto.get("titulo") or conjunto.get("nome"),
        "organizacao": conjunto.get("organizacao") or "Não informado",
        "url_pagina": conjunto.get("url_pagina"),
        "periodicidade": conjunto.get("periodicidade"),
        "periodicidade_rotulo": rotulo_periodicidade(conjunto.get("periodicidade") or "nao_declarada",
                                                     periodicidade_dias),
        "periodicidade_texto": conjunto.get("periodicidade_texto"),
        "data_atualizacao": data,
        "fonte_data": fonte,
        "dias_sem_atualizacao": dias,
        "prazo_dias": prazo,
        "situacao": situacao,
        "atualizado": atualizado,
        "recurso_principal": (principal or {}).get("nome"),
        "formato_principal": (principal or {}).get("formato"),
        "url_principal": (principal or {}).get("url"),
        "verificado_em": verificado_em,
        "verificado_7d": verificado_em is not None and (hoje - verificado_em).days <= 7,
        "resultado": resultado,
        "status_http": (ultima or {}).get("status_http"),
        "detalhe": (ultima or {}).get("detalhe"),
        "no_ar": no_ar,
        "n_colunas": (ultima or {}).get("n_colunas"),
        "licenca": conjunto.get("licenca") or "Não informado",
        "licenca_aberta": licenca_aberta,
        "formato_aberto": formato_aberto,
        "estrelas": estrelas,
        "aberto": licenca_aberta and formato_aberto,
        "tem_descricao": bool(conjunto.get("tem_descricao")),
        "declara_periodicidade": declara,
        "documentado": bool(conjunto.get("tem_descricao")) and declara,
        "n_recursos": conjunto.get("n_recursos") or 0,
        "formatos": conjunto.get("formatos") or [],
    }


_SQL_AGREGADO = """
SELECT {grupo},
       count(*)                                                            AS n_conjuntos,
       sum(n_recursos)                                                     AS n_recursos,
       avg(CASE WHEN atualizado THEN 1.0 ELSE 0.0 END)                     AS pct_atualizado,
       avg(CASE situacao WHEN 'em_dia' THEN 1.0 WHEN 'atrasado' THEN 0.0 END) AS pct_em_dia,
       count(*) FILTER (WHERE situacao <> 'sem_periodicidade')             AS n_com_periodicidade,
       avg(CASE WHEN no_ar THEN 1.0 WHEN NOT no_ar THEN 0.0 END)            AS pct_no_ar,
       avg(CASE WHEN aberto THEN 1.0 ELSE 0.0 END)                         AS pct_aberto,
       avg(CASE WHEN documentado THEN 1.0 ELSE 0.0 END)                    AS pct_documentado,
       avg(CASE WHEN licenca_aberta THEN 1.0 ELSE 0.0 END)                 AS pct_licenca_aberta,
       avg(CASE WHEN formato_aberto THEN 1.0 ELSE 0.0 END)                 AS pct_formato_aberto,
       avg(CASE WHEN declara_periodicidade THEN 1.0 ELSE 0.0 END)          AS pct_declara_periodicidade,
       avg(CASE WHEN tem_descricao THEN 1.0 ELSE 0.0 END)                  AS pct_descricao,
       median(dias_sem_atualizacao)                                        AS mediana_dias,
       count(*) FILTER (WHERE verificado_7d)                               AS n_verificados_7d,
       count(*) FILTER (WHERE resultado IN ('quebrado', 'erro_servidor'))  AS n_fora_do_ar,
       count(*) FILTER (WHERE resultado = 'inconclusivo')                  AS n_inconclusivos,
       count(*) FILTER (WHERE situacao = 'atrasado')                       AS n_atrasados,
       avg(estrelas)                                                       AS media_estrelas
FROM avaliados
GROUP BY {grupo}
ORDER BY {grupo}
"""

_COLUNAS_AGREGADAS = [
    "portal", "organizacao", "titulo", "situacao", "atualizado", "no_ar", "aberto", "documentado", "licenca_aberta",
    "formato_aberto", "declara_periodicidade", "tem_descricao", "dias_sem_atualizacao", "verificado_7d",
    "resultado", "n_recursos", "estrelas",
]


def _dicionarios(cursor) -> list[dict]:
    colunas = [descricao[0] for descricao in cursor.description]
    return [dict(zip(colunas, linha, strict=True)) for linha in cursor.fetchall()]


def indice(linha: dict) -> float:
    """Média simples das quatro dimensões, de 0 a 100. "No ar" só entra quando houve verificação."""
    partes = [linha["pct_atualizado"], linha["pct_aberto"], linha["pct_documentado"]]
    if linha.get("pct_no_ar") is not None:
        partes.append(linha["pct_no_ar"])
    return round(100 * sum(partes) / len(partes), 1)


def agregar(avaliados: list[dict]) -> tuple[list[dict], list[dict]]:
    """Indicadores por portal e por organização de cada portal."""
    if not avaliados:
        return [], []
    tabela = pa.Table.from_pylist([{c: a[c] for c in _COLUNAS_AGREGADAS} for a in avaliados])
    conexao = duckdb.connect()
    conexao.register("avaliados", tabela)
    por_portal = _dicionarios(conexao.execute(_SQL_AGREGADO.format(grupo="portal")))
    por_org = _dicionarios(conexao.execute(_SQL_AGREGADO.format(grupo="portal, organizacao")))
    conexao.close()
    for linha in por_portal + por_org:
        linha["indice"] = indice(linha)
    return por_portal, por_org
