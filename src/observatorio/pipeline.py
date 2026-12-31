"""Uma execução completa: coleta, histórico, verificações, indicadores e painel."""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import requests
from pyiceberg.expressions import EqualTo

from . import ckan, enderecos, indicadores, site
from .config import FUSO, carregar_portais
from .esquema import mudanca_de_colunas
from .lakehouse import Lakehouse
from .normalizacao import converter_pacote, escolher_principal
from .rede import criar_sessao
from .verificacao import classificar_excecao, descrever_status, escolher_alvos, verificar_todos

log = logging.getLogger(__name__)

FORA_DO_AR = ("quebrado", "erro_servidor")
COLUNAS_RECURSO = ("portal", "conjunto_id", "recurso_id", "nome", "formato", "url", "criado_em", "modificado_em",
                   "posicao")


@dataclass
class Opcoes:
    lakehouse: Path
    site: Path | None = None
    portais: list[str] | None = None
    limite_verificacoes: int = 2500
    verificar: bool = True
    tempo_maximo_verificacoes: float = 25 * 60
    trabalhadores: int = 12
    por_servidor: int = 2
    amostrar_enderecos: bool = True
    limite_enderecos: int = 150  # conjuntos amostrados por execução
    tempo_maximo_enderecos: float = 8 * 60
    geolocalizador: enderecos.Geolocalizador | None = None  # os testes trocam o geocodebr por um falso
    # Um portal cuja coleta falhou é tentado de novo uma vez, depois dessa espera: muitas falhas são passageiras.
    espera_nova_tentativa: float = 3 * 60


def _por_conjunto(linhas: list[dict]) -> dict[tuple[str, str], list[dict]]:
    grupos: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for linha in linhas:
        grupos[(linha["portal"], linha["conjunto_id"])].append(linha)
    return grupos


def _mais_recente(linhas: list[dict], coluna: str) -> dict[tuple[str, str], dict]:
    recentes: dict[tuple[str, str], dict] = {}
    for linha in linhas:
        chave = (linha["portal"], linha["conjunto_id"])
        if chave not in recentes or linha[coluna] > recentes[chave][coluna]:
            recentes[chave] = linha
    return recentes


def descrever_falha(erro: Exception) -> str:
    """Explica em português por que a coleta de um portal falhou."""
    if isinstance(erro, requests.HTTPError) and erro.response is not None:
        return f"a API do portal respondeu com erro: {descrever_status(erro.response.status_code)}"
    if isinstance(erro, requests.RequestException):
        return f"a API do portal não respondeu: {classificar_excecao(erro)[1]}"
    return f"erro inesperado na coleta ({type(erro).__name__})"


