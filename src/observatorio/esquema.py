"""Lê as colunas de arquivos CSV, Parquet e ZIP remotos sem baixar o arquivo inteiro."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
import zlib
from dataclasses import dataclass

import pyarrow.parquet as pq

from .normalizacao import extensao_da_url

AMOSTRA_CSV = 64 * 1024
_DELIMITADORES = (";", ",", "\t", "|")
_MEMBROS_TABULARES = (".csv", ".txt", ".tsv")
GZIP = b"\x1f\x8b"
MAXIMO_DESCOMPRIMIDO = 16 * 1024 * 1024
_ILEGIVEL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]")


def abrir_amostra(amostra: bytes) -> bytes:
    """O começo de um CSV pronto para ler: descomprime um arquivo .gz e recusa um arquivo binário.

    Alguns portais publicam o CSV comprimido com gzip (".csv.gz"). Lido sem descomprimir, ele vira colunas sem
    sentido, diferentes a cada leitura. O trecho comprimido pode estar cortado: o zlib entrega o que dá para ler.
    """
    if amostra.startswith(GZIP):
        try:
            amostra = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(amostra, MAXIMO_DESCOMPRIMIDO)
        except zlib.error as erro:
            raise ValueError(f"não foi possível descomprimir o arquivo .gz: {erro}") from erro
    if b"\x00" in amostra[:4096]:
        raise ValueError("o arquivo não é um CSV de texto")
    return amostra


def legivel(colunas: list[str]) -> bool:
    """Os nomes das colunas são texto, e não bytes de um arquivo binário lido como se fosse CSV."""
    return not any(_ILEGIVEL.search(coluna) for coluna in colunas)


@dataclass
class Esquema:
    tipo: str  # "csv", "parquet" ou "zip"
    colunas: list[str]
    membro: str | None = None  # arquivo lido dentro do ZIP

    @property
    def assinatura(self) -> str:
        """Resumo das colunas, para comparar esquemas de um dia para o outro."""
        return hashlib.sha1("\x1f".join(self.colunas).encode("utf-8")).hexdigest()[:16]


def diferenca_de_colunas(antes: list[str], depois: list[str]) -> str:
    """Descreve em português o que mudou entre duas listas de colunas."""
    entraram = [c for c in depois if c not in antes]
    sairam = [c for c in antes if c not in depois]
    partes = []
    if entraram:
        partes.append("entraram " + ", ".join(entraram[:8]) + (" e outras" if len(entraram) > 8 else ""))
    if sairam:
        partes.append("saíram " + ", ".join(sairam[:8]) + (" e outras" if len(sairam) > 8 else ""))
    return "; ".join(partes) or "a ordem ou o tipo das colunas mudou"


def nomes_das_colunas(tipo: str | None, colunas: list[str]) -> list[str]:
    """Os nomes das colunas, sem o tipo que a leitura do Parquet acrescenta ("valor:double" vira "valor")."""
    if tipo == "parquet":
        return [coluna.split(":", 1)[0] for coluna in colunas]
    return list(colunas)


def mudanca_de_colunas(tipo_antes: str | None, antes: list[str], tipo_depois: str | None,
                       depois: list[str]) -> str | None:
    """O que mudou nas colunas do arquivo principal, ou None se elas continuam as mesmas.

    Quando o arquivo principal passa de Parquet para CSV, ou o contrário, só os nomes contam: a leitura do
    Parquet traz o tipo de cada coluna e a do CSV não.
    """
    if not legivel(antes):
        return None  # a leitura anterior era de um arquivo binário: agora as colunas foram lidas de fato
    if tipo_antes != tipo_depois:
        antes, depois = nomes_das_colunas(tipo_antes, antes), nomes_das_colunas(tipo_depois, depois)
    if antes == depois:
        return None
    return diferenca_de_colunas(antes, depois)


def tipo_de_esquema(url: str | None, formato: str | None) -> str | None:
    """Diz se dá para ler as colunas do arquivo e com qual leitor."""
    pela_url = extensao_da_url(url)
    candidato = pela_url if pela_url in {"CSV", "TSV", "TXT", "PARQUET", "ZIP"} else formato
    if candidato in {"CSV", "TSV", "TXT"}:
        return "csv"
    if candidato == "PARQUET":
        return "parquet"
    if candidato == "ZIP":
        return "zip"
    return None


def decodificar(amostra: bytes) -> str:
    """UTF-8 (com ou sem BOM) e, se falhar, Windows-1252, comum nos portais brasileiros."""
    try:
        return amostra.decode("utf-8-sig")
    except UnicodeDecodeError as erro:
        # A amostra pode ter sido cortada no meio de um caractere de vários bytes.
        if erro.start >= len(amostra) - 3:
            return amostra[: erro.start].decode("utf-8-sig")
        return amostra.decode("cp1252", errors="replace")


def parece_html(amostra: bytes) -> bool:
    inicio = amostra[:512].lstrip().lower()
    return inicio.startswith((b"<!doctype html", b"<html", b"<?xml version=\"1.0\"?>\n<!doctype html"))


def escolher_delimitador(linha: str) -> str:
    """O delimitador mais frequente na linha de cabeçalho de um CSV."""
    return max(_DELIMITADORES, key=linha.count)


def colunas_csv(amostra: bytes) -> list[str]:
    """Colunas da primeira linha não vazia de um CSV, com o delimitador mais frequente."""
    texto = decodificar(amostra)
    linhas = [linha for linha in texto.splitlines() if linha.strip()]
    if not linhas:
        return []
    primeira = linhas[0]
    delimitador = escolher_delimitador(primeira)
    if primeira.count(delimitador) == 0:
        return [primeira.strip().strip('"').strip()]
    colunas = next(csv.reader([primeira], delimiter=delimitador))
    colunas = [coluna.strip().strip('"').strip() for coluna in colunas]
    if colunas and colunas[-1] == "":
        colunas.pop()  # delimitador no fim da linha
    return colunas


def ler_esquema(arquivo: io.RawIOBase, tipo: str) -> Esquema:
    """Lê as colunas de um arquivo aberto com rede.ArquivoRemoto (ou qualquer arquivo com seek)."""
    if tipo == "csv":
        arquivo.seek(0)
        return Esquema("csv", colunas_csv(abrir_amostra(arquivo.read(AMOSTRA_CSV))))
    if tipo == "parquet":
        esquema = pq.ParquetFile(arquivo).schema_arrow
        return Esquema("parquet", [f"{campo.name}:{campo.type}" for campo in esquema])
    if tipo == "zip":
        with zipfile.ZipFile(arquivo) as pacote:
            membros = sorted(
                (m for m in pacote.infolist() if not m.is_dir() and m.filename.lower().endswith(_MEMBROS_TABULARES)),
                key=lambda m: m.filename,
            )
            if not membros:
                nomes = [m.filename for m in pacote.infolist()][:5]
                raise ValueError(f"o ZIP não tem CSV nem TXT (tem: {', '.join(nomes) or 'nada'})")
            membro = membros[0]
            with pacote.open(membro) as conteudo:
                amostra = conteudo.read(AMOSTRA_CSV)
        return Esquema("zip", colunas_csv(abrir_amostra(amostra)), membro=membro.filename)
    raise ValueError(f"tipo de esquema desconhecido: {tipo}")
