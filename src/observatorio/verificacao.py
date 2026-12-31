"""Verifica se o arquivo principal de cada conjunto está no ar e, quando dá, lê as colunas dele."""

from __future__ import annotations

import datetime as dt
import email.utils
import logging
import random
import re
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import pyarrow as pa
import requests

from .esquema import Esquema, ler_esquema, parece_html, tipo_de_esquema
from .rede import ArquivoRemoto, LimiteDeLeitura, LimitePorServidor, Robots, SemLeituraParcial, servidor

log = logging.getLogger(__name__)

URL_SGS = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{codigo}/dados/ultimos/1?formato=json"
TIMEOUT = (10, 30)

RESULTADOS = ("ok", "quebrado", "erro_servidor", "inconclusivo", "nao_verificado")


@dataclass
class Alvo:
    portal: str
    conjunto_id: str
    recurso_id: str | None
    url: str | None
    formato: str | None
    codigo_sgs: str | None = None


@dataclass
class Resultado:
    portal: str
    conjunto_id: str
    recurso_id: str | None
    url: str | None
    verificado_em: dt.datetime
    metodo: str
    resultado: str
    url_final: str | None = None
    status_http: int | None = None
    detalhe: str | None = None
    tempo_ms: int | None = None
    tipo_conteudo: str | None = None
    tamanho_bytes: int | None = None
    modificado_http: dt.datetime | None = None
    aceita_range: bool | None = None
    esquema: Esquema | None = field(default=None, repr=False)
    detalhe_esquema: str | None = None
    ultimo_dado: dt.date | None = None

    def como_linha(self) -> dict:
        return {
            "portal": self.portal,
            "conjunto_id": self.conjunto_id,
            "recurso_id": self.recurso_id,
            "url": self.url,
            "url_final": self.url_final,
            "verificado_em": self.verificado_em,
            "metodo": self.metodo,
            "resultado": self.resultado,
            "status_http": self.status_http,
            "detalhe": self.detalhe,
            "tempo_ms": self.tempo_ms,
            "tipo_conteudo": self.tipo_conteudo,
            "tamanho_bytes": self.tamanho_bytes,
            "modificado_http": self.modificado_http,
            "aceita_range": self.aceita_range,
            "esquema_tipo": self.esquema.tipo if self.esquema else None,
            "esquema_assinatura": self.esquema.assinatura if self.esquema else None,
            "n_colunas": len(self.esquema.colunas) if self.esquema else None,
            "detalhe_esquema": self.detalhe_esquema,
            "ultimo_dado": self.ultimo_dado,
        }


# ---------------------------------------------------------------------------
# Classificação
# ---------------------------------------------------------------------------


def classificar_status(status: int) -> str:
    if 200 <= status < 400:
        return "ok"
    if status in (404, 410):
        return "quebrado"
    if status >= 500:
        return "erro_servidor"
    return "inconclusivo"  # 401, 403, 429...: acesso negado ou limitado, não dá para concluir


def descrever_status(status: int) -> str:
    textos = {
        401: "o servidor pede autenticação",
        403: "o servidor recusou o acesso",
        404: "arquivo não encontrado (404)",
        410: "arquivo removido (410)",
        429: "o servidor limitou o número de acessos",
    }
    if status in textos:
        return textos[status]
    if status >= 500:
        return f"erro no servidor ({status})"
    return f"o servidor respondeu {status}"


def classificar_excecao(erro: Exception) -> tuple[str, str]:
    texto = str(erro)
    if isinstance(erro, (requests.exceptions.InvalidURL, requests.exceptions.MissingSchema,
                         requests.exceptions.InvalidSchema)):
        return "quebrado", "endereço inválido"
    if isinstance(erro, requests.exceptions.TooManyRedirects):
        # Pode ser um site que exige cookies ou JavaScript, e não um link quebrado.
        return "inconclusivo", "redirecionamentos em excesso"
    if isinstance(erro, requests.exceptions.SSLError):
        return "inconclusivo", "certificado HTTPS não validado"
    if isinstance(erro, requests.exceptions.Timeout):
        return "inconclusivo", "o servidor não respondeu a tempo"
    if isinstance(erro, requests.exceptions.ConnectionError):
        if re.search(r"NameResolution|getaddrinfo|Name or service not known|nodename nor servname|No address",
                     texto, re.IGNORECASE):
            return "quebrado", "o endereço do servidor não existe (DNS)"
        return "inconclusivo", "conexão recusada ou interrompida"
    return "inconclusivo", f"erro inesperado: {type(erro).__name__}"