def executar(opcoes: Opcoes) -> dict:
    inicio = time.monotonic()
    agora = dt.datetime.now(dt.UTC)
    hoje = agora.astimezone(FUSO).date()
    portais = [p for p in carregar_portais() if not opcoes.portais or p.id in opcoes.portais]
    lakehouse = Lakehouse(opcoes.lakehouse)
    sessao = criar_sessao(tentativas=4)  # a coleta insiste mais: sem ela, o portal fica sem dados no dia
    sessao_verificacao = criar_sessao(tentativas=1)  # um servidor lento não pode travar as outras verificações
    resumo: dict = {"inicio": agora.isoformat(), "data": hoje.isoformat(), "portais": {}}

    # 1. Coleta dos metadados -------------------------------------------------------------
    anteriores = Counter(lakehouse.ler("conjuntos", EqualTo("atual", True), ("portal",)).column("portal").to_pylist())
    conjuntos: list[dict] = []
    recursos: list[dict] = []
    pacotes: dict[tuple[str, str], dict] = {}
    coletados: set[str] = set()

    def coletar(portal, tentativa: int) -> bool:
        marca = time.monotonic()
        try:
            lote = ckan.coletar_pacotes(portal, sessao)
        except Exception as erro:  # noqa: BLE001 - um portal fora do ar não pode parar os outros
            log.error("%s: falha na coleta (tentativa %d): %s", portal.id, tentativa, erro)
            resumo["portais"][portal.id] = {"erro": descrever_falha(erro), "tentativas": tentativa}
            return False
        if anteriores[portal.id] and len(lote) < 0.5 * anteriores[portal.id]:
            texto = f"a API devolveu {len(lote)} conjuntos, contra {anteriores[portal.id]} na coleta anterior"
            log.error("%s: %s; a coleta foi descartada (tentativa %d)", portal.id, texto, tentativa)
            resumo["portais"][portal.id] = {"erro": texto, "tentativas": tentativa}
            return False
        for pacote in lote:
            conjunto, seus_recursos = converter_pacote(portal, pacote)
            conjuntos.append(conjunto)
            recursos.extend(seus_recursos)
            pacotes[(portal.id, conjunto["conjunto_id"])] = pacote
        coletados.add(portal.id)
        resumo["portais"][portal.id] = {"conjuntos": len(lote), "segundos_coleta": round(time.monotonic() - marca, 1),
                                        "tentativas": tentativa}
        log.info("%s: %d conjuntos coletados", portal.id, len(lote))
        return True

    falharam = [portal for portal in portais if not coletar(portal, 1)]
    if falharam:
        # Uma API que não respondeu ou recusou o acesso costuma voltar em poucos minutos.
        log.info("nova tentativa em %d s: %s", opcoes.espera_nova_tentativa, ", ".join(p.id for p in falharam))
        time.sleep(opcoes.espera_nova_tentativa)
        for portal in falharam:
            coletar(portal, 2)

    # 2. Histórico (SCD tipo 2) e camada bruta --------------------------------------------
    eventos: list[dict] = []
    titulos = {(c["portal"], c["conjunto_id"]): c["titulo"] for c in conjuntos}
    if coletados:
        mudancas = lakehouse.atualizar_historico("conjuntos", conjuntos, coletados, hoje)
        mudancas_recursos = lakehouse.atualizar_historico("recursos", recursos, coletados, hoje)
        # Camada bruta: o JSON original de cada conjunto novo ou alterado, para reprocessar se uma regra mudar.
        modificados = {(c["portal"], c["conjunto_id"]): c["modificado_em"] for c in conjuntos}
        lakehouse.anexar("bruto_conjuntos", [
            {"portal": chave[0], "conjunto_id": chave[1], "coletado_em": agora, "modificado_em": modificados[chave],
             "json": json.dumps(pacotes[chave], ensure_ascii=False)}
            for chave in mudancas.novos + mudancas.alterados
        ])
        for chave in mudancas.novos:
            if anteriores[chave[0]]:  # no primeiro dia de um portal, tudo é novo: não vira evento
                eventos.append({"data": hoje, "registrado_em": agora, "portal": chave[0], "conjunto_id": chave[1],
                                "titulo": titulos.get(chave), "tipo": "conjunto_novo", "detalhe": None})
        for anterior in mudancas.removidos:
            eventos.append({"data": hoje, "registrado_em": agora, "portal": anterior["portal"],
                            "conjunto_id": anterior["conjunto_id"], "titulo": anterior.get("titulo"),
                            "tipo": "conjunto_removido", "detalhe": None})
        resumo["historico"] = {
            "conjuntos_novos": len(mudancas.novos), "conjuntos_alterados": len(mudancas.alterados),
            "conjuntos_removidos": len(mudancas.removidos), "recursos_novos": len(mudancas_recursos.novos),
            "recursos_alterados": len(mudancas_recursos.alterados),
            "recursos_removidos": len(mudancas_recursos.removidos),
        }

    # 3. Estado atual de todos os portais (inclusive os que falharam hoje) -----------------
    atuais, principais = _estado_atual(lakehouse, portais)
    for conjunto in atuais:
        titulos.setdefault((conjunto["portal"], conjunto["conjunto_id"]), conjunto["titulo"])

    # 4. Verificações ------------------------------------------------------------------------
    ultimas = _ultimas_verificacoes(lakehouse, agora)
    if opcoes.verificar:
        historico_verificacoes = {
            chave: (indicadores.dia_local(linha["verificado_em"]), linha["url"]) for chave, linha in ultimas.items()
        }
        alvos = escolher_alvos(atuais, principais, historico_verificacoes, hoje, opcoes.limite_verificacoes)
        log.info("verificando %d arquivos", len(alvos))
        marca = time.monotonic()
        resultados = verificar_todos(alvos, sessao_verificacao, trabalhadores=opcoes.trabalhadores,
                                     por_servidor=opcoes.por_servidor,
                                     tempo_maximo=opcoes.tempo_maximo_verificacoes)
        lakehouse.anexar("verificacoes", [r.como_linha() for r in resultados])
        esquemas_anteriores = _mais_recente(lakehouse.ler("esquemas").to_pylist(), "verificado_em")
        novos_esquemas = []
        for resultado in resultados:
            chave = (resultado.portal, resultado.conjunto_id)
            anterior = ultimas.get(chave)
            if anterior and anterior["resultado"] == "ok" and resultado.resultado in FORA_DO_AR:
                eventos.append({"data": hoje, "registrado_em": agora, "portal": chave[0], "conjunto_id": chave[1],
                                "titulo": titulos.get(chave), "tipo": "arquivo_fora_do_ar",
                                "detalhe": resultado.detalhe})
            elif anterior and anterior["resultado"] in FORA_DO_AR and resultado.resultado == "ok":
                eventos.append({"data": hoje, "registrado_em": agora, "portal": chave[0], "conjunto_id": chave[1],
                                "titulo": titulos.get(chave), "tipo": "arquivo_voltou", "detalhe": None})
            if resultado.esquema:
                esquema_anterior = esquemas_anteriores.get(chave)
                if esquema_anterior is None or esquema_anterior["assinatura"] != resultado.esquema.assinatura:
                    novos_esquemas.append({
                        "portal": chave[0], "conjunto_id": chave[1], "recurso_id": resultado.recurso_id,
                        "verificado_em": resultado.verificado_em, "tipo": resultado.esquema.tipo,
                        "membro": resultado.esquema.membro, "assinatura": resultado.esquema.assinatura,
                        "colunas": resultado.esquema.colunas, "n_colunas": len(resultado.esquema.colunas),
                    })
                    mudanca = None if esquema_anterior is None else mudanca_de_colunas(
                        esquema_anterior.get("tipo"), esquema_anterior["colunas"] or [], resultado.esquema.tipo,
                        resultado.esquema.colunas)
                    if mudanca:  # um arquivo que só passou de Parquet para CSV não vira evento
                        eventos.append({
                            "data": hoje, "registrado_em": agora, "portal": chave[0], "conjunto_id": chave[1],
                            "titulo": titulos.get(chave), "tipo": "colunas_mudaram", "detalhe": mudanca,
                        })
            ultimas[chave] = resultado.como_linha()
        lakehouse.anexar("esquemas", novos_esquemas)
        contagem = Counter(r.resultado for r in resultados)
        resumo["verificacoes"] = {"total": len(resultados), "por_resultado": dict(contagem),
                                  "segundos": round(time.monotonic() - marca, 1)}
        log.info("verificações concluídas: %s", dict(contagem))
    lakehouse.anexar("eventos", eventos)

    # 5. Endereços: amostra, geolocalização no CNEFE e comparação com as coordenadas publicadas --
    if opcoes.amostrar_enderecos:
        try:
            resumo["enderecos"] = _atualizar_enderecos(lakehouse, portais, atuais, principais, ultimas, hoje,
                                                       sessao_verificacao, opcoes)
        except Exception as erro:  # noqa: BLE001 - o mapa não pode derrubar a execução do dia
            log.exception("endereços: a etapa falhou; o mapa continua com as amostras anteriores")
            resumo["enderecos"] = {"erro": f"{type(erro).__name__}: {str(erro)[:300]}"}

    # 6. Indicadores (camada ouro) ----------------------------------------------------------
    avaliados, por_portal, por_organizacao = _indicadores(atuais, principais, ultimas, hoje)
    campos_diarios = ("n_conjuntos", "n_recursos", "pct_atualizado", "pct_em_dia", "pct_no_ar", "pct_aberto",
                      "pct_documentado", "indice", "n_verificados_7d", "n_fora_do_ar", "n_atrasados",
                      "n_inconclusivos")
    lakehouse.substituir_dia("indicadores_diarios", hoje,
                             [{"data": hoje, "portal": p["portal"], **{c: p[c] for c in campos_diarios}}
                              for p in por_portal])

    # 7. Manutenção do lakehouse -----------------------------------------------------------
    resumo["arquivos_removidos_na_manutencao"] = sum(lakehouse.manutencao().values())

    # 8. Painel -------------------------------------------------------------------------------
    resumo["segundos"] = round(time.monotonic() - inicio, 1)
    resumo["fim"] = dt.datetime.now(dt.UTC).isoformat()
    (lakehouse.pasta / "ultima_execucao.json").write_text(json.dumps(resumo, ensure_ascii=False, indent=2,
                                                                     default=str), encoding="utf-8")
    if opcoes.site:
        _publicar(lakehouse, portais, avaliados, por_portal, por_organizacao, hoje, agora, resumo, Path(opcoes.site))
    return resumo


