"""Converte os metadados do CKAN em registros padronizados de conjuntos e recursos.

Cada portal escreve periodicidade, formato e licença do seu jeito. Este módulo traduz
esses campos para categorias fixas, que permitem comparar os portais entre si.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import unicodedata
from urllib.parse import urlparse

from .config import Portal

# ---------------------------------------------------------------------------
# Texto e datas
# ---------------------------------------------------------------------------


def simplificar(texto: str) -> str:
    """Tira acentos, troca espaços repetidos por um só e passa para minúsculas."""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", texto).strip().lower()


def ler_data(valor) -> dt.datetime | None:
    """Lê uma data do CKAN (ISO 8601, sem fuso) como horário UTC."""
    if not valor or not isinstance(valor, str):
        return None
    try:
        data = dt.datetime.fromisoformat(valor.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if data.tzinfo is None:
        data = data.replace(tzinfo=dt.UTC)
    return data.astimezone(dt.UTC)


# ---------------------------------------------------------------------------
# Periodicidade
# ---------------------------------------------------------------------------

# Cada categoria com o intervalo esperado entre atualizações, em dias.
_PADROES_PERIODICIDADE: list[tuple[str, int, str]] = [
    ("diaria", 1, r"diari|todo dia|todos os dias|horari|de hora em hora|minuto|\bmin\b|vezes ao dia|tempo real"),
    ("semanal", 7, r"semana"),
    ("quinzenal", 15, r"quinzen"),
    ("mensal", 31, r"mensal|\bmes\b|\bmeses\b"),
    ("bimestral", 61, r"bimestr"),
    ("trimestral", 92, r"trimestr"),
    ("quadrimestral", 123, r"quadrimestr"),
    ("semestral", 183, r"semestr"),
    ("anual", 366, r"anual|\bano\b"),
]

ROTULOS_PERIODICIDADE = {
    "diaria": "Diária",
    "semanal": "Semanal",
    "quinzenal": "Quinzenal",
    "mensal": "Mensal",
    "bimestral": "Bimestral",
    "trimestral": "Trimestral",
    "quadrimestral": "Quadrimestral",
    "semestral": "Semestral",
    "anual": "Anual",
    "a_cada_n_dias": "A cada {dias} dias",
    "irregular": "Irregular",
    "nao_declarada": "Não declarada",
}

_CAMPOS_PERIODICIDADE = ("periodicidade", "frequencia", "frequency", "update_frequency", "accrualPeriodicity")


def normalizar_periodicidade(texto: str | None) -> tuple[str, int | None]:
    """Traduz o texto livre de periodicidade para (categoria, dias entre atualizações).

    Quando o texto cita mais de uma periodicidade ("Mensal e diária"), vale a mais longa,
    para não acusar atraso de quem cumpre a mais lenta. Textos como "sob demanda",
    "por evento" ou não reconhecidos viram "irregular", sem prazo esperado.
    """
    if not texto or not texto.strip():
        return "nao_declarada", None
    simples = simplificar(texto)
    numero = re.search(r"\b(\d{1,3})\s*dias\b", simples)
    if numero and int(numero.group(1)) > 0:
        return "a_cada_n_dias", int(numero.group(1))
    encontradas = [
        (categoria, dias) for categoria, dias, padrao in _PADROES_PERIODICIDADE if re.search(padrao, simples)
    ]
    if encontradas:
        return max(encontradas, key=lambda item: item[1])
    return "irregular", None


def rotulo_periodicidade(categoria: str, dias: int | None) -> str:
    return ROTULOS_PERIODICIDADE.get(categoria, "Não declarada").format(dias=dias)


def extrair_periodicidade(pacote: dict) -> str | None:
    """Procura a periodicidade nos campos do conjunto e nos campos extras."""
    for campo in _CAMPOS_PERIODICIDADE:
        valor = pacote.get(campo)
        if isinstance(valor, str) and valor.strip():
            return valor.strip()
    for extra in pacote.get("extras") or []:
        chave = simplificar(str(extra.get("key") or ""))
        valor = extra.get("value")
        if re.search(r"periodicidade|frequencia|schedule", chave) and isinstance(valor, str) and valor.strip():
            return valor.strip()
    return None


# ---------------------------------------------------------------------------
# Formatos e licenças
# ---------------------------------------------------------------------------

_SINONIMOS_FORMATO = {
    "CSV.ZIP": "ZIP",
    "XLSX E ODS": "XLSX",
    "SHAPEFILE": "SHP",
    "JSONLD": "JSON-LD",
    "HTM": "HTML",
    "JPG": "JPEG",
    "TIFF": "TIF",
    "MYSQL": "SQL",
    "ODATA": "ODATA",
}
_FORMATOS_VAGOS = {"", "DATA", "ID", "URL", "LINK", "FILE", "ARQUIVO", "OUTRO", "OUTROS"}
_EXTENSOES = {
    ".csv": "CSV", ".parquet": "PARQUET", ".json": "JSON", ".geojson": "GEOJSON", ".xml": "XML",
    ".zip": "ZIP", ".xlsx": "XLSX", ".xls": "XLS", ".ods": "ODS", ".pdf": "PDF", ".txt": "TXT",
    ".tsv": "TSV", ".shp": "SHP", ".kml": "KML", ".docx": "DOCX", ".doc": "DOC",
}

# Escala de abertura de Tim Berners-Lee, até a terceira estrela:
# 1 = licença aberta; 2 = formato estruturado; 3 = formato estruturado e não proprietário.
FORMATOS_ABERTOS = {
    "CSV", "TSV", "TXT", "JSON", "JSON-LD", "GEOJSON", "XML", "PARQUET", "ODS", "RDF", "KML", "GML", "ODATA",
}
FORMATOS_ESTRUTURADOS = FORMATOS_ABERTOS | {"XLS", "XLSX", "SHP", "DBF", "MDB", "SQL", "ZIP"}
FORMATOS_SEM_DADOS = {"HTML", "API", "WSDL", "LINK", "PDF", "DOC", "DOCX", "ODT", "JPEG", "PNG", "TIF", "PPT", "PPTX"}

LICENCAS_ABERTAS = {
    "cc-by", "cc-by-4.0", "cc-by-sa", "cc-by-sa-4.0", "cc-zero", "cc0", "cc0-1.0", "odc-odbl", "odc-by",
    "odc-pddl", "other-open", "other-pd", "other-at", "gfdl", "uk-ogl", "ogl-uk-3.0",
}

# Ordem de preferência do arquivo principal de um conjunto (menor = preferido).
_PRIORIDADE_FORMATO = {
    "PARQUET": 0, "CSV": 1, "TSV": 1, "JSON": 2, "GEOJSON": 2, "ODATA": 2, "XML": 3, "TXT": 3,
    "ODS": 4, "XLSX": 4, "XLS": 4, "ZIP": 5,
}


def extensao_da_url(url: str | None) -> str | None:
    if not url:
        return None
    caminho = urlparse(url).path.lower()
    for extensao, formato in _EXTENSOES.items():
        if caminho.endswith(extensao):
            return formato
    return None


def normalizar_formato(formato: str | None, url: str | None) -> str:
    """Padroniza o formato informado; se ele for vago, usa a extensão do endereço."""
    valor = (formato or "").strip().upper().lstrip(".")
    valor = _SINONIMOS_FORMATO.get(valor, valor)
    if valor in _FORMATOS_VAGOS:
        valor = extensao_da_url(url) or ("LINK" if url else "DESCONHECIDO")
    return valor


def licenca_e_aberta(licenca: str | None) -> bool:
    return bool(licenca) and licenca.strip().lower() in LICENCAS_ABERTAS


def estrelas(licenca_aberta: bool, formatos: set[str]) -> int:
    """Quantas estrelas, de 0 a 3, o conjunto tem na escala de abertura de dados."""
    if not licenca_aberta:
        return 0
    if formatos & FORMATOS_ABERTOS:
        return 3
    if formatos & FORMATOS_ESTRUTURADOS:
        return 2
    return 1


def tem_descricao(texto: str | None, minimo: int = 40) -> bool:
    """A descrição tem pelo menos `minimo` caracteres de texto, sem marcação HTML ou Markdown."""
    if not texto:
        return False
    limpo = re.sub(r"<[^>]+>|[#*_`>\[\]()-]", " ", texto)
    return len(re.sub(r"\s+", " ", limpo).strip()) >= minimo


# ---------------------------------------------------------------------------
# Conversão dos pacotes do CKAN
# ---------------------------------------------------------------------------

CAMPOS_CONJUNTO = [
    "portal", "conjunto_id", "nome", "titulo", "organizacao", "url_pagina", "licenca", "licenca_aberta",
    "tem_descricao", "periodicidade_texto", "periodicidade", "periodicidade_dias", "criado_em", "modificado_em",
    "data_arquivos", "n_recursos", "formatos", "estrelas", "formato_aberto", "codigo_sgs",
]
# Campos que, quando mudam, geram uma nova versão do conjunto no histórico.
CAMPOS_VERSIONADOS_CONJUNTO = [
    "nome", "titulo", "organizacao", "licenca", "tem_descricao", "periodicidade_texto", "data_arquivos",
    "n_recursos", "formatos", "codigo_sgs",
]
CAMPOS_RECURSO = [
    "portal", "conjunto_id", "recurso_id", "nome", "formato", "url", "criado_em", "modificado_em", "tamanho",
    "posicao",
]
CAMPOS_VERSIONADOS_RECURSO = ["nome", "formato", "url", "criado_em", "modificado_em", "tamanho"]


def calcular_hash(registro: dict, campos: list[str]) -> str:
    """Resumo dos campos versionados, para saber se algo mudou desde a última coleta."""
    valores = {campo: registro.get(campo) for campo in campos}
    texto = json.dumps(valores, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha1(texto.encode("utf-8")).hexdigest()


def _inteiro(valor) -> int | None:
    try:
        return int(valor) if valor not in (None, "") else None
    except (TypeError, ValueError):
        return None


def converter_pacote(portal: Portal, pacote: dict) -> tuple[dict, list[dict]]:
    """Converte um pacote do CKAN em um registro de conjunto e uma lista de registros de recursos."""
    recursos = []
    for posicao, bruto in enumerate(pacote.get("resources") or []):
        url = (bruto.get("url") or "").strip() or None
        recursos.append(
            {
                "portal": portal.id,
                "conjunto_id": pacote["id"],
                "recurso_id": bruto.get("id") or f"{pacote['id']}#{posicao}",
                "nome": (bruto.get("name") or "").strip() or None,
                "formato": normalizar_formato(bruto.get("format"), url),
                "url": url,
                "criado_em": ler_data(bruto.get("created")),
                "modificado_em": ler_data(bruto.get("last_modified")),
                "tamanho": _inteiro(bruto.get("size")),
                "posicao": posicao,
            }
        )

    com_url = [r for r in recursos if r["url"]]
    datas = [r["modificado_em"] or r["criado_em"] for r in com_url if r["modificado_em"] or r["criado_em"]]
    formatos = sorted({r["formato"] for r in recursos})
    licenca = (pacote.get("license_id") or "").strip() or None
    aberta = licenca_e_aberta(licenca)
    periodicidade_texto = extrair_periodicidade(pacote)
    categoria, dias = normalizar_periodicidade(periodicidade_texto)
    codigo_sgs = str(pacote.get("codigo_sgs") or "").strip()
    organizacao = (pacote.get("organization") or {}).get("title") or None

    conjunto = {
        "portal": portal.id,
        "conjunto_id": pacote["id"],
        "nome": pacote.get("name"),
        "titulo": (pacote.get("title") or pacote.get("name") or "").strip(),
        "organizacao": organizacao.strip() if organizacao else None,
        "url_pagina": f"{portal.url}/dataset/{pacote.get('name') or pacote['id']}",
        "licenca": licenca,
        "licenca_aberta": aberta,
        "tem_descricao": tem_descricao(pacote.get("notes")),
        "periodicidade_texto": periodicidade_texto,
        "periodicidade": categoria,
        "periodicidade_dias": dias,
        "criado_em": ler_data(pacote.get("metadata_created")),
        "modificado_em": ler_data(pacote.get("metadata_modified")),
        "data_arquivos": max(datas) if datas else None,
        "n_recursos": len(recursos),
        "formatos": formatos,
        "estrelas": estrelas(aberta, set(formatos)),
        "formato_aberto": bool(set(formatos) & FORMATOS_ABERTOS),
        "codigo_sgs": codigo_sgs if codigo_sgs.isdigit() else None,
    }
    return conjunto, recursos


def escolher_principal(recursos: list[dict]) -> dict | None:
    """Escolhe o arquivo que representa o conjunto: o mais recente, de preferência um arquivo de dados.

    Entre arquivos do mesmo dia, ganha o formato mais fácil de ler por programas
    (Parquet, depois CSV, depois JSON...). Páginas HTML, PDFs e documentação de API só
    entram quando o conjunto não tem outra coisa.
    """
    com_url = [r for r in recursos if r.get("url") and r["url"].lower().startswith(("http://", "https://"))]
    if not com_url:
        return recursos[0] if recursos else None
    dados = [r for r in com_url if r["formato"] not in FORMATOS_SEM_DADOS] or com_url
    minimo = dt.datetime.min.replace(tzinfo=dt.UTC)

    def chave(recurso: dict):
        data = recurso.get("modificado_em") or recurso.get("criado_em")
        dia = data.date() if data else dt.date.min
        return (
            dia,
            -_PRIORIDADE_FORMATO.get(recurso["formato"], 9),
            recurso.get("criado_em") or minimo,
            -(recurso.get("posicao") or 0),
        )

    return max(dados, key=chave)
