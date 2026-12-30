"""Acesso à rede com educação: limite por servidor, respeito ao robots.txt e leitura parcial de arquivos."""

from __future__ import annotations

import io
import re
import threading
import time
import urllib.robotparser
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import USER_AGENT


def criar_sessao(tentativas: int = 3, conexoes: int = 32) -> requests.Session:
    """Sessão HTTP com identificação do projeto e novas tentativas em falhas temporárias."""
    sessao = requests.Session()
    sessao.headers["User-Agent"] = USER_AGENT
    politica = Retry(
        total=tentativas,
        connect=tentativas,
        read=1,
        status=tentativas,
        backoff_factor=1.5,
        status_forcelist=(429, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adaptador = HTTPAdapter(max_retries=politica, pool_connections=conexoes, pool_maxsize=conexoes)
    sessao.mount("https://", adaptador)
    sessao.mount("http://", adaptador)
    return sessao


def servidor(url: str) -> str:
    partes = urlparse(url)
    return f"{partes.scheme}://{partes.netloc}".lower()


class LimitePorServidor:
    """No máximo `simultaneas` requisições por servidor, com um intervalo mínimo entre elas."""

    def __init__(self, simultaneas: int = 2, intervalo: float = 0.25):
        self._simultaneas = simultaneas
        self._intervalo = intervalo
        self._semaforos: dict[str, threading.Semaphore] = {}
        self._ultima: dict[str, float] = defaultdict(float)
        self._trava = threading.Lock()

    def _semaforo(self, chave: str) -> threading.Semaphore:
        with self._trava:
            if chave not in self._semaforos:
                self._semaforos[chave] = threading.Semaphore(self._simultaneas)
            return self._semaforos[chave]

    @contextmanager
    def usar(self, url: str):
        chave = servidor(url)
        with self._semaforo(chave):
            with self._trava:
                espera = self._ultima[chave] + self._intervalo - time.monotonic()
                self._ultima[chave] = max(time.monotonic(), self._ultima[chave] + self._intervalo)
            if espera > 0:
                time.sleep(espera)
            yield


class Robots:
    """Consulta o robots.txt de cada servidor uma vez e guarda a resposta."""

    def __init__(self, sessao: requests.Session):
        self._sessao = sessao
        self._regras: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._trava = threading.Lock()

    def permite(self, url: str) -> bool:
        chave = servidor(url)
        with self._trava:
            if chave not in self._regras:
                self._regras[chave] = self._baixar(chave)
            regras = self._regras[chave]
        return True if regras is None else regras.can_fetch(USER_AGENT, url)

    def _baixar(self, chave: str) -> urllib.robotparser.RobotFileParser | None:
        try:
            resposta = self._sessao.get(f"{chave}/robots.txt", timeout=(5, 10))
        except requests.RequestException:
            return None
        tipo = resposta.headers.get("Content-Type", "")
        if resposta.status_code != 200 or "html" in tipo.lower():
            return None
        regras = urllib.robotparser.RobotFileParser()
        regras.parse(resposta.text.splitlines())
        return regras


# ---------------------------------------------------------------------------
# Leitura parcial de arquivos remotos
# ---------------------------------------------------------------------------


class SemLeituraParcial(Exception):
    """O servidor não aceita pedidos de um trecho do arquivo (cabeçalho Range)."""


class LimiteDeLeitura(Exception):
    """A leitura precisaria baixar mais bytes do que o limite permitido."""


@dataclass
class RespostaInicial:
    status: int
    url_final: str
    cabecalhos: dict[str, str]
    tempo_ms: int


def _total_do_content_range(valor: str | None) -> int | None:
    if not valor:
        return None
    encontrado = re.search(r"/(\d+)\s*$", valor)
    return int(encontrado.group(1)) if encontrado else None


class ArquivoRemoto(io.RawIOBase):
    """Arquivo remoto que baixa só os trechos lidos, em blocos, com pedidos HTTP Range.

    Serve para ler o cabeçalho de um CSV, o rodapé de um Parquet (onde fica o esquema) e o
    índice de um ZIP sem baixar o arquivo inteiro.
    """

    def __init__(
        self,
        sessao: requests.Session,
        url: str,
        tamanho: int | None,
        primeiro_bloco: bytes,
        aceita_range: bool,
        bloco: int,
        limite: int,
        timeout: tuple[float, float],
    ):
        super().__init__()
        self._sessao = sessao
        self.url = url
        self.tamanho = tamanho
        self.aceita_range = aceita_range
        self._bloco = bloco
        self._limite = limite
        self._timeout = timeout
        self._blocos: dict[int, bytes] = {0: primeiro_bloco}
        self.baixados = len(primeiro_bloco)
        self._pos = 0

    @classmethod
    def abrir(
        cls,
        sessao: requests.Session,
        url: str,
        bloco: int = 256 * 1024,
        limite: int = 8 * 1024 * 1024,
        timeout: tuple[float, float] = (10, 30),
    ) -> tuple[ArquivoRemoto | None, RespostaInicial]:
        """Pede o primeiro bloco do arquivo. Devolve o arquivo (ou None, se o status não for 2xx) e a resposta."""
        inicio = time.monotonic()
        resposta = sessao.get(
            url,
            headers={"Range": f"bytes=0-{bloco - 1}", "Accept-Encoding": "identity"},
            stream=True,
            timeout=timeout,
            allow_redirects=True,
        )
        try:
            info = RespostaInicial(
                status=resposta.status_code,
                url_final=resposta.url,
                cabecalhos={k.lower(): v for k, v in resposta.headers.items()},
                tempo_ms=int((time.monotonic() - inicio) * 1000),
            )
            if resposta.status_code == 206:
                dados = resposta.raw.read(bloco, decode_content=False)
                total = _total_do_content_range(resposta.headers.get("Content-Range"))
                arquivo = cls(sessao, resposta.url, total, dados[:bloco], True, bloco, limite, timeout)
            elif resposta.status_code == 200:
                dados = resposta.raw.read(bloco, decode_content=True)
                tamanho = resposta.headers.get("Content-Length")
                total = int(tamanho) if tamanho and tamanho.isdigit() else None
                arquivo = cls(sessao, resposta.url, total, dados, False, bloco, limite, timeout)
            else:
                arquivo = None
        finally:
            resposta.close()
        return arquivo, info

    @property
    def primeiros_bytes(self) -> bytes:
        """O começo do arquivo, já baixado no primeiro pedido."""
        return self._blocos[0]

    # io.RawIOBase -----------------------------------------------------------
    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, deslocamento: int, origem: int = io.SEEK_SET) -> int:
        if origem == io.SEEK_SET:
            nova = deslocamento
        elif origem == io.SEEK_CUR:
            nova = self._pos + deslocamento
        elif origem == io.SEEK_END:
            if self.tamanho is None:
                raise SemLeituraParcial("o servidor não informou o tamanho do arquivo")
            nova = self.tamanho + deslocamento
        else:
            raise ValueError(f"origem inválida: {origem}")
        if nova < 0:
            raise ValueError("posição negativa")
        self._pos = nova
        return self._pos

    def readinto(self, destino) -> int:
        quantidade = len(destino)
        if quantidade == 0 or (self.tamanho is not None and self._pos >= self.tamanho):
            return 0
        dados = self._ler(self._pos, quantidade)
        destino[: len(dados)] = dados
        self._pos += len(dados)
        return len(dados)

    # ------------------------------------------------------------------------
    def _ler(self, inicio: int, quantidade: int) -> bytes:
        fim = inicio + quantidade
        if self.tamanho is not None:
            fim = min(fim, self.tamanho)
        partes = bytearray()
        posicao = inicio
        while posicao < fim:
            indice = posicao // self._bloco
            if partes and indice not in self._blocos and not self.aceita_range:
                break  # leitura sequencial num servidor sem Range: entrega o que já veio no primeiro pedido
            dados = self._obter_bloco(indice)
            deslocamento = posicao - indice * self._bloco
            pedaco = dados[deslocamento : deslocamento + (fim - posicao)]
            if not pedaco:
                break
            partes += pedaco
            posicao += len(pedaco)
        return bytes(partes)

    def _obter_bloco(self, indice: int) -> bytes:
        if indice in self._blocos:
            return self._blocos[indice]
        if not self.aceita_range:
            raise SemLeituraParcial("o servidor não aceita leitura de trechos do arquivo")
        if self.baixados + self._bloco > self._limite:
            raise LimiteDeLeitura(f"a leitura passaria de {self._limite // 1024} KB")
        primeiro = indice * self._bloco
        ultimo = primeiro + self._bloco - 1
        if self.tamanho is not None:
            ultimo = min(ultimo, self.tamanho - 1)
        resposta = self._sessao.get(
            self.url,
            headers={"Range": f"bytes={primeiro}-{ultimo}", "Accept-Encoding": "identity"},
            timeout=self._timeout,
        )
        if resposta.status_code != 206:
            raise SemLeituraParcial(f"o servidor respondeu {resposta.status_code} a um pedido de trecho")
        self._blocos[indice] = resposta.content
        self.baixados += len(resposta.content)
        return resposta.content