def _estado_atual(lakehouse: Lakehouse, portais) -> tuple[list[dict], dict[tuple[str, str], dict]]:
    """Versão atual de cada conjunto e o arquivo principal de cada um."""
    ids = {p.id for p in portais}
    atuais = [c for c in lakehouse.ler("conjuntos", EqualTo("atual", True)).to_pylist() if c["portal"] in ids]
    recursos_atuais = lakehouse.ler("recursos", EqualTo("atual", True), COLUNAS_RECURSO).to_pylist()
    principais = {}
    for chave, lista in _por_conjunto(recursos_atuais).items():
        escolhido = escolher_principal(lista)
        if escolhido:
            principais[chave] = escolhido
    return atuais, principais


def _ultimas_verificacoes(lakehouse: Lakehouse, agora: dt.datetime) -> dict[tuple[str, str], dict]:
    verificacoes = lakehouse.ler_desde("verificacoes", "verificado_em", agora - dt.timedelta(days=60)).to_pylist()
    return _mais_recente(verificacoes, "verificado_em")


def _atualizar_enderecos(lakehouse: Lakehouse, portais, atuais, principais, ultimas, hoje: dt.date,
                         sessao: requests.Session, opcoes: Opcoes) -> dict:
    """Escolhe os conjuntos do dia, faz as amostras, procura os endereços no CNEFE e grava o resultado."""
    marca = time.monotonic()
    esquemas = _mais_recente(lakehouse.ler("esquemas").to_pylist(), "verificado_em")
    anteriores = _mais_recente(lakehouse.ler("amostras_enderecos", colunas=(
        "portal", "conjunto_id", "url", "amostrado_em", "resultado", "versao_regras")).to_pylist(), "amostrado_em")
    candidatos = enderecos.escolher_candidatos(atuais, principais, esquemas, ultimas, anteriores, portais, hoje,
                                               opcoes.limite_enderecos)
    if not candidatos:
        log.info("endereços: nenhum conjunto precisa de amostra hoje")
        return {"conjuntos": 0}
    log.info("endereços: lendo o começo do arquivo de %d conjuntos", len(candidatos))
    amostras = enderecos.amostrar_todos(candidatos, sessao, por_servidor=opcoes.por_servidor,
                                        tempo_maximo=opcoes.tempo_maximo_enderecos)
    lista = [endereco for amostra in amostras for endereco in amostra.enderecos]
    segundos_leitura = round(time.monotonic() - marca, 1)
    resultados: dict[int, dict] = {}
    if lista:
        log.info("endereços: procurando %d endereços no CNEFE", len(lista))
        resultados = (opcoes.geolocalizador or enderecos.geolocalizar_com_geocodebr)(lista)
    linhas_amostras, linhas_enderecos = enderecos.montar_linhas(amostras, resultados)
    # Primeiro os endereços: uma amostra só aparece no mapa se os endereços dela estiverem gravados.
    lakehouse.anexar("enderecos", linhas_enderecos)
    lakehouse.anexar("amostras_enderecos", linhas_amostras)
    por_precisao = Counter(linha["precisao"] or "nao_encontrado" for linha in linhas_enderecos)
    log.info("endereços: %d amostras, %s", len(amostras), dict(por_precisao))
    return {
        "conjuntos": len(amostras), "por_resultado": dict(Counter(a.resultado for a in amostras)),
        "enderecos": len(linhas_enderecos), "por_precisao": dict(por_precisao),
        "segundos_leitura": segundos_leitura, "segundos": round(time.monotonic() - marca, 1),
    }


