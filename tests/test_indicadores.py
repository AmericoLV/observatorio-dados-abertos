import datetime as dt

import pytest

from observatorio.indicadores import agregar, avaliar_conjunto, data_de_atualizacao, indice, limite_de_dias

HOJE = dt.date(2026, 12, 31)


def _conjunto(**extra) -> dict:
    base = {
        "portal": "p", "conjunto_id": "c", "titulo": "Conjunto", "organizacao": "Org", "url_pagina": "https://x",
        "periodicidade": "mensal", "periodicidade_dias": 31, "periodicidade_texto": "Mensal",
        "data_arquivos": dt.datetime(2026, 12, 20, 12, tzinfo=dt.UTC),
        "modificado_em": dt.datetime(2026, 12, 29, 12, tzinfo=dt.UTC), "licenca": "cc-by", "licenca_aberta": True,
        "formato_aberto": True, "estrelas": 3, "tem_descricao": True, "n_recursos": 2, "formatos": ["CSV"],
    }
    return {**base, **extra}


@pytest.mark.parametrize(
    ("dias", "fonte", "esperado"),
    [(1, "servidor", 4), (7, "portal", 14), (31, "portal", 62), (366, "portal", 732), (1, "sgs", 7), (31, "sgs", 93)],
)
def test_limite_de_dias(dias, fonte, esperado):
    assert limite_de_dias(dias, fonte) == esperado


def test_ordem_das_evidencias_de_atualizacao():
    principal = {"url": "https://x/a.csv"}
    verificacao = {"url": "https://x/a.csv", "modificado_http": dt.datetime(2026, 11, 1, 12, tzinfo=dt.UTC),
                   "verificado_em": dt.datetime(2026, 12, 25, 12, tzinfo=dt.UTC)}
    conjunto = _conjunto(data_arquivos=dt.datetime(2026, 12, 20, 12, tzinfo=dt.UTC))
    # O servidor diz que o arquivo é de novembro, embora o portal registre dezembro: vale o servidor.
    assert data_de_atualizacao(conjunto, principal, verificacao) == (dt.date(2026, 11, 1), "servidor")
    # Se o portal registrou um arquivo depois da verificação, vale o portal.
    novo = _conjunto(data_arquivos=dt.datetime(2026, 12, 28, 12, tzinfo=dt.UTC))
    assert data_de_atualizacao(novo, principal, verificacao) == (dt.date(2026, 12, 28), "portal")
    # Série do SGS: vale a data do último valor.
    assert data_de_atualizacao(conjunto, principal, {"ultimo_dado": dt.date(2026, 11, 1)})[1] == "sgs"
    # Sem verificação nem arquivos: metadados.
    assert data_de_atualizacao(_conjunto(data_arquivos=None), None, None) == (dt.date(2026, 12, 29), "metadados")
    # API (sem extensão de arquivo): a data de cadastro do endereço não conta; vale a mais recente.
    api = {"url": "https://olinda.bcb.gov.br/olinda/servico/SPI/versao/v1/odata/PixLiquidacoes", "formato": "ODATA"}
    assert data_de_atualizacao(_conjunto(data_arquivos=dt.datetime(2020, 1, 1, tzinfo=dt.UTC)), api, None) == (
        dt.date(2026, 12, 29), "metadados")
    # Série do SGS ainda não verificada: também vale a data mais recente do portal.
    assert data_de_atualizacao(_conjunto(codigo_sgs="433"), principal, None)[1] == "metadados"


def test_situacoes_de_atualizacao():
    em_dia = avaliar_conjunto(_conjunto(), None, None, HOJE)
    assert em_dia["situacao"] == "em_dia" and em_dia["atualizado"] and em_dia["dias_sem_atualizacao"] == 11
    antigo = dt.datetime(2026, 9, 1, tzinfo=dt.UTC)
    atrasado = avaliar_conjunto(_conjunto(data_arquivos=antigo), None, None, HOJE)
    assert atrasado["situacao"] == "atrasado" and not atrasado["atualizado"]
    sem = avaliar_conjunto(_conjunto(periodicidade="nao_declarada", periodicidade_dias=None, data_arquivos=antigo),
                           None, None, HOJE)
    assert sem["situacao"] == "sem_periodicidade" and sem["atualizado"]  # menos de 12 meses
    assert not sem["documentado"]


def test_resultado_abertura_e_estrelas():
    fora = avaliar_conjunto(_conjunto(), None, {"resultado": "quebrado", "verificado_em": dt.datetime(
        2026, 12, 30, tzinfo=dt.UTC)}, HOJE)
    assert fora["no_ar"] is False and fora["verificado_7d"]
    inconclusivo = avaliar_conjunto(_conjunto(), None, {"resultado": "inconclusivo"}, HOJE)
    assert inconclusivo["no_ar"] is None
    zip_com_csv = avaliar_conjunto(_conjunto(formato_aberto=False, estrelas=2), None,
                                   {"resultado": "ok", "esquema_tipo": "zip"}, HOJE)
    assert zip_com_csv["formato_aberto"] and zip_com_csv["estrelas"] == 3 and zip_com_csv["aberto"]
    fechada = avaliar_conjunto(_conjunto(licenca_aberta=False), None, None, HOJE)
    assert fechada["estrelas"] == 0 and not fechada["aberto"]


def test_agregar_e_indice():
    avaliados = [
        avaliar_conjunto(_conjunto(conjunto_id="1"), None, {"resultado": "ok"}, HOJE),
        avaliar_conjunto(_conjunto(conjunto_id="2", data_arquivos=dt.datetime(2025, 1, 1, tzinfo=dt.UTC)), None,
                         {"resultado": "quebrado"}, HOJE),
        avaliar_conjunto(_conjunto(portal="q", conjunto_id="3"), None, None, HOJE),
    ]
    por_portal, por_org = agregar(avaliados)
    p = next(x for x in por_portal if x["portal"] == "p")
    assert p["n_conjuntos"] == 2 and p["pct_atualizado"] == 0.5 and p["pct_no_ar"] == 0.5
    assert p["n_fora_do_ar"] == 1 and p["n_atrasados"] == 1
    assert p["indice"] == indice(p) == 75.0
    q = next(x for x in por_portal if x["portal"] == "q")
    assert q["pct_no_ar"] is None and q["indice"] == 100.0  # sem verificação, o índice usa três dimensões
    assert len(por_org) == 2
