"""Endereços publicados nos conjuntos: amostra, geolocalização com o CNEFE e comparação com as coordenadas.

Muitos conjuntos trazem endereços: de empresas, escolas, licenças, acidentes de trânsito. Para cada um
deles, o observatório lê o começo do arquivo principal, sorteia até 150 endereços e procura cada um no
CNEFE (Cadastro Nacional de Endereços para Fins Estatísticos, do IBGE) com o pacote geocodebr, do Ipea.
O resultado mostra quantos endereços publicados podem ir para um mapa, e com que precisão. Quando o
conjunto também publica coordenadas, o ponto achado pelo endereço é comparado com o ponto publicado.

Só as colunas de endereço e de coordenadas são lidas; o resto de cada linha é descartado.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
import math
import random
import re
import time
import warnings
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, fields

import duckdb
import pyarrow as pa
import requests

from .config import Portal
from .esquema import GZIP, MAXIMO_DESCOMPRIMIDO, abrir_amostra, decodificar, escolher_delimitador, parece_html
from .indicadores import dia_local
from .normalizacao import simplificar
from .rede import ArquivoRemoto, LimiteDeLeitura, LimitePorServidor, Robots, SemLeituraParcial, servidor
from .rede import _total_do_content_range as total_do_content_range
from .verificacao import classificar_excecao, descrever_status

log = logging.getLogger(__name__)

LIMITE_LEITURA = 2 * 1024 * 1024  # bytes lidos do começo de cada arquivo
AMOSTRA_POR_CONJUNTO = 150
DIAS_PARA_REFAZER = 30  # a amostra de um conjunto é refeita depois desse prazo, ou antes, se o arquivo mudar
DIAS_PARA_TENTAR_DE_NOVO = 2  # depois de uma falha, que pode ser um bloqueio passageiro
# Versão das regras de leitura dos endereços. Ao mudar as regras, aumente o número: as amostras feitas com
# regras antigas são refeitas na execução seguinte.
VERSAO_REGRAS = 2
TIMEOUT = (10, 60)

# Precisões do geocodebr, da mais precisa para a menos precisa.
PRECISOES = {
    "numero": "Número exato",
    "numero_aproximado": "Número aproximado",
    "logradouro": "Só a rua",
    "cep": "Só o CEP",
    "localidade": "Só o bairro",
    "municipio": "Só o município",
}
NA_RUA = ("numero", "numero_aproximado", "logradouro")

csv.field_size_limit(32 * 1024 * 1024)  # colunas de geometria podem ser enormes


# ---------------------------------------------------------------------------
# Colunas de endereço
# ---------------------------------------------------------------------------


def chave_coluna(nome: str) -> str:
    """Nome de coluna simplificado: sem acentos, minúsculo e com _ no lugar de espaços e símbolos."""
    return re.sub(r"[^a-z0-9]+", "_", simplificar(nome)).strip("_")


# Para cada parte do endereço, os nomes de coluna aceitos, do preferido para o menos preferido.
# Só nomes exatos: "logradouro_resp" (o endereço do responsável, na CVM) ou "endereco_eletronico"
# (um e-mail) não podem ser confundidos com o endereço do registro.
NOMES_DE_COLUNA: dict[str, tuple[str, ...]] = {
    # Uma coluna de tipo só é usada nas linhas em que o valor é mesmo um tipo de logradouro (e_tipo_de_via).
    "tipo_logradouro": ("desc_tipo_logradouro", "desc_sigla_tipo_lograd", "tipo_logradouro", "tipo_lograd",
                        "tipo_logr", "tp_logradouro", "tp_lograd", "tp_logr", "tplog", "tp_log", "tipo_log",
                        "desc_logradouro", "sigla_tipo_logradouro"),
    "logradouro": ("nome_logradouro", "logradouro", "nm_logradouro", "no_logradouro", "ds_logradouro", "nome_logr",
                   "logr", "lograd", "endereco", "endereco_completo", "endereco_imovel", "endereco_instalacao",
                   "endereco_unidade", "endereco_estabelecimento", "end", "rua",
                   "ds_endereco", "ds_local_votacao_endereco"),  # os dois últimos: locais de votação do TSE
    "numero": ("numero", "numero_imovel", "numero_logradouro", "numero_endereco", "numero_predial", "num",
               "num_imovel", "nr", "nro", "nr_imovel", "nu_numero", "numero_porta"),
    "complemento": ("complemento", "compl", "complemento_endereco"),
    "bairro": ("bairro", "nome_bairro", "nome_bairro_popular", "nome_bairro_oficial", "bairro_popular", "nm_bairro",
               "no_bairro", "ds_bairro", "localidade"),
    "cep": ("cep", "nr_cep", "num_cep", "codigo_cep", "co_cep", "cep_imovel", "cep_endereco"),
    "municipio": ("municipio", "nome_municipio", "nm_municipio", "no_municipio", "ds_municipio", "municipio_nome",
                  "cidade", "nome_cidade", "mun", "cod_ibge", "codigo_ibge", "cod_municipio", "codigo_municipio",
                  "cd_municipio", "co_municipio", "id_municipio", "cod_mun", "municipio_ibge", "ibge"),
    "uf": ("uf", "sg_uf", "sigla_uf", "uf_sigla", "estado", "sigla_estado", "nm_uf", "nome_uf"),
    "lat": ("latitude", "lat", "nr_latitude", "num_latitude", "latitude_decimal", "y_latitude"),
    "lon": ("longitude", "lon", "lng", "long", "nr_longitude", "num_longitude", "longitude_decimal", "x_longitude"),
    "geometria": ("geometria", "geometry", "geom", "the_geom", "wkt", "geometria_wkt", "wkt_geom"),
}


@dataclass
class Campos:
    """Qual coluna do arquivo guarda cada parte do endereço."""

    logradouro: str
    tipo_logradouro: str | None = None
    numero: str | None = None
    complemento: str | None = None
    bairro: str | None = None
    cep: str | None = None
    municipio: str | None = None
    uf: str | None = None
    lat: str | None = None
    lon: str | None = None
    geometria: str | None = None

    @property
    def texto_livre(self) -> bool:
        """A coluna de logradouro é um endereço escrito por extenso ("Rua X, 10 - Centro")."""
        chave = chave_coluna(self.logradouro)
        return chave.startswith("end") or "endereco" in chave

    @property
    def tem_coordenadas(self) -> bool:
        return bool((self.lat and self.lon) or self.geometria)

    def descrever(self) -> list[str]:
        return [f"{f.name}={getattr(self, f.name)}" for f in fields(self) if getattr(self, f.name)]


def mapear_colunas(colunas: list[str], portal: Portal) -> Campos | None:
    """Descobre pelo nome as colunas de endereço de um arquivo.

    Devolve None quando não há logradouro, ou quando não dá para saber o município e o estado: nem pelas
    colunas do arquivo, nem pelo portal (a Prefeitura de Belo Horizonte só publica endereços de BH).
    """
    chaves: dict[str, str] = {}
    for coluna in colunas:
        chaves.setdefault(chave_coluna(coluna), coluna)
    encontrados = {}
    for campo, nomes in NOMES_DE_COLUNA.items():
        for nome in nomes:
            if nome in chaves:
                encontrados[campo] = chaves[nome]
                break
    if "logradouro" not in encontrados:
        return None
    if not (encontrados.get("municipio") or portal.municipio) or not (encontrados.get("uf") or portal.uf):
        return None
    return Campos(**encontrados)


# ---------------------------------------------------------------------------
# Limpeza de cada parte do endereço
# ---------------------------------------------------------------------------

_UFS = {"AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI",
        "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO", "BR"}
_TRACOS = re.compile(r"\s*[–—]\s*")
_SEM_NUMERO = re.compile(r"[,\s]*\b(?:s\s*/\s*n(?:[º°o.]|\b)|sem\s+n[uú]mero)", re.IGNORECASE)
_NUMERO_MARCADO = re.compile(r"[,\s]*\b(?:n[º°o]|num(?:ero)?|nr|nro)\s*\.?\s*(\d{1,6})\b", re.IGNORECASE)
_NUMERO_APOS_VIRGULA = re.compile(r",\s*(\d{1,6})\b")
_NUMERO_NO_FIM = re.compile(r"\s(\d{1,6})\s*$")
_TIPO_DE_VIA = re.compile(
    r"(rua|r\.|avenida|av\.?|pra[cç]a|p[cç]a\.?|travessa|tv\.?|alameda|al\.|rodovia|rod\.|estrada|estr?\.|largo|"
    r"beco|via|viela|ladeira|servid[aã]o|vila|parque|quadra|anel|marginal|acesso)(\s|$)", re.IGNORECASE)
# Tipos de logradouro, por extenso e abreviados, como aparecem sozinhos numa coluna de tipo ou no fim do nome.
TIPOS_DE_VIA = {
    "rua", "r", "avenida", "av", "ave", "avn", "praca", "pca", "pc", "travessa", "tv", "trv", "tr", "alameda", "al",
    "ala", "rodovia", "rod", "estrada", "est", "estr", "largo", "lg", "lgo", "beco", "bc", "bec", "via", "viela", "vl",
    "ladeira", "lad", "ld", "servidao", "srv", "vila", "parque", "pq", "quadra", "qd", "anel", "marginal", "acesso",
    "passagem", "psg", "viaduto", "vd", "trevo", "rotatoria", "elevado", "ponte", "escadaria", "esc", "caminho", "cam",
}
_NOME_E_TIPO = re.compile(r"^(?P<nome>.*?[^\s,])\s*,\s*(?P<tipo>[^\W\d_]{1,12})\.?$")


def e_tipo_de_via(valor: str | None) -> bool:
    """O valor é só um tipo de logradouro, como "RUA" ou "AV.", e não outra coisa ("Trecho Logradouro")."""
    return bool(valor) and simplificar(valor).strip(" .") in TIPOS_DE_VIA


def comeca_com_tipo(logradouro: str) -> bool:
    """O logradouro já começa com o tipo ("RUA DA BAHIA"), e não só com o nome ("DA BAHIA")."""
    primeira = simplificar(logradouro).split(" ", 1)[0] if logradouro.strip() else ""
    return primeira.strip(".") in TIPOS_DE_VIA


def tipo_na_frente(logradouro: str) -> str:
    """Põe na frente o tipo escrito depois do nome: "JOAO PINHEIRO, AVE" vira "AVE JOAO PINHEIRO"."""
    encontrado = _NOME_E_TIPO.match(logradouro.strip())
    if encontrado and e_tipo_de_via(encontrado.group("tipo")):
        return f"{encontrado.group('tipo')} {encontrado.group('nome')}"
    return logradouro
_ESPACOS = re.compile(r"\s+")
# Textos que os portais usam no lugar de um endereço ausente.
_AUSENTES = {"-", "0", "nd", "n/d", "na", "n/a", "null", "none", "nao disponivel", "nao informado", "nao se aplica",
             "sem informacao", "sem endereco", "ignorado", "desconhecido", "#nulo#", "#ne#"}  # os dois últimos: TSE


def limpar_texto(valor: str | None) -> str | None:
    """Texto sem espaços repetidos. Vazio e marcadores de ausência ("NÃO INFORMADO") viram None."""
    if valor is None:
        return None
    texto = _ESPACOS.sub(" ", valor).strip().strip('"').strip()
    if not texto or simplificar(texto) in _AUSENTES:
        return None
    return texto


def separar_numero(texto: str) -> tuple[str, str | None]:
    """Separa o número de um logradouro escrito junto com ele: "Rua X, nº 123" vira ("Rua X", "123").

    Endereços "s/n" ficam sem número. Um número solto no fim só conta se não vier depois de uma sigla de
    estrada ou de "km", para que "Rodovia MG 050" e "km 10" não virem números, nem de um tipo de via
    sozinho, para que a "Rua 2" continue sendo uma rua.
    """
    texto = _TRACOS.sub(" - ", texto)
    sem_numero = _SEM_NUMERO.search(texto)
    if sem_numero:
        return texto[: sem_numero.start()].strip(" ,-"), None
    for padrao in (_NUMERO_MARCADO, _NUMERO_APOS_VIRGULA):
        encontrado = padrao.search(texto)
        if encontrado:
            return texto[: encontrado.start()].strip(" ,-"), encontrado.group(1)
    primeiro_trecho = texto.split(" - ")[0]
    encontrado = _NUMERO_NO_FIM.search(primeiro_trecho)
    if encontrado:
        antes = primeiro_trecho[: encontrado.start()].strip(" ,")
        ultima_palavra = antes.rsplit(" ", 1)[-1] if antes else ""
        if (antes and ultima_palavra.upper() not in _UFS and ultima_palavra.lower() not in ("km", "km.")
                and not _TIPO_DE_VIA.fullmatch(antes + " ")):
            return antes, encontrado.group(1)
    return primeiro_trecho.strip(" ,-"), None


def ler_por_extenso(texto: str) -> tuple[str, str | None, str | None]:
    """(logradouro, número, bairro) de um endereço escrito por extenso.

    Os trechos são separados por " - ". O da rua é o primeiro que começa com um tipo de via ("Igreja
    Matriz - Praça da Matriz, s/n - Centro" fica com a praça), e o bairro é o trecho seguinte.
    """
    partes = [p.strip(" ,") for p in _TRACOS.sub(" - ", texto).split(" - ") if p.strip(" ,")]
    if not partes:
        return texto, None, None
    indice = next((i for i, parte in enumerate(partes) if _TIPO_DE_VIA.match(parte)), 0)
    logradouro, numero = separar_numero(partes[indice])
    bairro = None
    if indice + 1 < len(partes):
        bairro = re.sub(r"^bairro\s+", "", partes[indice + 1].split(",")[0].strip(), flags=re.IGNORECASE) or None
    return logradouro or partes[indice], numero, bairro


def limpar_numero(valor: str | None) -> str | None:
    """Só os algarismos do número do imóvel ("59.0" vira "59"). Zero, "S/N" e vazio ficam sem número."""
    encontrado = re.match(r"\s*(\d{1,6})(?:[.,]0+)?(?!\d)", valor or "")
    if not encontrado or int(encontrado.group(1)) == 0:
        return None
    return str(int(encontrado.group(1)))


def numero_do_complemento(valor: str | None) -> str | None:
    """Número no começo do complemento, como em "116, sala 2201". "8 andar" não conta."""
    encontrado = re.match(r"\s*(\d{1,6})\s*(?:,|-|$)", valor or "")
    return encontrado.group(1) if encontrado and int(encontrado.group(1)) else None


def limpar_cep(valor: str | None) -> str | None:
    """CEP com 8 algarismos. Planilhas costumam perder o zero inicial ("3630900" vira "03630900")."""
    digitos = re.sub(r"\D", "", valor or "")
    if len(digitos) == 7:
        digitos = "0" + digitos
    return digitos if len(digitos) == 8 and digitos != "00000000" else None


# ---------------------------------------------------------------------------
# Coordenadas publicadas
# ---------------------------------------------------------------------------

_PONTO_WKT = re.compile(r"^\s*(?:SRID=\d+;\s*)?(?:MULTI)?POINT\s*Z?\s*\(\s*\(?\s*([-+\d.eE]+)\s+([-+\d.eE]+)",
                        re.IGNORECASE)


def ler_decimal(valor: str | None) -> float | None:
    """Número decimal escrito com ponto ou com vírgula ("-23,15" ou "-23.15")."""
    texto = (valor or "").strip().replace(" ", "")
    if not texto:
        return None
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".")
    elif "," in texto:
        texto = texto.replace(",", ".")
    try:
        numero = float(texto)
    except ValueError:
        return None
    return numero if math.isfinite(numero) else None


def no_brasil(lat: float, lon: float) -> bool:
    """O ponto está no retângulo que contém o território brasileiro."""
    return -34.0 <= lat <= 5.5 and -74.5 <= lon <= -28.5


def coordenada_publicada(lat: str | None, lon: str | None, wkt: str | None) -> tuple[str, float, float] | None:
    """A coordenada que o próprio arquivo publica.

    Devolve ("graus", latitude, longitude) ou ("utm", x, y). Em UTM, a zona é descoberta depois, pelo ponto
    achado no CNEFE. Coordenadas vazias, zeradas ou fora do Brasil são ignoradas.
    """
    latitude, longitude = ler_decimal(lat), ler_decimal(lon)
    if latitude is not None and longitude is not None and no_brasil(latitude, longitude):
        return ("graus", latitude, longitude)
    encontrado = _PONTO_WKT.match(wkt or "")
    if encontrado:
        x, y = float(encontrado.group(1)), float(encontrado.group(2))
        if no_brasil(y, x):
            return ("graus", y, x)
        if 100_000 <= x <= 900_000 and 0 < y <= 10_000_000:
            return ("utm", x, y)
    return None


def utm_para_graus(x: float, y: float, zona: int, sul: bool = True) -> tuple[float, float]:
    """Converte coordenadas UTM do SIRGAS 2000 em latitude e longitude (série de Krüger, erro abaixo de 1 mm)."""
    a, achatamento = 6378137.0, 1 / 298.257222101  # elipsoide GRS80, o do SIRGAS 2000
    n = achatamento / (2 - achatamento)
    raio = a / (1 + n) * (1 + n**2 / 4 + n**4 / 64)
    beta = (n / 2 - 2 * n**2 / 3 + 37 * n**3 / 96, n**2 / 48 + n**3 / 15, 17 * n**3 / 480)
    delta = (2 * n - 2 * n**2 / 3 - 2 * n**3, 7 * n**2 / 3 - 8 * n**3 / 5, 56 * n**3 / 15)
    k0 = 0.9996
    xi = (y - (10_000_000.0 if sul else 0.0)) / (k0 * raio)
    eta = (x - 500_000.0) / (k0 * raio)
    xi2 = xi - sum(b * math.sin(2 * j * xi) * math.cosh(2 * j * eta) for j, b in enumerate(beta, 1))
    eta2 = eta - sum(b * math.cos(2 * j * xi) * math.sinh(2 * j * eta) for j, b in enumerate(beta, 1))
    chi = math.asin(math.sin(xi2) / math.cosh(eta2))
    latitude = chi + sum(d * math.sin(2 * j * chi) for j, d in enumerate(delta, 1))
    longitude = math.radians(zona * 6 - 183) + math.atan(math.sinh(eta2) / math.cos(xi2))
    return math.degrees(latitude), math.degrees(longitude)


def distancia_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distância em linha reta entre dois pontos, em metros (fórmula de haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371008.8 * math.asin(math.sqrt(h))


def comparar(publicada: tuple[str, float, float] | None, lat: float | None,
             lon: float | None) -> tuple[float | None, float | None, float | None]:
    """Latitude e longitude publicadas e a distância delas até o ponto achado no CNEFE."""
    if publicada is None:
        return None, None, None
    tipo, a, b = publicada
    if tipo == "graus":
        lat_pub, lon_pub = a, b
    elif lat is not None and lon is not None:
        lat_pub, lon_pub = utm_para_graus(a, b, int((lon + 180) // 6) + 1, sul=lat < 0)
        if not no_brasil(lat_pub, lon_pub):
            return None, None, None
    else:
        return None, None, None  # sem o ponto do CNEFE não dá para saber a zona UTM
    if lat is None or lon is None:
        return lat_pub, lon_pub, None
    return lat_pub, lon_pub, round(distancia_m(lat_pub, lon_pub, lat, lon), 1)


# ---------------------------------------------------------------------------
# Leitura do começo do arquivo
# ---------------------------------------------------------------------------


class ErroDeLeitura(Exception):
    """Não foi possível ler o começo do arquivo."""


def baixar_inicio(sessao: requests.Session, url: str, limite: int = LIMITE_LEITURA) -> tuple[bytes, bool]:
    """Baixa até `limite` bytes do começo de um arquivo e diz se o arquivo continua depois deles."""
    resposta = sessao.get(url, headers={"Range": f"bytes=0-{limite - 1}", "Accept-Encoding": "identity"},
                          stream=True, timeout=TIMEOUT, allow_redirects=True)
    try:
        if resposta.status_code not in (200, 206):
            raise ErroDeLeitura(descrever_status(resposta.status_code))
        parcial = resposta.status_code == 206
        dados = resposta.raw.read(limite, decode_content=not parcial)
        if parcial:
            total = total_do_content_range(resposta.headers.get("Content-Range"))
            cortado = total is None or total > len(dados)
        else:
            cortado = len(dados) >= limite and bool(resposta.raw.read(1, decode_content=True))
        tipo = resposta.headers.get("Content-Type") or ""
    finally:
        resposta.close()
    if "html" in tipo.lower() and parece_html(dados):
        raise ErroDeLeitura("o endereço devolve uma página HTML no lugar do arquivo")
    return dados, cortado


def baixar_inicio_zip(sessao: requests.Session, url: str, membro: str | None,
                      limite: int = LIMITE_LEITURA) -> tuple[bytes, bool]:
    """O começo do CSV de dentro de um ZIP, lendo do ZIP só o índice e o trecho comprimido necessário."""
    arquivo, info = ArquivoRemoto.abrir(sessao, url, limite=2 * limite + 1024 * 1024, timeout=TIMEOUT)
    if arquivo is None:
        raise ErroDeLeitura(descrever_status(info.status))
    try:
        with zipfile.ZipFile(arquivo) as pacote:
            nomes = [m.filename for m in pacote.infolist()
                     if not m.is_dir() and m.filename.lower().endswith((".csv", ".txt", ".tsv"))]
            if not nomes:
                raise ErroDeLeitura("o ZIP não tem CSV nem TXT")
            nome = membro if membro in nomes else sorted(nomes)[0]
            with pacote.open(nome) as conteudo:
                dados = conteudo.read(limite)
            return dados, pacote.getinfo(nome).file_size > len(dados)
    except (SemLeituraParcial, LimiteDeLeitura) as erro:
        raise ErroDeLeitura(str(erro)) from erro


def ler_tabela(dados: bytes, cortado: bool) -> tuple[list[str], list[list[str]]]:
    """Colunas e linhas de um trecho de CSV. Num trecho cortado, a última linha, incompleta, é descartada.

    Um CSV comprimido com gzip é descomprimido antes; um arquivo binário levanta ValueError.
    """
    comprimido = dados.startswith(GZIP)
    dados = abrir_amostra(dados)
    cortado = cortado or (comprimido and len(dados) >= MAXIMO_DESCOMPRIMIDO)
    texto = decodificar(dados)
    if cortado:
        fim = texto.rfind("\n")
        texto = texto[: fim + 1] if fim >= 0 else ""
    primeira = next((linha for linha in texto.splitlines() if linha.strip()), "")
    if not primeira:
        return [], []
    leitor = csv.reader(io.StringIO(texto, newline=""), delimiter=escolher_delimitador(primeira))
    try:
        linhas = [linha for linha in leitor if any(valor.strip() for valor in linha)]
    except csv.Error as erro:
        raise ErroDeLeitura(f"CSV malformado: {erro}") from erro
    if not linhas:
        return [], []
    colunas = [coluna.strip().strip('"').strip() for coluna in linhas[0]]
    return colunas, linhas[1:]


# ---------------------------------------------------------------------------
# Endereços de um arquivo
# ---------------------------------------------------------------------------


@dataclass
class Endereco:
    linha: int  # número da linha no arquivo, contando a do cabeçalho como 1
    texto: str  # o endereço como está no arquivo
    logradouro: str
    numero: str | None
    bairro: str | None
    cep: str | None
    municipio: str
    uf: str
    publicada: tuple[str, float, float] | None = None


def extrair_enderecos(colunas: list[str], linhas: list[list[str]], campos: Campos,
                      portal: Portal) -> list[Endereco]:
    """Monta os endereços das linhas, só com as colunas de endereço e de coordenadas."""
    posicao = {coluna: i for i, coluna in reversed(list(enumerate(colunas)))}

    def valor(linha: list[str], coluna: str | None) -> str | None:
        if coluna is None or posicao[coluna] >= len(linha):
            return None
        return limpar_texto(linha[posicao[coluna]])

    enderecos = []
    for numero_linha, linha in enumerate(linhas, start=2):
        bruto = valor(linha, campos.logradouro)
        if not bruto:
            continue
        tipo = valor(linha, campos.tipo_logradouro)
        if not e_tipo_de_via(tipo):
            tipo = None  # a coluna de tipo às vezes guarda outra coisa, como "Trecho Logradouro"
        numero_bruto = valor(linha, campos.numero)
        bairro_bruto = valor(linha, campos.bairro)
        bairro = bairro_bruto
        if campos.numero:
            logradouro, numero = bruto, limpar_numero(numero_bruto)
        elif campos.texto_livre:
            logradouro, numero, bairro_extenso = ler_por_extenso(bruto)
            bairro = bairro or bairro_extenso
        else:
            logradouro, numero = separar_numero(bruto)
        if numero is None:
            numero = numero_do_complemento(valor(linha, campos.complemento))
        if not comeca_com_tipo(logradouro):
            logradouro = tipo_na_frente(logradouro)
        juntar_tipo = bool(tipo) and not comeca_com_tipo(logradouro)
        if juntar_tipo:
            logradouro = f"{tipo} {logradouro}"
        municipio = valor(linha, campos.municipio) or portal.municipio
        uf = valor(linha, campos.uf) or portal.uf
        if not logradouro or not municipio or not uf:
            continue
        texto = f"{tipo} {bruto}" if juntar_tipo else bruto
        if numero_bruto:
            texto += f", {numero_bruto}"
        if bairro_bruto:
            texto += f" - {bairro_bruto}"
        enderecos.append(Endereco(
            linha=numero_linha, texto=texto[:300], logradouro=logradouro[:200], numero=numero, bairro=bairro,
            cep=limpar_cep(valor(linha, campos.cep)), municipio=municipio, uf=uf.upper() if len(uf) == 2 else uf,
            publicada=coordenada_publicada(valor(linha, campos.lat), valor(linha, campos.lon),
                                           valor(linha, campos.geometria)),
        ))
    return enderecos


def sortear(enderecos: list[Endereco], tamanho: int, semente: str) -> tuple[list[Endereco], int]:
    """Tira os endereços repetidos e sorteia até `tamanho` deles, sempre do mesmo jeito para o mesmo conjunto.

    Devolve a amostra, na ordem das linhas do arquivo, e quantos endereços diferentes havia.
    """
    unicos: dict[tuple, Endereco] = {}
    for endereco in enderecos:
        chave = (simplificar(endereco.logradouro), endereco.numero, simplificar(endereco.municipio),
                 endereco.uf.upper())
        unicos.setdefault(chave, endereco)
    lista = list(unicos.values())
    random.Random(semente).shuffle(lista)
    return sorted(lista[:tamanho], key=lambda e: e.linha), len(lista)


# ---------------------------------------------------------------------------
# Escolha dos conjuntos e leitura das amostras
# ---------------------------------------------------------------------------


@dataclass
class Candidato:
    portal: Portal
    conjunto_id: str
    recurso_id: str | None
    url: str
    tipo: str  # "csv" ou "zip"
    membro: str | None = None


@dataclass
class Amostra:
    candidato: Candidato
    amostrado_em: dt.datetime
    resultado: str  # "ok", "sem_colunas", "sem_enderecos" ou "erro"
    detalhe: str | None = None
    campos: Campos | None = None
    n_linhas: int = 0
    n_enderecos: int = 0
    enderecos: list[Endereco] = field(default_factory=list)


def descontinuado(titulo: str | None) -> bool:
    """O título avisa que o conjunto foi descontinuado ou desativado."""
    return bool(re.search(r"\b(descontinuad|desativad)", simplificar(titulo or "")))


# Conjuntos em que cada linha descreve uma pessoa ou uma ocorrência policial ficam fora do mapa: o endereço pode ser
# a casa de uma vítima ou de um paciente. Os nomes são comparados depois de chave_coluna(): "Nº OCORRÊNCIA" vira
# "no_ocorrencia". "idade" sozinha não basta, porque também aparece como idade de prédios.
COLUNAS_DE_PESSOAS = frozenset({
    "sexo", "genero", "identidade_de_genero", "orientacao_sexual", "cutis", "raca", "raca_cor", "cor_raca",
    "cor_da_pele", "etnia", "data_nascimento", "data_de_nascimento", "dt_nascimento", "faixa_etaria",
    "idade_vitima", "sexo_vitima", "paciente", "nome_paciente",
})
COLUNAS_DE_OCORRENCIAS = frozenset({
    "n_ocorrencia", "no_ocorrencia", "nr_ocorrencia", "num_ocorrencia", "numero_ocorrencia", "numero_da_ocorrencia",
    "data_do_fato", "hora_do_fato", "tipo_de_boletim", "boletim_de_ocorrencia",
})
_TITULO_SENSIVEL = re.compile(
    r"\b(violencia|homicid|feminicid|estupro|latrocin|roubo|furto|crime|criminal|samu|"
    r"atendimento movel de urgencia|obito|suicid)")


def dados_de_pessoas(titulo: str | None, colunas: list[str] | None) -> bool:
    """O conjunto descreve pessoas ou ocorrências policiais, e os endereços dele não vão para o mapa."""
    chaves = {chave_coluna(coluna) for coluna in colunas or []}
    if chaves & (COLUNAS_DE_PESSOAS | COLUNAS_DE_OCORRENCIAS):
        return True
    return bool(_TITULO_SENSIVEL.search(simplificar(titulo or "")))


def escolher_candidatos(
    conjuntos: list[dict],
    principais: dict[tuple[str, str], dict],
    esquemas: dict[tuple[str, str], dict],
    ultimas: dict[tuple[str, str], dict],
    anteriores: dict[tuple[str, str], dict],
    portais: list[Portal],
    hoje: dt.date,
    limite: int,
) -> list[Candidato]:
    """Conjuntos cuja amostra de endereços deve ser feita hoje.

    Entram os conjuntos cujo arquivo principal (CSV ou ZIP com CSV) estava no ar na última verificação e tem
    colunas de endereço, menos os que descrevem pessoas ou ocorrências policiais (dados_de_pessoas).
    Primeiro os que nunca foram amostrados, os que mudaram de arquivo e os amostrados com
    regras antigas, depois os de amostra mais antiga: a amostra é refeita a cada 30 dias, e uma tentativa que
    falhou, depois de 2.
    """
    por_id = {p.id: p for p in portais}
    escolhidos: list[tuple[tuple, Candidato]] = []
    for conjunto in conjuntos:
        chave = (conjunto["portal"], conjunto["conjunto_id"])
        portal, principal, esquema = por_id.get(chave[0]), principais.get(chave), esquemas.get(chave)
        verificacao = ultimas.get(chave)
        if not (portal and principal and esquema and verificacao) or descontinuado(conjunto.get("titulo")):
            continue
        if esquema.get("tipo") not in ("csv", "zip") or verificacao.get("resultado") != "ok":
            continue
        if not principal.get("url") or verificacao.get("url") != principal["url"]:
            continue
        if mapear_colunas(esquema.get("colunas") or [], portal) is None:
            continue
        if dados_de_pessoas(conjunto.get("titulo"), esquema.get("colunas")):
            continue
        anterior = anteriores.get(chave)
        if (anterior is None or anterior.get("url") != principal["url"]
                or anterior.get("versao_regras") != VERSAO_REGRAS):
            prioridade = (0, 0)
        else:
            idade = (hoje - dia_local(anterior["amostrado_em"])).days
            espera = DIAS_PARA_REFAZER if anterior.get("resultado") == "ok" else DIAS_PARA_TENTAR_DE_NOVO
            if idade < espera:
                continue
            prioridade = (1, -idade)
        escolhidos.append((prioridade, Candidato(portal, chave[1], principal.get("recurso_id"), principal["url"],
                                                 esquema["tipo"], esquema.get("membro"))))
    escolhidos.sort(key=lambda item: (*item[0], item[1].portal.id, item[1].conjunto_id))
    return [candidato for _, candidato in escolhidos[:limite]]


def amostrar(candidato: Candidato, sessao: requests.Session, agora: dt.datetime,
             tamanho: int = AMOSTRA_POR_CONJUNTO, limite: int = LIMITE_LEITURA) -> Amostra:
    """Lê o começo do arquivo principal de um conjunto e sorteia os endereços da amostra."""
    try:
        if candidato.tipo == "zip":
            dados, cortado = baixar_inicio_zip(sessao, candidato.url, candidato.membro, limite)
        else:
            dados, cortado = baixar_inicio(sessao, candidato.url, limite)
        colunas, linhas = ler_tabela(dados, cortado)
    except ErroDeLeitura as erro:
        return Amostra(candidato, agora, "erro", str(erro))
    except requests.RequestException as erro:
        return Amostra(candidato, agora, "erro", classificar_excecao(erro)[1])
    except (zipfile.BadZipFile, OSError, ValueError, UnicodeError, EOFError) as erro:
        return Amostra(candidato, agora, "erro", f"não foi possível ler o arquivo: {str(erro)[:150]}")
    campos = mapear_colunas(colunas, candidato.portal)
    if campos is None:
        return Amostra(candidato, agora, "sem_colunas",
                       "o arquivo não tem colunas de logradouro, município e estado reconhecíveis",
                       n_linhas=len(linhas))
    enderecos = extrair_enderecos(colunas, linhas, campos, candidato.portal)
    escolhidos, unicos = sortear(enderecos, tamanho, semente=f"{candidato.portal.id}:{candidato.conjunto_id}")
    if not escolhidos:
        return Amostra(candidato, agora, "sem_enderecos", "nenhuma das linhas lidas tem endereço preenchido",
                       campos, len(linhas))
    return Amostra(candidato, agora, "ok", None, campos, len(linhas), unicos, escolhidos)


def amostrar_todos(candidatos: list[Candidato], sessao: requests.Session, trabalhadores: int = 8,
                   por_servidor: int = 2, intervalo: float = 0.5, tempo_maximo: float = 8 * 60,
                   respeitar_robots: bool = True) -> list[Amostra]:
    """Faz as amostras em paralelo, com no máximo `por_servidor` downloads simultâneos de cada servidor.

    As amostras voltam na ordem dos candidatos. As que não começaram dentro do `tempo_maximo` ficam de fora
    e entram numa próxima execução.
    """
    limites = LimitePorServidor(por_servidor, intervalo)
    robots = Robots(sessao) if respeitar_robots else None
    prazo = time.monotonic() + tempo_maximo
    agora = dt.datetime.now(dt.UTC)

    def tarefa(candidato: Candidato) -> Amostra | None:
        if time.monotonic() > prazo:
            return None
        if robots is not None and not robots.permite(candidato.url):
            return Amostra(candidato, agora, "erro", "o robots.txt do servidor não permite o acesso")
        with limites.usar(candidato.url):
            return amostrar(candidato, sessao, agora)

    # Intercala os servidores, para que um portal com muitos arquivos não deixe os outros esperando.
    por_servidor_: dict[str, list[int]] = {}
    for indice, candidato in enumerate(candidatos):
        por_servidor_.setdefault(servidor(candidato.url), []).append(indice)
    fila: list[int] = []
    grupos = list(por_servidor_.values())
    while any(grupos):
        for grupo in grupos:
            if grupo:
                fila.append(grupo.pop(0))
    resultados: dict[int, Amostra] = {}
    with ThreadPoolExecutor(max_workers=trabalhadores) as executor:
        futuros = {executor.submit(tarefa, candidatos[i]): i for i in fila}
        for futuro in as_completed(futuros):
            amostra = futuro.result()
            if amostra is not None:
                resultados[futuros[futuro]] = amostra
    if len(resultados) < len(candidatos):
        log.warning("endereços: %d amostras ficaram para a próxima execução (tempo máximo atingido)",
                    len(candidatos) - len(resultados))
    return [resultados[i] for i in sorted(resultados)]


# ---------------------------------------------------------------------------
# Geolocalização
# ---------------------------------------------------------------------------

Geolocalizador = Callable[[list[Endereco]], dict[int, dict]]


def geolocalizar_com_geocodebr(enderecos: list[Endereco]) -> dict[int, dict]:
    """Procura os endereços no CNEFE com o geocodebr. Devolve o resultado de cada um pela posição na lista.

    Na primeira vez, o geocodebr baixa as tabelas do CNEFE (cerca de 1,1 GB) para o cache dele.
    """
    import geocodebr  # pacote pesado: só é carregado quando há endereços para procurar

    colunas = {
        "id_endereco": pa.array(range(len(enderecos)), type=pa.int64()),
        "logradouro": pa.array([e.logradouro for e in enderecos], type=pa.string()),
        "municipio": pa.array([e.municipio for e in enderecos], type=pa.string()),
        "estado": pa.array([e.uf for e in enderecos], type=pa.string()),
    }
    opcionais = {"numero": "numero", "cep": "cep", "localidade": "bairro"}
    declarados: dict[str, str | None] = {}
    for coluna, atributo in opcionais.items():
        valores = [getattr(e, atributo) for e in enderecos]
        declarados[coluna] = coluna if any(valores) else None
        if declarados[coluna]:
            colunas[coluna] = pa.array(valores, type=pa.string())
    campos = geocodebr.definir_campos(estado="estado", municipio="municipio", logradouro="logradouro",
                                      numero=declarados["numero"], cep=declarados["cep"],
                                      localidade=declarados["localidade"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # avisos de desempenho do DuckDB e do Windows, sem efeito no resultado
        resultado = geocodebr.geocode(pa.table(colunas), campos_endereco=campos, resultado_completo=False,
                                      resolver_empates=True, verboso=False)
    nomes = ["id_endereco", "lat", "lon", "precisao", "tipo_resultado", "desvio_metros", "endereco_encontrado"]
    return {linha["id_endereco"]: linha for linha in resultado.select(nomes).to_pylist()}


def montar_linhas(amostras: list[Amostra], resultados: dict[int, dict]) -> tuple[list[dict], list[dict]]:
    """Linhas das tabelas amostras_enderecos e enderecos, com as distâncias até as coordenadas publicadas."""
    linhas_amostras, linhas_enderecos = [], []
    posicao = 0
    for amostra in amostras:
        candidato = amostra.candidato
        n_comparaveis = 0
        for endereco in amostra.enderecos:
            achado = resultados.get(posicao) or {}
            posicao += 1
            lat, lon = achado.get("lat"), achado.get("lon")
            lat_pub, lon_pub, distancia = comparar(endereco.publicada, lat, lon)
            n_comparaveis += lat_pub is not None
            desvio = achado.get("desvio_metros")
            linhas_enderecos.append({
                "portal": candidato.portal.id, "conjunto_id": candidato.conjunto_id,
                "recurso_id": candidato.recurso_id, "amostrado_em": amostra.amostrado_em, "linha": endereco.linha,
                "texto": endereco.texto, "logradouro": endereco.logradouro, "numero": endereco.numero,
                "bairro": endereco.bairro, "cep": endereco.cep, "municipio": endereco.municipio, "uf": endereco.uf,
                "lat": lat, "lon": lon, "precisao": achado.get("precisao"),
                "tipo_resultado": achado.get("tipo_resultado"),
                "desvio_metros": float(desvio) if desvio is not None else None,
                "endereco_encontrado": achado.get("endereco_encontrado"),
                "lat_publicada": lat_pub, "lon_publicada": lon_pub, "distancia_m": distancia,
            })
        linhas_amostras.append({
            "portal": candidato.portal.id, "conjunto_id": candidato.conjunto_id, "recurso_id": candidato.recurso_id,
            "url": candidato.url, "amostrado_em": amostra.amostrado_em, "resultado": amostra.resultado,
            "detalhe": amostra.detalhe, "campos": amostra.campos.descrever() if amostra.campos else None,
            "n_linhas": amostra.n_linhas, "n_enderecos": amostra.n_enderecos, "n_amostra": len(amostra.enderecos),
            "n_com_coordenadas": n_comparaveis, "versao_regras": VERSAO_REGRAS,
        })
    return linhas_amostras, linhas_enderecos


# ---------------------------------------------------------------------------
# Resumo para o painel
# ---------------------------------------------------------------------------

_SQL_RESUMO = """
SELECT {grupo}
       count(*)                                                                    AS n_amostra,
       avg(CASE WHEN precisao = 'numero' THEN 1.0 ELSE 0.0 END)                    AS pct_numero,
       avg(CASE WHEN precisao IN ('numero', 'numero_aproximado', 'logradouro') THEN 1.0 ELSE 0.0 END)
                                                                                   AS pct_rua,
       avg(CASE WHEN precisao IS NULL OR precisao = 'municipio' THEN 1.0 ELSE 0.0 END) AS pct_nao_localizado,
       count(*) FILTER (WHERE precisao = 'numero' AND distancia_m IS NOT NULL)     AS n_comparados,
       median(distancia_m) FILTER (WHERE precisao = 'numero')                      AS mediana_distancia,
       avg(CASE WHEN distancia_m <= 100 THEN 1.0 ELSE 0.0 END) FILTER (WHERE precisao = 'numero'
                                                                   AND distancia_m IS NOT NULL) AS pct_ate_100m,
       count(*) FILTER (WHERE numero IS NOT NULL)                                  AS n_com_numero,
       count(*) FILTER (WHERE lat_publicada IS NOT NULL)                           AS n_com_coordenadas,
       count(*) FILTER (WHERE tem_tipo)                                            AS n_com_tipo
FROM enderecos
{agrupar}
"""


def _dicionarios(cursor) -> list[dict]:
    nomes = [descricao[0] for descricao in cursor.description]
    return [dict(zip(nomes, linha, strict=True)) for linha in cursor.fetchall()]


def resumir_mapa(amostras: list[dict], enderecos: list[dict], avaliados: list[dict], nomes: dict[str, str]) -> dict:
    """Junta a amostra mais recente de cada conjunto ainda monitorado com os endereços dela.

    Devolve os totais, uma linha por conjunto (calculadas com DuckDB) e os pontos do mapa.
    """
    paginas = {(a["portal"], a["conjunto_id"]): a for a in avaliados}
    ultimas: dict[tuple[str, str], dict] = {}
    for amostra in amostras:
        chave = (amostra["portal"], amostra["conjunto_id"])
        if amostra["resultado"] != "ok" or chave not in paginas:
            continue
        if chave not in ultimas or amostra["amostrado_em"] > ultimas[chave]["amostrado_em"]:
            ultimas[chave] = amostra
    linhas = [e for e in enderecos
              if (e["portal"], e["conjunto_id"]) in ultimas
              and e["amostrado_em"] == ultimas[(e["portal"], e["conjunto_id"])]["amostrado_em"]]
    vazio = {"totais": {"n_conjuntos": 0, "n_amostra": 0}, "conjuntos": [], "pontos": [], "linhas": []}
    if not linhas:
        return vazio

    colunas = ("portal", "conjunto_id", "precisao", "distancia_m", "numero", "lat_publicada")
    tipos = pa.schema([("portal", pa.string()), ("conjunto_id", pa.string()), ("precisao", pa.string()),
                       ("distancia_m", pa.float64()), ("numero", pa.string()), ("lat_publicada", pa.float64()),
                       ("tem_tipo", pa.bool_())])
    tabela = pa.Table.from_pylist([{**{c: e[c] for c in colunas}, "tem_tipo": comeca_com_tipo(e["logradouro"] or "")}
                                   for e in linhas], schema=tipos)
    conexao = duckdb.connect()
    conexao.register("enderecos", tabela)
    totais = _dicionarios(conexao.execute(_SQL_RESUMO.format(grupo="", agrupar="")))[0]
    por_conjunto = _dicionarios(conexao.execute(_SQL_RESUMO.format(grupo="portal, conjunto_id,",
                                                                   agrupar="GROUP BY portal, conjunto_id")))
    conexao.close()

    conjuntos = []
    for linha in por_conjunto:
        chave = (linha["portal"], linha["conjunto_id"])
        amostra, avaliado = ultimas[chave], paginas[chave]
        conjuntos.append({
            **linha, "titulo": avaliado["titulo"], "url_pagina": avaliado["url_pagina"],
            "organizacao": avaliado.get("organizacao"), "portal_nome": nomes.get(linha["portal"], linha["portal"]),
            "amostrado_em": amostra["amostrado_em"], "n_linhas": amostra.get("n_linhas"),
            "n_enderecos": amostra.get("n_enderecos"), "sem_numero": linha["n_com_numero"] == 0,
            "sem_tipo": linha["n_com_tipo"] < 0.2 * linha["n_amostra"],
        })
    conjuntos.sort(key=lambda c: (c["portal_nome"], -c["pct_numero"], c["titulo"] or ""))
    indice = {(c["portal"], c["conjunto_id"]): i for i, c in enumerate(conjuntos)}
    ordem = list(PRECISOES)
    pontos = [
        [round(e["lat"], 5), round(e["lon"], 5), ordem.index(e["precisao"]), indice[(e["portal"], e["conjunto_id"])],
         e["texto"], f'{e["municipio"]} - {e["uf"]}', e["endereco_encontrado"],
         None if e["desvio_metros"] is None else int(e["desvio_metros"]),
         None if e["distancia_m"] is None else int(round(e["distancia_m"]))]
        for e in linhas if e["lat"] is not None and e["precisao"] in PRECISOES
    ]
    contagem = {p: 0 for p in [*PRECISOES, "nao_encontrado"]}
    for e in linhas:
        contagem[e["precisao"] if e["precisao"] in PRECISOES else "nao_encontrado"] += 1
    totais.update(n_conjuntos=len(conjuntos), por_precisao=contagem,
                  n_portais=len({c["portal"] for c in conjuntos}))
    titulos = {chave: paginas[chave]["titulo"] for chave in ultimas}
    publicas = [{**e, "titulo": titulos[(e["portal"], e["conjunto_id"])]} for e in linhas]
    return {"totais": totais, "conjuntos": conjuntos, "pontos": pontos, "linhas": publicas}
