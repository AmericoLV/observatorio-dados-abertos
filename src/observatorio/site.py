"""Gera o painel estático (HTML, CSS, JavaScript e arquivos de dados) publicado no GitHub Pages."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import re
import shutil
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from email.utils import format_datetime
from importlib import resources
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from jinja2 import Environment, PackageLoader, select_autoescape

from . import __version__
from .config import FUSO, URL_PAINEL, URL_PROJETO, Portal
from .enderecos import PRECISOES
from .esquema import legivel, mudanca_de_colunas, nomes_das_colunas
from .indicadores import FONTES, RESULTADOS, SITUACOES
from .normalizacao import CAMPOS_VERSIONADOS_CONJUNTO

TIPOS_DE_EVENTO = {
    "conjunto_novo": "Conjunto novo",
    "conjunto_removido": "Conjunto removido",
    "arquivo_fora_do_ar": "Arquivo saiu do ar",
    "arquivo_voltou": "Arquivo voltou ao ar",
    "colunas_mudaram": "Colunas mudaram",
}
CAMPOS_PUBLICOS = [
    "portal", "titulo", "url_pagina", "organizacao", "periodicidade_rotulo", "data_atualizacao", "fonte_data",
    "dias_sem_atualizacao", "situacao", "resultado", "estrelas", "formato_principal", "url_principal", "detalhe",
    "verificado_em", "licenca", "documentado",
]
# Cores dos pontos do mapa, do verde (número exato) ao vermelho (só o município).
CORES_PRECISAO = {
    "numero": "#1b7837",
    "numero_aproximado": "#5aae61",
    "logradouro": "#2166ac",
    "cep": "#8073ac",
    "localidade": "#e08214",
    "municipio": "#b2182b",
}
CAMPOS_ENDERECOS = [
    "portal", "titulo", "conjunto_id", "amostrado_em", "linha", "texto", "logradouro", "numero", "bairro", "cep",
    "municipio", "uf", "lat", "lon", "precisao", "tipo_resultado", "desvio_metros", "endereco_encontrado",
    "lat_publicada", "lon_publicada", "distancia_m",
]
# Nomes dos campos versionados do conjunto, como aparecem na página de cada conjunto.
ROTULOS_CAMPOS = {
    "nome": "Nome no endereço da página",
    "titulo": "Título",
    "organizacao": "Organização",
    "licenca": "Licença",
    "tem_descricao": "Tem descrição",
    "periodicidade_texto": "Periodicidade declarada",
    "data_arquivos": "Data do arquivo mais recente",
    "n_recursos": "Número de arquivos",
    "formatos": "Formatos",
    "codigo_sgs": "Código da série no SGS",
}
VERIFICACOES_NA_PAGINA = 30
ARQUIVOS_NA_PAGINA = 15
COLUNAS_NA_PAGINA = 60
MAXIMO_ITENS_FEED = 200
ATOM = "http://www.w3.org/2005/Atom"
_ID_SEGURO = re.compile(r"[A-Za-z0-9_-]{1,100}")
# Caracteres que o XML 1.0 não aceita nem escapados: um só deles, num título vindo de um portal, invalida o feed.
_INVALIDOS_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]")
_PARTES_DO_DETALHE = re.compile(r"(entraram|saíram) ([^;]*)")


def texto_xml(texto: str | None) -> str | None:
    """O texto sem os caracteres que o XML 1.0 proíbe."""
    return None if texto is None else _INVALIDOS_XML.sub("", texto)


def evento_falso(evento: dict) -> bool:
    """Evento de colunas registrado por engano antes da versão 0.3.0, que fica fora do painel e dos feeds.

    Um CSV comprimido com gzip era lido como texto, e as "colunas" eram bytes sem sentido. E um arquivo que só passou
    de Parquet para CSV parecia ter trocado todas as colunas, porque a leitura do Parquet traz o tipo de cada uma
    ("valor:double") e a do CSV não. As leituras novas não registram mais esses eventos.
    """
    if evento.get("tipo") != "colunas_mudaram":
        return False
    detalhe = evento.get("detalhe") or ""
    if not legivel([detalhe]):
        return True
    partes = dict(_PARTES_DO_DETALHE.findall(detalhe))

    def lista(texto: str) -> list[str]:
        return [nome.strip() for nome in texto.removesuffix(" e outras").split(",") if nome.strip()]

    entraram, sairam = lista(partes.get("entraram", "")), lista(partes.get("saíram", ""))
    if not entraram or not sairam:
        return False
    mesmos_nomes = {n.split(":")[0] for n in entraram} == {n.split(":")[0] for n in sairam}
    so_um_lado_com_tipo = all(":" in n for n in entraram) != all(":" in n for n in sairam)
    return mesmos_nomes and so_um_lado_com_tipo


def caminho_conjunto(portal: str, conjunto_id: str) -> str:
    """Endereço da página de um conjunto, relativo à raiz do painel.

    O id do CKAN não muda quando o conjunto é renomeado, por isso o endereço usa o id, e não o nome.
    """
    nome = conjunto_id if _ID_SEGURO.fullmatch(conjunto_id) else hashlib.sha1(conjunto_id.encode()).hexdigest()[:20]
    return f"conjunto/{portal}/{nome}.html"


# Filtros de formatação ---------------------------------------------------------------------

def numero(valor) -> str:
    if valor is None:
        return "Sem dados"
    return f"{int(round(valor)):,}".replace(",", ".")


def porcentagem(valor) -> str:
    if valor is None:
        return "Sem dados"
    return f"{valor * 100:.0f}%"


def data_br(valor) -> str:
    if not valor:
        return "Não informado"
    if isinstance(valor, str):
        valor = dt.date.fromisoformat(valor[:10])
    if isinstance(valor, dt.datetime):
        valor = valor.astimezone(FUSO).date()
    return valor.strftime("%d/%m/%Y")


def dias(valor) -> str:
    if valor is None:
        return "Sem dados"
    quantidade = int(round(valor))
    return "1 dia" if quantidade == 1 else f"{numero(quantidade)} dias"


def nivel(indice) -> str:
    if indice is None:
        return "neutro"
    return "alto" if indice >= 75 else ("medio" if indice >= 50 else "baixo")


def metros(valor) -> str:
    """Distância em metros ou, a partir de 1 km, em quilômetros com uma casa decimal."""
    if valor is None:
        return "Sem dados"
    if valor < 1000:
        return f"{int(round(valor))} m"
    return f"{valor / 1000:.1f} km".replace(".", ",")


def tamanho(valor) -> str:
    """Tamanho de arquivo em bytes, KB, MB ou GB, com uma casa decimal."""
    if valor is None:
        return "Sem dados"
    for unidade, fator in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if valor >= fator:
            return f"{valor / fator:.1f} {unidade}".replace(".", ",")
    return f"{int(valor)} bytes"


def data_hora(valor) -> str:
    """Data e hora no horário de Brasília."""
    if not valor:
        return "Não informado"
    if isinstance(valor, str):
        valor = dt.datetime.fromisoformat(valor)
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=dt.UTC)
    return valor.astimezone(FUSO).strftime("%d/%m/%Y %H:%M")


def duracao(milissegundos) -> str:
    """Tempo de resposta em milissegundos ou, a partir de 1 segundo, em segundos com uma casa decimal."""
    if milissegundos is None:
        return "Sem dados"
    if milissegundos < 1000:
        return f"{int(milissegundos)} ms"
    return f"{milissegundos / 1000:.1f} s".replace(".", ",")


def valor_legivel(valor) -> str:
    """Um valor de campo versionado escrito para pessoas."""
    if valor is None or valor == "" or valor == []:
        return "Não informado"
    if isinstance(valor, bool):
        return "Sim" if valor else "Não"
    if isinstance(valor, dt.datetime):
        return data_hora(valor)
    if isinstance(valor, dt.date):
        return data_br(valor)
    if isinstance(valor, list):
        return ", ".join(str(item) for item in valor)
    if isinstance(valor, int):
        return numero(valor)
    return str(valor)


def _ambiente() -> Environment:
    ambiente = Environment(loader=PackageLoader("observatorio", "templates"),
                           autoescape=select_autoescape(["html"]), trim_blocks=True, lstrip_blocks=True)
    ambiente.filters.update(numero=numero, porcentagem=porcentagem, data_br=data_br, nivel=nivel, dias=dias,
                            metros=metros, tamanho=tamanho, data_hora=data_hora, duracao=duracao)
    ambiente.globals.update(SITUACOES=SITUACOES, RESULTADOS=RESULTADOS, FONTES=FONTES,
                            TIPOS_DE_EVENTO=TIPOS_DE_EVENTO, URL_PROJETO=URL_PROJETO, URL_PAINEL=URL_PAINEL,
                            PRECISOES=PRECISOES, CORES_PRECISAO=CORES_PRECISAO, versao=__version__)
    return ambiente


# Gráficos em SVG -----------------------------------------------------------------------------

def linha_do_tempo(pontos: list[tuple[dt.date, float]], largura: int = 132, altura: int = 34) -> str | None:
    """Pequeno gráfico de linha (0 a 100) com a evolução do índice."""
    if len(pontos) < 2:
        return None
    pontos = sorted(pontos)
    inicio, fim = pontos[0][0].toordinal(), pontos[-1][0].toordinal()
    largura_dias = max(fim - inicio, 1)
    coordenadas = [
        (2 + (p[0].toordinal() - inicio) / largura_dias * (largura - 4), altura - 2 - p[1] / 100 * (altura - 4))
        for p in pontos
    ]
    caminho = " ".join(f"{x:.1f},{y:.1f}" for x, y in coordenadas)
    ultimo = coordenadas[-1]
    return (
        f'<svg class="linha-do-tempo" viewBox="0 0 {largura} {altura}" width="{largura}" height="{altura}" '
        f'role="img" aria-label="Evolução do índice em {len(pontos)} dias">'
        f'<polyline points="{caminho}" fill="none" stroke="currentColor" stroke-width="2" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{ultimo[0]:.1f}" cy="{ultimo[1]:.1f}" r="2.6" fill="currentColor"/></svg>'
    )


# Montagem dos dados do painel ---------------------------------------------------------------

def _totais(avaliados: list[dict]) -> dict:
    def media(chave: str, filtro=None):
        valores = [a[chave] for a in avaliados if (filtro is None or filtro(a)) and a[chave] is not None]
        return sum(1 for v in valores if v) / len(valores) if valores else None

    return {
        "n_conjuntos": len(avaliados),
        "n_recursos": sum(a["n_recursos"] for a in avaliados),
        "pct_atualizado": media("atualizado"),
        "pct_no_ar": media("no_ar"),
        "pct_aberto": media("aberto"),
        "pct_documentado": media("documentado"),
        "n_verificados_7d": sum(1 for a in avaliados if a["verificado_7d"]),
        "n_fora_do_ar": sum(1 for a in avaliados if a["resultado"] in ("quebrado", "erro_servidor")),
        "n_atrasados": sum(1 for a in avaliados if a["situacao"] == "atrasado"),
    }


def _publico(avaliado: dict) -> list:
    linha = []
    for campo in CAMPOS_PUBLICOS:
        valor = avaliado.get(campo)
        if isinstance(valor, dt.date):
            valor = valor.isoformat()
        linha.append(valor)
    return linha


def _escrever_dados(pasta: Path, avaliados: list[dict], portais_painel: list[dict], historico: list[dict],
                    eventos: list[dict], resumo: dict) -> None:
    pasta.mkdir(parents=True, exist_ok=True)
    # O JSON alimenta a tabela de conjuntos do painel e também leva o endereço da página de cada conjunto.
    compacto = {"campos": [*CAMPOS_PUBLICOS, "pagina"], "linhas": [[*_publico(a), a.get("pagina")] for a in avaliados]}
    (pasta / "conjuntos.json").write_text(json.dumps(compacto, ensure_ascii=False, separators=(",", ":")),
                                          encoding="utf-8")
    tabela = pa.Table.from_pylist([{c: a.get(c) for c in [*CAMPOS_PUBLICOS, "conjunto_id", "formatos"]}
                                   for a in avaliados])
    pq.write_table(tabela, pasta / "conjuntos.parquet", compression="zstd")
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow(CAMPOS_PUBLICOS)
    escritor.writerows(_publico(a) for a in avaliados)
    (pasta / "conjuntos.csv").write_text(saida.getvalue(), encoding="utf-8-sig")
    campos_portal = ["id", "nome", "orgao", "esfera", "url", "indice", "n_conjuntos", "n_recursos", "pct_atualizado",
                     "pct_em_dia", "pct_no_ar", "pct_aberto", "pct_documentado", "n_verificados_7d", "n_fora_do_ar",
                     "n_atrasados", "mediana_dias"]
    (pasta / "portais.json").write_text(json.dumps([{c: p.get(c) for c in campos_portal} for p in portais_painel],
                                                   ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (pasta / "historico.json").write_text(json.dumps(historico, ensure_ascii=False, default=str), encoding="utf-8")
    (pasta / "eventos.json").write_text(json.dumps(eventos, ensure_ascii=False, default=str), encoding="utf-8")
    (pasta / "ultima_execucao.json").write_text(json.dumps(resumo, ensure_ascii=False, indent=2, default=str),
                                                encoding="utf-8")


# Página de cada conjunto -------------------------------------------------------------------

def montar_versoes(versoes: list[dict]) -> list[dict]:
    """As versões de um conjunto (SCD tipo 2), da mais nova para a mais antiga, com o que mudou em cada uma."""
    ordenadas = sorted(versoes, key=lambda v: (v["valido_de"] or dt.date.min, bool(v["atual"])))
    linhas = []
    anterior = None
    for versao in ordenadas:
        mudancas = []
        if anterior is not None:
            for campo in CAMPOS_VERSIONADOS_CONJUNTO:
                if anterior.get(campo) != versao.get(campo):
                    mudancas.append({"campo": ROTULOS_CAMPOS.get(campo, campo),
                                     "antes": valor_legivel(anterior.get(campo)),
                                     "depois": valor_legivel(versao.get(campo))})
        linhas.append({"valido_de": versao["valido_de"], "valido_ate": versao["valido_ate"],
                       "atual": bool(versao["atual"]), "hash": (versao.get("hash_atributos") or "")[:10],
                       "mudancas": mudancas, "primeira": anterior is None})
        anterior = versao
    return linhas[::-1]


def montar_recursos(recursos: list[dict], url_principal: str | None) -> dict:
    """Os arquivos que o conjunto tem hoje, com o número de versões guardadas de cada um."""
    por_id: dict[str, list[dict]] = defaultdict(list)
    for recurso in recursos:
        por_id[recurso["recurso_id"]].append(recurso)
    atuais, removidos = [], 0
    for lista in por_id.values():
        atual = next((r for r in lista if r["atual"]), None)
        if atual is None:
            removidos += 1
            continue
        atuais.append({**atual, "n_versoes": len(lista),
                       "principal": bool(url_principal) and atual.get("url") == url_principal})

    def ordem(recurso: dict):
        momento = recurso.get("modificado_em") or recurso.get("criado_em")
        return (not recurso["principal"], -(momento.timestamp() if momento else 0), recurso.get("nome") or "")

    atuais.sort(key=ordem)
    return {"lista": atuais[:ARQUIVOS_NA_PAGINA], "total": len(atuais), "removidos": removidos}


def montar_esquemas(esquemas: list[dict]) -> list[dict]:
    """As colunas do arquivo principal a cada mudança, da leitura mais nova para a mais antiga."""
    linhas = []
    anterior = None
    # Leituras ilegíveis (um arquivo comprimido lido como texto, antes da versão 0.3.0) ficam de fora.
    for esquema in sorted((e for e in esquemas if legivel(e.get("colunas") or [])), key=lambda e: e["verificado_em"]):
        colunas = esquema.get("colunas") or []
        mudanca = None
        if anterior is not None:
            mudanca = mudanca_de_colunas(anterior.get("tipo"), anterior.get("colunas") or [], esquema.get("tipo"),
                                         colunas)
            if mudanca is None:
                mudanca = (f"o arquivo principal passou de {(anterior.get('tipo') or '?').upper()} para "
                           f"{(esquema.get('tipo') or '?').upper()}, com as mesmas colunas")
        linhas.append({
            "verificado_em": esquema["verificado_em"], "tipo": esquema.get("tipo"), "membro": esquema.get("membro"),
            "n_colunas": esquema.get("n_colunas") or len(colunas),
            "colunas": nomes_das_colunas(esquema.get("tipo"), colunas)[:COLUNAS_NA_PAGINA],
            "mais": max(len(colunas) - COLUNAS_NA_PAGINA, 0), "mudanca": mudanca,
        })
        anterior = esquema
    return linhas[::-1]


def _mais_novos(linhas: list[dict], *colunas: str) -> list[dict]:
    return sorted(linhas, key=lambda linha: tuple(str(linha.get(c)) for c in colunas), reverse=True)


# Feeds RSS ---------------------------------------------------------------------------------

def _momento(evento: dict) -> dt.datetime:
    momento = evento.get("registrado_em")
    if isinstance(momento, str):
        momento = dt.datetime.fromisoformat(momento)
    if momento is None:
        momento = dt.datetime.combine(evento["data"], dt.time(10), tzinfo=dt.UTC)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=dt.UTC)
    return momento.astimezone(dt.UTC)


def descrever_evento(evento: dict) -> str:
    """O texto de um evento no feed."""
    detalhe = evento.get("detalhe")
    textos = {
        "conjunto_novo": "O conjunto apareceu no catálogo do portal.",
        "conjunto_removido": "O conjunto saiu do catálogo do portal.",
        "arquivo_fora_do_ar": "O arquivo principal do conjunto deixou de responder" + (f": {detalhe}." if detalhe
                                                                                        else "."),
        "arquivo_voltou": "O arquivo principal do conjunto voltou a responder.",
        "colunas_mudaram": "As colunas do arquivo principal mudaram" + (f": {detalhe}." if detalhe else "."),
    }
    texto = textos.get(evento["tipo"], detalhe or "")
    if evento.get("url_pagina"):
        texto += f" Página do conjunto no portal: {evento['url_pagina']}"
    return texto


def escrever_feed(caminho: Path, titulo: str, descricao: str, link: str, eventos: list[dict],
                  agora: dt.datetime) -> None:
    """Feed RSS 2.0 com as mudanças, da mais recente para a mais antiga.

    Um leitor de feeds (Feedly, Inoreader, Thunderbird, Outlook) confere o arquivo de tempos em tempos e
    avisa quando aparece um item novo.
    """
    ET.register_namespace("atom", ATOM)
    rss = ET.Element("rss", {"version": "2.0"})
    canal = ET.SubElement(rss, "channel")
    def campo(pai: ET.Element, tag: str, texto: str, atributos: dict | None = None) -> None:
        ET.SubElement(pai, tag, atributos or {}).text = texto_xml(texto)

    for tag, texto in (("title", titulo), ("link", link), ("description", descricao), ("language", "pt-BR"),
                       ("lastBuildDate", format_datetime(agora.astimezone(dt.UTC), usegmt=True)),
                       ("generator", f"Observatório dos Dados Abertos {__version__}")):
        campo(canal, tag, texto)
    ET.SubElement(canal, f"{{{ATOM}}}link", {"href": URL_PAINEL + caminho.name, "rel": "self",
                                             "type": "application/rss+xml"})
    for evento in eventos[:MAXIMO_ITENS_FEED]:
        momento = _momento(evento)
        item = ET.SubElement(canal, "item")
        campo(item, "title", f"{TIPOS_DE_EVENTO.get(evento['tipo'], evento['tipo'])}: "
                             f"{evento.get('titulo') or 'conjunto sem título'} ({evento['portal_nome']})")
        campo(item, "link", URL_PAINEL + (evento.get("pagina") or f"portal-{evento['portal']}.html"))
        campo(item, "description", descrever_evento(evento))
        campo(item, "category", evento["portal_nome"])
        campo(item, "guid", f"observatorio:{evento['portal']}:{evento['conjunto_id']}:{evento['tipo']}:"
                            f"{momento.isoformat()}", {"isPermaLink": "false"})
        campo(item, "pubDate", format_datetime(momento, usegmt=True))
    ET.indent(rss, space="  ")
    ET.ElementTree(rss).write(caminho, encoding="utf-8", xml_declaration=True)


def _escrever_mapa(pasta: Path, mapa: dict) -> None:
    """Os pontos do mapa (JSON compacto) e os endereços da amostra em CSV e Parquet."""
    pasta.mkdir(parents=True, exist_ok=True)
    campos_conjunto = ["portal", "portal_nome", "conjunto_id", "titulo", "url_pagina", "pagina"]
    compacto = {
        "precisoes": list(PRECISOES),
        "conjuntos": [[c.get(campo) for campo in campos_conjunto] for c in mapa["conjuntos"]],
        "campos_conjunto": campos_conjunto,
        "pontos": mapa["pontos"],
    }
    (pasta / "enderecos.json").write_text(json.dumps(compacto, ensure_ascii=False, separators=(",", ":")),
                                          encoding="utf-8")
    linhas = [{campo: linha.get(campo) for campo in CAMPOS_ENDERECOS} for linha in mapa["linhas"]]
    esquema = pa.schema([(campo, pa.float64() if campo in ("lat", "lon", "desvio_metros", "lat_publicada",
                                                            "lon_publicada", "distancia_m")
                          else pa.int32() if campo == "linha"
                          else pa.timestamp("us", tz="UTC") if campo == "amostrado_em" else pa.string())
                         for campo in CAMPOS_ENDERECOS])
    pq.write_table(pa.Table.from_pylist(linhas, schema=esquema), pasta / "enderecos.parquet", compression="zstd")
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow(CAMPOS_ENDERECOS)
    escritor.writerows([linha[campo].isoformat() if isinstance(linha[campo], dt.datetime) else linha[campo]
                        for campo in CAMPOS_ENDERECOS] for linha in linhas)
    (pasta / "enderecos.csv").write_text(saida.getvalue(), encoding="utf-8-sig")


def gerar(pasta: Path, portais: list[Portal], avaliados: list[dict], por_portal: list[dict],
          por_organizacao: list[dict], historico: list[dict], eventos: list[dict], resumo: dict,
          agora: dt.datetime, mapa: dict | None = None, historicos: dict | None = None) -> None:
    """Gera o painel inteiro na pasta.

    `historicos` traz, para cada (portal, conjunto_id), as versões, os arquivos, as verificações, as colunas e os
    eventos guardados no lakehouse; com eles, cada conjunto ganha uma página própria.
    """
    pasta = Path(pasta)
    if pasta.exists():
        shutil.rmtree(pasta)
    (pasta / "assets").mkdir(parents=True)
    ambiente = _ambiente()
    eventos = [e for e in eventos if not evento_falso(e)]
    historicos = {chave: {**h, "eventos": [e for e in h.get("eventos", []) if not evento_falso(e)]}
                  for chave, h in (historicos or {}).items()}
    por_chave = {(a["portal"], a["conjunto_id"]): a for a in avaliados}
    for chave, avaliado in por_chave.items():
        avaliado["pagina"] = caminho_conjunto(*chave)
    # Conjuntos que saíram do portal também ganham uma página, com o histórico guardado até a saída.
    removidos = {chave: h for chave, h in historicos.items() if chave not in por_chave and h.get("versoes")}
    paginas_conjuntos = {**{chave: a["pagina"] for chave, a in por_chave.items()},
                         **{chave: caminho_conjunto(*chave) for chave in removidos}}

    agregados = {linha["portal"]: linha for linha in por_portal}
    series: dict[str, list[tuple[dt.date, float]]] = defaultdict(list)
    for linha in historico:
        if linha.get("indice") is not None:
            series[linha["portal"]].append((linha["data"], linha["indice"]))
    falhas = {pid: info["erro"] for pid, info in resumo.get("portais", {}).items() if "erro" in info}

    portais_painel = []
    for portal in portais:
        dados = agregados.get(portal.id)
        if not dados:
            continue
        portais_painel.append({
            "id": portal.id, "nome": portal.nome, "orgao": portal.orgao, "esfera": portal.esfera, "url": portal.url,
            **dados, "grafico": linha_do_tempo(series.get(portal.id, [])),
            "inicio_historico": min((d for d, _ in series.get(portal.id, [])), default=None),
            "falha": falhas.get(portal.id),
        })
    portais_painel.sort(key=lambda p: (-p["indice"], p["nome"]))
    for posicao, portal in enumerate(portais_painel, start=1):
        portal["posicao"] = posicao

    nomes = {p.id: p.nome for p in portais}
    no_painel = {p["id"] for p in portais_painel}
    avisos_de_falha = [{"id": pid, "nome": nomes.get(pid, pid), "erro": erro, "tem_dados": pid in no_painel}
                       for pid, erro in falhas.items()]
    paginas = {(a["portal"], a["conjunto_id"]): a["url_pagina"] for a in avaliados}
    eventos_painel = sorted(
        ({**e, "portal_nome": nomes.get(e["portal"], e["portal"]),
          "url_pagina": paginas.get((e["portal"], e["conjunto_id"])),
          "pagina": paginas_conjuntos.get((e["portal"], e["conjunto_id"]))} for e in eventos),
        key=lambda e: (e["data"], str(e.get("registrado_em"))), reverse=True,
    )

    momento = agora.astimezone(FUSO)
    contexto = {
        "atualizado_em": momento.strftime("%d/%m/%Y às %H:%M"),
        "data_coleta": momento.date(),
        "totais": _totais(avaliados),
        "portais": portais_painel,
        "eventos": eventos_painel[:60],
        "contagem_eventos": Counter(e["tipo"] for e in eventos_painel),
        "resumo": resumo,
        "falhas": avisos_de_falha,
        "nomes": nomes,
        "maior": max(portais_painel, key=lambda p: p["n_conjuntos"], default=None),
    }

    def escrever(nome: str, modelo: str, **extra) -> None:
        # raiz: o caminho de volta à raiz do painel, para as páginas que ficam em subpastas.
        html = ambiente.get_template(modelo).render(**{"raiz": "", **contexto, **extra}, pagina=nome)
        (pasta / nome).write_text(html, encoding="utf-8")

    mapa = mapa or {"totais": {"n_conjuntos": 0, "n_amostra": 0}, "conjuntos": [], "pontos": [], "linhas": []}
    for conjunto in mapa["conjuntos"]:
        conjunto["pagina"] = paginas_conjuntos.get((conjunto["portal"], conjunto["conjunto_id"]))
    escrever("index.html", "index.html")
    escrever("conjuntos.html", "conjuntos.html")
    escrever("mapa.html", "mapa.html", mapa=mapa,
             portais_mapa=sorted({(c["portal"], c["portal_nome"]) for c in mapa["conjuntos"]}, key=lambda p: p[1]))
    escrever("metodologia.html", "metodologia.html")
    for portal in portais_painel:
        deste = [a for a in avaliados if a["portal"] == portal["id"]]
        organizacoes = sorted((o for o in por_organizacao if o["portal"] == portal["id"]),
                              key=lambda o: (-o["n_conjuntos"], o["organizacao"] or ""))
        atrasados = sorted((a for a in deste if a["situacao"] == "atrasado"),
                           key=lambda a: -(a["dias_sem_atualizacao"] or 0))
        fora = sorted((a for a in deste if a["resultado"] in ("quebrado", "erro_servidor")),
                      key=lambda a: a["titulo"] or "")
        motivos = Counter(a["detalhe"] or "sem detalhe" for a in deste
                          if a["resultado"] in ("quebrado", "erro_servidor", "inconclusivo"))
        escrever(f"portal-{portal['id']}.html", "portal.html", portal=portal, organizacoes=organizacoes,
                 atrasados=atrasados[:30], n_atrasados=len(atrasados), fora_do_ar=fora[:60], n_fora=len(fora),
                 motivos=motivos.most_common(8),
                 eventos_portal=[e for e in eventos_painel if e["portal"] == portal["id"]][:30],
                 periodicidades=Counter(a["periodicidade_rotulo"] for a in deste).most_common(),
                 estrelas=Counter(a["estrelas"] for a in deste))

    # Uma página por conjunto, com o histórico guardado no lakehouse ---------------------------
    portais_por_id = {p.id: p for p in portais}
    amostras_mapa = {(c["portal"], c["conjunto_id"]): c for c in mapa["conjuntos"]}
    rotulos_versionados = [ROTULOS_CAMPOS[c][0].lower() + ROTULOS_CAMPOS[c][1:] for c in CAMPOS_VERSIONADOS_CONJUNTO
                           if c in ROTULOS_CAMPOS]
    vazio = {"versoes": [], "recursos": [], "verificacoes": [], "esquemas": [], "eventos": []}
    for portal_id in {chave[0] for chave in paginas_conjuntos}:
        (pasta / "conjunto" / portal_id).mkdir(parents=True, exist_ok=True)
    for chave, caminho in paginas_conjuntos.items():
        h = historicos.get(chave) or vazio
        avaliado = por_chave.get(chave)
        ultima = max(h["versoes"], key=lambda v: (v["valido_de"] or dt.date.min, bool(v["atual"])), default=None)
        base = avaliado or ultima or {}
        verificacoes = _mais_novos(h["verificacoes"], "verificado_em")
        escrever(caminho, "conjunto.html", raiz="../../", secao="conjuntos.html",
                 portal=portais_por_id.get(chave[0]), portal_no_painel=chave[0] in no_painel,
                 conjunto={"portal": chave[0], "conjunto_id": chave[1], "titulo": base.get("titulo") or "Sem título",
                           "organizacao": base.get("organizacao"), "url_pagina": base.get("url_pagina")},
                 a=avaliado, removido_em=None if avaliado else (ultima or {}).get("valido_ate"),
                 versoes=montar_versoes(h["versoes"]),
                 arquivos=montar_recursos(h["recursos"], (avaliado or {}).get("url_principal")),
                 verificacoes=verificacoes[:VERIFICACOES_NA_PAGINA], n_verificacoes=len(verificacoes),
                 esquemas=montar_esquemas(h["esquemas"]),
                 eventos_conjunto=_mais_novos(h["eventos"], "data", "registrado_em"),
                 amostra=amostras_mapa.get(chave), campos_versionados=rotulos_versionados)

    # Feeds RSS: um com todas as mudanças e um por portal ---------------------------------------
    escrever_feed(pasta / "feed.xml", "Observatório dos Dados Abertos: mudanças nos portais",
                  f"Conjuntos novos e removidos, arquivos que saíram do ar ou voltaram e colunas que mudaram nos "
                  f"{len(portais_painel)} portais públicos de dados abertos acompanhados pelo observatório.",
                  URL_PAINEL, eventos_painel, agora)
    for portal in portais_painel:
        escrever_feed(pasta / f"feed-{portal['id']}.xml", f"Observatório dos Dados Abertos: {portal['nome']}",
                      f"Mudanças nos conjuntos de dados do portal {portal['nome']} ({portal['orgao']}).",
                      f"{URL_PAINEL}portal-{portal['id']}.html",
                      [e for e in eventos_painel if e["portal"] == portal["id"]], agora)

    estaticos = resources.files("observatorio").joinpath("estaticos")
    for arquivo in estaticos.iterdir():
        if arquivo.is_file():
            (pasta / "assets" / arquivo.name).write_bytes(arquivo.read_bytes())
    (pasta / ".nojekyll").write_text("", encoding="utf-8")
    _escrever_dados(pasta / "dados", avaliados, portais_painel, historico, eventos_painel, resumo)
    _escrever_mapa(pasta / "dados", mapa)