def _mapa(lakehouse: Lakehouse, portais, avaliados: list[dict]) -> dict:
    """Dados do mapa: a amostra mais recente de cada conjunto, com os endereços dela.

    Uma amostra antiga de um conjunto que hoje é classificado como dados de pessoas não aparece.
    """
    nomes = {p.id: p.nome for p in portais}
    titulos = {(a["portal"], a["conjunto_id"]): a["titulo"] for a in avaliados}
    esquemas = _mais_recente(lakehouse.ler("esquemas").to_pylist(), "verificado_em")
    amostras = []
    for amostra in lakehouse.ler("amostras_enderecos").to_pylist():
        chave = (amostra["portal"], amostra["conjunto_id"])
        colunas = (esquemas.get(chave) or {}).get("colunas")
        if amostra["resultado"] == "ok" and not enderecos.dados_de_pessoas(titulos.get(chave), colunas):
            amostras.append(amostra)
    if not amostras:
        return enderecos.resumir_mapa([], [], avaliados, nomes)
    desde = min(a["amostrado_em"] for a in _mais_recente(amostras, "amostrado_em").values())
    linhas = lakehouse.ler_desde("enderecos", "amostrado_em", desde).to_pylist()
    return enderecos.resumir_mapa(amostras, linhas, avaliados, nomes)