def ler_data_http(valor: str | None) -> dt.datetime | None:
    if not valor:
        return None
    try:
        data = email.utils.parsedate_to_datetime(valor)
    except (TypeError, ValueError):
        return None
    if data.tzinfo is None:
        data = data.replace(tzinfo=dt.UTC)
    data = data.astimezone(dt.UTC)
    agora = dt.datetime.now(dt.UTC)
    return None if data > agora + dt.timedelta(days=1) else data


def _tamanho(cabecalhos: dict[str, str]) -> int | None:
    faixa = cabecalhos.get("content-range")
    if faixa and "/" in faixa and faixa.rsplit("/", 1)[1].strip().isdigit():
        return int(faixa.rsplit("/", 1)[1])
    valor = cabecalhos.get("content-length")
    return int(valor) if valor and valor.isdigit() else None


# ---------------------------------------------------------------------------
# Verificação de um alvo
# ---------------------------------------------------------------------------


def _verificar_sgs(alvo: Alvo, sessao: requests.Session, agora: dt.datetime) -> Resultado:
    """Séries do SGS (Banco Central): pede só o último valor, que também mostra a data do dado mais novo."""
    url = URL_SGS.format(codigo=alvo.codigo_sgs)
    inicio = time.monotonic()
    resposta = sessao.get(url, timeout=TIMEOUT, headers={"Accept": "application/json"})
    resultado = Resultado(
        alvo.portal, alvo.conjunto_id, alvo.recurso_id, alvo.url, agora, "SGS",
        classificar_status(resposta.status_code),
        url_final=url, status_http=resposta.status_code, tempo_ms=int((time.monotonic() - inicio) * 1000),
        tipo_conteudo=resposta.headers.get("Content-Type"),
    )
    if resultado.resultado != "ok":
        resultado.detalhe = descrever_status(resposta.status_code)
        return resultado
    try:
        valores = resposta.json()
        texto = valores[-1]["data"] if valores else None
        resultado.ultimo_dado = dt.datetime.strptime(texto, "%d/%m/%Y").date() if texto else None
        if resultado.ultimo_dado is None:
            resultado.resultado, resultado.detalhe = "quebrado", "a série não tem valores"
    except (ValueError, KeyError, TypeError, IndexError):
        resultado.resultado, resultado.detalhe = "inconclusivo", "a API respondeu num formato inesperado"
    return resultado


def _verificar_arquivo(alvo: Alvo, sessao: requests.Session, agora: dt.datetime, tipo: str) -> Resultado:
    """Arquivos com colunas: um pedido do primeiro trecho confirma que está no ar e permite ler o esquema."""
    arquivo, info = ArquivoRemoto.abrir(sessao, alvo.url, timeout=TIMEOUT)
    resultado = Resultado(
        alvo.portal, alvo.conjunto_id, alvo.recurso_id, alvo.url, agora, "RANGE", classificar_status(info.status),
        url_final=info.url_final, status_http=info.status, tempo_ms=info.tempo_ms,
        tipo_conteudo=info.cabecalhos.get("content-type"), tamanho_bytes=_tamanho(info.cabecalhos),
        modificado_http=ler_data_http(info.cabecalhos.get("last-modified")),
        aceita_range=info.status == 206,
    )
    if arquivo is None:
        resultado.detalhe = descrever_status(info.status)
        return resultado
    if "html" in (resultado.tipo_conteudo or "").lower() and parece_html(arquivo.primeiros_bytes):
        resultado.resultado = "quebrado"
        resultado.detalhe = "o endereço devolve uma página HTML no lugar do arquivo"
        return resultado
    try:
        resultado.esquema = ler_esquema(arquivo, tipo)
    except (SemLeituraParcial, LimiteDeLeitura) as erro:
        resultado.detalhe_esquema = str(erro)
    except (zipfile.BadZipFile, pa.ArrowException, OSError, ValueError, UnicodeError, EOFError) as erro:
        resultado.detalhe_esquema = f"não foi possível ler as colunas: {str(erro)[:150]}"
    except requests.RequestException as erro:
        resultado.detalhe_esquema = f"falha de rede ao ler as colunas: {type(erro).__name__}"
    return resultado


