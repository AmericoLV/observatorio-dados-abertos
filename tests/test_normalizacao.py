import datetime as dt

import pytest

from observatorio.normalizacao import (
    converter_pacote,
    escolher_principal,
    estrelas,
    extrair_periodicidade,
    licenca_e_aberta,
    normalizar_formato,
    normalizar_periodicidade,
    rotulo_periodicidade,
    tem_descricao,
)


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("Diariamento, as 12h e 19h", ("diaria", 1)),  # erro de digitação real do ONS
        ("Diariamente de 15 em 15 min", ("diaria", 1)),
        ("Diário", ("diaria", 1)),
        ("Semanal", ("semanal", 7)),
        ("Quinzenal", ("quinzenal", 15)),
        ("mensal", ("mensal", 31)),
        ("até dia 15 do mês subsequente", ("mensal", 31)),
        ("Trimestral", ("trimestral", 92)),
        ("Semestral (fevereiro e agosto)", ("semestral", 183)),
        ("Anual", ("anual", 366)),
        ("Mensal e diária", ("mensal", 31)),  # vale a mais longa
        ("Trimestral ou Semestral", ("semestral", 183)),
        ("45 dias", ("a_cada_n_dias", 45)),
        ("Sob demanda", ("irregular", None)),
        ("por evento", ("irregular", None)),
        ("estática", ("irregular", None)),
        ("Lei 13.506, de 13 de novembro de 2017", ("irregular", None)),
        ("", ("nao_declarada", None)),
        (None, ("nao_declarada", None)),
    ],
)
def test_normalizar_periodicidade(texto, esperado):
    assert normalizar_periodicidade(texto) == esperado


def test_rotulos_de_periodicidade():
    assert rotulo_periodicidade("mensal", 31) == "Mensal"
    assert rotulo_periodicidade("a_cada_n_dias", 45) == "A cada 45 dias"
    assert rotulo_periodicidade("nao_declarada", None) == "Não declarada"


def test_extrair_periodicidade_de_campo_e_de_extra_com_espaco_estranho():
    assert extrair_periodicidade({"periodicidade": " Mensal "}) == "Mensal"
    pacote = {"extras": [{"key": "Periodicidade de atualização\xa0", "value": "Semanal"}]}
    assert extrair_periodicidade(pacote) == "Semanal"
    ons = {"extras": [{"key": "Schedule de Atualização", "value": "Diariamente"}]}
    assert extrair_periodicidade(ons) == "Diariamente"
    assert extrair_periodicidade({"extras": [{"key": "Contato", "value": "x"}]}) is None


@pytest.mark.parametrize(
    ("formato", "url", "esperado"),
    [
        ("csv", None, "CSV"),
        (".Parquet", None, "PARQUET"),
        ("", "https://x.gov.br/a/arquivo.parquet", "PARQUET"),
        ("LINK", "https://x.gov.br/a/dados.csv?download=1", "CSV"),
        ("LINK", "https://x.gov.br/pagina", "LINK"),
        ("XLSX e ODS", None, "XLSX"),
        ("", None, "DESCONHECIDO"),
    ],
)
def test_normalizar_formato(formato, url, esperado):
    assert normalizar_formato(formato, url) == esperado


def test_licencas_e_estrelas():
    assert licenca_e_aberta("CC-BY-4.0")
    assert licenca_e_aberta("odc-odbl")
    assert not licenca_e_aberta("cc-nc")
    assert not licenca_e_aberta("notspecified")
    assert not licenca_e_aberta(None)
    assert estrelas(False, {"CSV"}) == 0
    assert estrelas(True, {"PDF"}) == 1
    assert estrelas(True, {"XLSX", "PDF"}) == 2
    assert estrelas(True, {"XLSX", "CSV"}) == 3


def test_tem_descricao_ignora_marcacao():
    assert not tem_descricao("<p>Dados</p>")
    assert tem_descricao("Registro diário das operações de todas as usinas do sistema interligado.")


def _recurso(id_, formato, url, criado, modificado=None, posicao=0):
    return {"id": id_, "format": formato, "url": url, "created": criado, "last_modified": modificado,
            "name": id_, "size": "10"}


def test_converter_pacote(portal):
    pacote = {
        "id": "abc", "name": "geracao", "title": "Geração", "license_id": "cc-by", "notes": "x" * 50,
        "metadata_created": "2024-01-01T10:00:00", "metadata_modified": "2026-12-30T22:41:32.511618",
        "organization": {"title": "ONS"}, "extras": [{"key": "Schedule de Atualização", "value": "Diariamente"}],
        "resources": [
            _recurso("r1", "CSV", "https://x/a.csv", "2026-12-01T00:00:00", "2026-12-30T10:00:00"),
            _recurso("r2", "PDF", "https://x/dic.pdf", "2024-01-01T00:00:00"),
        ],
    }
    conjunto, recursos = converter_pacote(portal, pacote)
    assert conjunto["url_pagina"] == "https://dados.exemplo.gov.br/dataset/geracao"
    assert conjunto["periodicidade"] == "diaria" and conjunto["periodicidade_dias"] == 1
    assert conjunto["data_arquivos"] == dt.datetime(2026, 12, 30, 10, tzinfo=dt.UTC)
    assert conjunto["formatos"] == ["CSV", "PDF"]
    assert conjunto["estrelas"] == 3 and conjunto["formato_aberto"] and conjunto["licenca_aberta"]
    assert conjunto["modificado_em"].tzinfo is not None
    assert [r["recurso_id"] for r in recursos] == ["r1", "r2"]
    assert recursos[0]["tamanho"] == 10


def test_escolher_principal_prefere_o_mais_novo_e_parquet():
    base = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)

    def r(rid, formato, dias_criacao, dias_modificacao=None, posicao=0):
        return {"recurso_id": rid, "formato": formato, "url": f"https://x/{rid}",
                "criado_em": base + dt.timedelta(days=dias_criacao),
                "modificado_em": base + dt.timedelta(days=dias_modificacao) if dias_modificacao is not None else None,
                "posicao": posicao}

    recursos = [
        r("nov-csv", "CSV", -30, 29), r("nov-parquet", "PARQUET", -30, 29),
        r("dez-csv", "CSV", 0, 29), r("dez-parquet", "PARQUET", 0, 29), r("dicionario", "PDF", 40),
    ]
    assert escolher_principal(recursos)["recurso_id"] == "dez-parquet"
    assert escolher_principal([r("so-pdf", "PDF", 0)])["recurso_id"] == "so-pdf"
    assert escolher_principal([]) is None