def _indicadores(atuais, principais, ultimas, hoje):
    avaliados = [
        indicadores.avaliar_conjunto(c, principais.get((c["portal"], c["conjunto_id"])),
                                     ultimas.get((c["portal"], c["conjunto_id"])), hoje)
        for c in atuais
    ]
    por_portal, por_organizacao = indicadores.agregar(avaliados)
    return avaliados, por_portal, por_organizacao


COLUNAS_HISTORICO_RECURSO = ("portal", "conjunto_id", "recurso_id", "nome", "formato", "url", "criado_em",
                             "modificado_em", "valido_de", "valido_ate", "atual")
COLUNAS_HISTORICO_VERIFICACAO = ("portal", "conjunto_id", "url", "verificado_em", "metodo", "resultado",
                                 "status_http", "detalhe", "tempo_ms", "tamanho_bytes", "modificado_http")
DIAS_DE_VERIFICACOES_NA_PAGINA = 60


def _historicos(lakehouse: Lakehouse, portais, agora: dt.datetime) -> dict[tuple[str, str], dict]:
    """O histórico de cada conjunto guardado no lakehouse, para a página dele no painel.

    Versões do conjunto e dos arquivos (SCD tipo 2), verificações dos últimos 60 dias, colunas e eventos.
    """
    ids = {p.id for p in portais}
    historicos: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"versoes": [], "recursos": [], "verificacoes": [], "esquemas": [], "eventos": []})
    leituras = (
        ("versoes", lakehouse.ler("conjuntos")),
        ("recursos", lakehouse.ler("recursos", colunas=COLUNAS_HISTORICO_RECURSO)),
        ("verificacoes", lakehouse.ler_desde("verificacoes", "verificado_em",
                                             agora - dt.timedelta(days=DIAS_DE_VERIFICACOES_NA_PAGINA),
                                             COLUNAS_HISTORICO_VERIFICACAO)),
        ("esquemas", lakehouse.ler("esquemas")),
        ("eventos", lakehouse.ler("eventos")),
    )
    for nome, tabela in leituras:
        for linha in tabela.to_pylist():
            if linha["portal"] in ids:
                historicos[(linha["portal"], linha["conjunto_id"])][nome].append(linha)
    return dict(historicos)


def _publicar(lakehouse, portais, avaliados, por_portal, por_organizacao, hoje, agora, resumo, pasta: Path) -> None:
    historico = lakehouse.ler("indicadores_diarios").to_pylist()
    eventos_recentes = lakehouse.ler_desde("eventos", "data", hoje - dt.timedelta(days=30)).to_pylist()
    site.gerar(pasta, portais, avaliados, por_portal, por_organizacao, historico, eventos_recentes, resumo, agora,
               mapa=_mapa(lakehouse, portais, avaliados), historicos=_historicos(lakehouse, portais, agora))


def regerar_painel(pasta_lakehouse: Path, pasta_site: Path) -> None:
    """Gera o painel de novo a partir do lakehouse, sem coletar nada (útil para mudar só o visual)."""
    lakehouse = Lakehouse(pasta_lakehouse)
    arquivo = lakehouse.pasta / "ultima_execucao.json"
    resumo = json.loads(arquivo.read_text(encoding="utf-8")) if arquivo.exists() else {"portais": {}}
    agora = dt.datetime.fromisoformat(resumo["inicio"]) if resumo.get("inicio") else dt.datetime.now(dt.UTC)
    hoje = agora.astimezone(FUSO).date()
    portais = carregar_portais()
    atuais, principais = _estado_atual(lakehouse, portais)
    avaliados, por_portal, por_organizacao = _indicadores(atuais, principais, _ultimas_verificacoes(lakehouse, agora),
                                                          hoje)
    _publicar(lakehouse, portais, avaliados, por_portal, por_organizacao, hoje, agora, resumo, pasta_site)
