"""Peças compartilhadas pelos testes. Nenhum teste acessa a internet."""

from __future__ import annotations

import io
import re

import pytest

from observatorio.config import Portal


@pytest.fixture
def portal() -> Portal:
    return Portal(id="teste", nome="Portal de Teste", orgao="Órgão de Teste", esfera="Federal",
                  url="https://dados.exemplo.gov.br")


class RespostaFalsa:
    def __init__(self, status: int, corpo: bytes = b"", cabecalhos: dict | None = None, url: str = ""):
        self.status_code = status
        self.content = corpo
        self.headers = cabecalhos or {}
        self.url = url
        self.raw = _Bruto(corpo)
        self.text = corpo.decode("utf-8", errors="replace")

    def json(self):
        import json

        return json.loads(self.content)

    def close(self):
        pass


class _Bruto:
    def __init__(self, corpo: bytes):
        self._fluxo = io.BytesIO(corpo)

    def read(self, quantidade: int = -1, decode_content: bool = False) -> bytes:
        return self._fluxo.read(quantidade)


class SessaoFalsa:
    """Imita requests.Session servindo arquivos da memória, com ou sem suporte a Range."""

    def __init__(self, arquivos: dict[str, bytes], aceita_range: bool = True, tipos: dict[str, str] | None = None,
                 status: dict[str, int] | None = None):
        self.arquivos = arquivos
        self.aceita_range = aceita_range
        self.tipos = tipos or {}
        self.status = status or {}
        self.pedidos: list[tuple[str, str | None]] = []

    def _resposta(self, url: str, headers: dict | None, corpo_completo: bool) -> RespostaFalsa:
        faixa = (headers or {}).get("Range")
        self.pedidos.append((url, faixa))
        if url in self.status:
            return RespostaFalsa(self.status[url], b"", {}, url)
        if url not in self.arquivos:
            return RespostaFalsa(404, b"nao encontrado", {"Content-Type": "text/plain"}, url)
        dados = self.arquivos[url]
        tipo = {"Content-Type": self.tipos.get(url, "application/octet-stream"),
                "Last-Modified": "Mon, 28 Dec 2026 10:00:00 GMT"}
        if faixa and self.aceita_range:
            inicio, fim = (int(n) for n in re.match(r"bytes=(\d+)-(\d+)", faixa).groups())
            fim = min(fim, len(dados) - 1)
            return RespostaFalsa(206, dados[inicio: fim + 1],
                                 {**tipo, "Content-Range": f"bytes {inicio}-{fim}/{len(dados)}"}, url)
        return RespostaFalsa(200, dados if corpo_completo else dados,
                             {**tipo, "Content-Length": str(len(dados))}, url)

    def get(self, url, headers=None, stream=False, timeout=None, allow_redirects=True, params=None):
        return self._resposta(url, headers, True)

    def head(self, url, timeout=None, allow_redirects=True):
        resposta = self._resposta(url, None, False)
        resposta.content = b""
        return resposta


@pytest.fixture
def sessao_falsa():
    return SessaoFalsa
