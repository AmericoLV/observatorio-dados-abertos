"""Gera o painel estático (HTML, CSS, JavaScript e arquivos de dados) publicado no GitHub Pages."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import shutil
from collections import Counter, defaultdict
from importlib import resources
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from jinja2 import Environment, PackageLoader, select_autoescape

from . import __version__
from .config import FUSO, URL_PAINEL, URL_PROJETO, Portal
from .enderecos import PRECISOES
from .indicadores import FONTES, RESULTADOS, SITUACOES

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


def _ambiente() -> Environment:
    ambiente = Environment(loader=PackageLoader("observatorio", "templates"),
                           autoescape=select_autoescape(["html"]), trim_blocks=True, lstrip_blocks=True)
    ambiente.filters.update(numero=numero, porcentagem=porcentagem, data_br=data_br, nivel=nivel, dias=dias,
                            metros=metros)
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
    compacto = {"campos": CAMPOS_PUBLICOS, "linhas": [_publico(a) for a in avaliados]}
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


def _escrever_mapa(pasta: Path, mapa: dict) -> None:
    """Os pontos do mapa (JSON compacto) e os endereços da amostra em CSV e Parquet."""
    pasta.mkdir(parents=True, exist_ok=True)
    campos_conjunto = ["portal", "portal_nome", "conjunto_id", "titulo", "url_pagina"]
    compacto = {
        "precisoes": list(PRECISOES),
        "conjuntos": [[c[campo] for campo in campos_conjunto] for c in mapa["conjuntos"]],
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
          agora: dt.datetime, mapa: dict | None = None) -> None:
    pasta = Path(pasta)
    if pasta.exists():
        shutil.rmtree(pasta)
    (pasta / "assets").mkdir(parents=True)
    ambiente = _ambiente()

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
          "url_pagina": paginas.get((e["portal"], e["conjunto_id"]))} for e in eventos),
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
        html = ambiente.get_template(modelo).render(**contexto, **extra, pagina=nome)
        (pasta / nome).write_text(html, encoding="utf-8")

    mapa = mapa or {"totais": {"n_conjuntos": 0, "n_amostra": 0}, "conjuntos": [], "pontos": [], "linhas": []}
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

    estaticos = resources.files("observatorio").joinpath("estaticos")
    for arquivo in estaticos.iterdir():
        if arquivo.is_file():
            (pasta / "assets" / arquivo.name).write_bytes(arquivo.read_bytes())
    (pasta / ".nojekyll").write_text("", encoding="utf-8")
    _escrever_dados(pasta / "dados", avaliados, portais_painel, historico, eventos_painel, resumo)
    _escrever_mapa(pasta / "dados", mapa)