def _verificar_generico(alvo: Alvo, sessao: requests.Session, agora: dt.datetime) -> Resultado:
    """Demais endereços: HEAD e, se o servidor não aceitar HEAD, um GET do primeiro byte."""
    inicio = time.monotonic()
    metodo = "HEAD"
    resposta = None
    try:
        resposta = sessao.head(alvo.url, timeout=TIMEOUT, allow_redirects=True)
    except requests.RequestException:
        resposta = None
    if resposta is None or resposta.status_code in (400, 403, 405, 406, 501) or resposta.status_code >= 500:
        metodo = "GET"
        resposta = sessao.get(alvo.url, timeout=TIMEOUT, stream=True, allow_redirects=True,
                              headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"})
        resposta.close()
    cabecalhos = {k.lower(): v for k, v in resposta.headers.items()}
    resultado = Resultado(
        alvo.portal, alvo.conjunto_id, alvo.recurso_id, alvo.url, agora, metodo,
        classificar_status(resposta.status_code),
        url_final=resposta.url, status_http=resposta.status_code, tempo_ms=int((time.monotonic() - inicio) * 1000),
        tipo_conteudo=cabecalhos.get("content-type"), tamanho_bytes=_tamanho(cabecalhos),
        modificado_http=ler_data_http(cabecalhos.get("last-modified")),
    )
    if resultado.resultado != "ok":
        resultado.detalhe = descrever_status(resposta.status_code)
    return resultado


def verificar(alvo: Alvo, sessao: requests.Session, robots: Robots | None = None,
              agora: dt.datetime | None = None) -> Resultado:
    agora = agora or dt.datetime.now(dt.UTC)
    if alvo.codigo_sgs:
        try:
            return _verificar_sgs(alvo, sessao, agora)
        except requests.RequestException as erro:
            resultado, detalhe = classificar_excecao(erro)
            return Resultado(alvo.portal, alvo.conjunto_id, alvo.recurso_id, alvo.url, agora, "SGS", resultado,
                             detalhe=detalhe)
    if not alvo.url or not alvo.url.lower().startswith(("http://", "https://")):
        return Resultado(alvo.portal, alvo.conjunto_id, alvo.recurso_id, alvo.url, agora, "-", "quebrado",
                         detalhe="o conjunto não tem nenhum arquivo com endereço válido")
    if robots is not None and not robots.permite(alvo.url):
        return Resultado(alvo.portal, alvo.conjunto_id, alvo.recurso_id, alvo.url, agora, "-", "nao_verificado",
                         detalhe="o robots.txt do servidor não permite o acesso")
    tipo = tipo_de_esquema(alvo.url, alvo.formato)
    try:
        if tipo:
            return _verificar_arquivo(alvo, sessao, agora, tipo)
        return _verificar_generico(alvo, sessao, agora)
    except requests.RequestException as erro:
        resultado, detalhe = classificar_excecao(erro)
        return Resultado(alvo.portal, alvo.conjunto_id, alvo.recurso_id, alvo.url, agora,
                         "RANGE" if tipo else "HEAD", resultado, detalhe=detalhe)


def verificar_todos(
    alvos: list[Alvo],
    sessao: requests.Session,
    trabalhadores: int = 12,
    por_servidor: int = 2,
    intervalo: float = 0.25,
    tempo_maximo: float = 25 * 60,
    respeitar_robots: bool = True,
) -> list[Resultado]:
    """Verifica os alvos em paralelo, sem passar de `por_servidor` acessos simultâneos a cada servidor."""
    if not alvos:
        return []
    limites = LimitePorServidor(por_servidor, intervalo)
    robots = Robots(sessao) if respeitar_robots else None
    prazo = time.monotonic() + tempo_maximo
    agora = dt.datetime.now(dt.UTC)

    # Intercala os servidores, para não concentrar os pedidos num só.
    por_host: dict[str, list[Alvo]] = defaultdict(list)
    for alvo in alvos:
        por_host[servidor(alvo.url) if alvo.url and not alvo.codigo_sgs else "sgs"].append(alvo)
    fila: list[Alvo] = []
    grupos = list(por_host.values())
    while any(grupos):
        for grupo in grupos:
            if grupo:
                fila.append(grupo.pop(0))

    def tarefa(alvo: Alvo) -> Resultado | None:
        if time.monotonic() > prazo:
            return None
        chave = URL_SGS if alvo.codigo_sgs else (alvo.url or "sem-url")
        with limites.usar(chave):
            return verificar(alvo, sessao, robots, agora)

    resultados: list[Resultado] = []
    with ThreadPoolExecutor(max_workers=trabalhadores) as executor:
        futuros = [executor.submit(tarefa, alvo) for alvo in fila]
        for numero, futuro in enumerate(as_completed(futuros), start=1):
            resultado = futuro.result()
            if resultado is not None:
                resultados.append(resultado)
            if numero % 250 == 0:
                log.info("verificações: %d de %d", numero, len(fila))
    nao_feitas = len(fila) - len(resultados)
    if nao_feitas:
        log.warning("%d verificações ficaram para a próxima execução (tempo máximo atingido)", nao_feitas)
    return resultados


# ---------------------------------------------------------------------------
# Escolha do que verificar hoje
# ---------------------------------------------------------------------------


def intervalo_de_verificacao(periodicidade_dias: int | None) -> int:
    """Conjuntos atualizados todo dia são conferidos todo dia; os demais, pelo menos uma vez por semana."""
    if not periodicidade_dias:
        return 7
    return max(1, min(7, periodicidade_dias))


def escolher_alvos(
    conjuntos: list[dict],
    principais: dict[tuple[str, str], dict],
    ultimas: dict[tuple[str, str], tuple[dt.date, str | None]],
    hoje: dt.date,
    limite: int,
    semente: int | None = None,
) -> list[Alvo]:
    """Monta a lista do dia: primeiro o que nunca foi verificado ou mudou de endereço, depois o mais atrasado."""
    candidatos: list[tuple[tuple, Alvo]] = []
    sorteio = random.Random(semente if semente is not None else hoje.toordinal())
    for conjunto in conjuntos:
        chave = (conjunto["portal"], conjunto["conjunto_id"])
        principal = principais.get(chave)
        alvo = Alvo(
            portal=conjunto["portal"],
            conjunto_id=conjunto["conjunto_id"],
            recurso_id=principal["recurso_id"] if principal else None,
            url=principal["url"] if principal else None,
            formato=principal["formato"] if principal else None,
            codigo_sgs=conjunto.get("codigo_sgs"),
        )
        ultima = ultimas.get(chave)
        if ultima is None or (not alvo.codigo_sgs and ultima[1] != alvo.url):
            prioridade = (0, 0)
        else:
            atraso = (hoje - ultima[0]).days - intervalo_de_verificacao(conjunto.get("periodicidade_dias"))
            if atraso < 0:
                continue
            prioridade = (1, -atraso)
        candidatos.append(((*prioridade, sorteio.random()), alvo))
    candidatos.sort(key=lambda item: item[0])
    return [alvo for _, alvo in candidatos[:limite]]
