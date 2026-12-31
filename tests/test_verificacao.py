import datetime as dt
import json

import requests

from observatorio.verificacao import (
    URL_SGS,
    Alvo,
    classificar_excecao,
    classificar_status,
    escolher_alvos,
    intervalo_de_verificacao,
    verificar,
)


def test_classificar_status():
    assert classificar_status(200) == "ok"
    assert classificar_status(206) == "ok"
    assert classificar_status(404) == "quebrado"
    assert classificar_status(410) == "quebrado"
    assert classificar_status(503) == "erro_servidor"
    assert classificar_status(403) == "inconclusivo"
    assert classificar_status(429) == "inconclusivo"


def test_classificar_excecao():
    dns = requests.exceptions.ConnectionError("Failed to resolve 'x.gov.br' (NameResolutionError)")
    assert classificar_excecao(dns)[0] == "quebrado"
    assert classificar_excecao(requests.exceptions.ConnectTimeout("tempo"))[0] == "inconclusivo"
    assert classificar_excecao(requests.exceptions.SSLError("certificado"))[0] == "inconclusivo"
    assert classificar_excecao(requests.exceptions.ConnectionError("Connection reset"))[0] == "inconclusivo"
    assert classificar_excecao(requests.exceptions.MissingSchema("sem esquema"))[0] == "quebrado"
    assert classificar_excecao(requests.exceptions.TooManyRedirects("laço"))[0] == "inconclusivo"


def test_verificar_csv_no_ar_le_colunas_e_data_do_servidor(sessao_falsa):
    url = "https://x/dados.csv"
    sessao = sessao_falsa({url: b"ano;valor\n2026;1\n"}, tipos={url: "text/csv"})
    resultado = verificar(Alvo("p", "c1", "r1", url, "CSV"), sessao)
    assert resultado.resultado == "ok" and resultado.metodo == "RANGE"
    assert resultado.esquema.colunas == ["ano", "valor"]
    assert resultado.modificado_http == dt.datetime(2026, 12, 28, 10, tzinfo=dt.UTC)


def test_pagina_html_no_lugar_do_csv_conta_como_fora_do_ar(sessao_falsa):
    url = "https://x/dados.csv"
    sessao = sessao_falsa({url: b"<!DOCTYPE html><html><body>Erro</body></html>"}, tipos={url: "text/html"})
    resultado = verificar(Alvo("p", "c1", "r1", url, "CSV"), sessao)
    assert resultado.resultado == "quebrado"
    assert "HTML" in resultado.detalhe


def test_arquivo_inexistente_e_pdf_via_head(sessao_falsa):
    sessao = sessao_falsa({"https://x/manual.pdf": b"%PDF-1.4"})
    assert verificar(Alvo("p", "c1", "r1", "https://x/sumiu.csv", "CSV"), sessao).resultado == "quebrado"
    pdf = verificar(Alvo("p", "c2", "r2", "https://x/manual.pdf", "PDF"), sessao)
    assert pdf.resultado == "ok" and pdf.metodo == "HEAD"


def test_serie_do_sgs_traz_a_data_do_ultimo_valor(sessao_falsa):
    url = URL_SGS.format(codigo="433")
    sessao = sessao_falsa({url: json.dumps([{"data": "01/11/2026", "valor": "0.18"}]).encode()})
    resultado = verificar(Alvo("bcb", "c1", "r1", "https://api.bcb.gov.br/qualquer", "CSV", codigo_sgs="433"), sessao)
    assert resultado.resultado == "ok" and resultado.metodo == "SGS"
    assert resultado.ultimo_dado == dt.date(2026, 11, 1)


def test_recurso_sem_endereco():
    assert verificar(Alvo("p", "c1", "r1", None, "CSV"), None).resultado == "quebrado"


def test_intervalo_de_verificacao():
    assert intervalo_de_verificacao(1) == 1
    assert intervalo_de_verificacao(31) == 7
    assert intervalo_de_verificacao(None) == 7


def test_escolher_alvos_prioriza_nunca_verificados_e_respeita_o_intervalo():
    hoje = dt.date(2026, 12, 31)
    conjuntos = [
        {"portal": "p", "conjunto_id": "novo", "periodicidade_dias": 31},
        {"portal": "p", "conjunto_id": "ontem", "periodicidade_dias": 31},
        {"portal": "p", "conjunto_id": "diario", "periodicidade_dias": 1},
        {"portal": "p", "conjunto_id": "semana-passada", "periodicidade_dias": None},
        {"portal": "p", "conjunto_id": "mudou-url", "periodicidade_dias": 31},
    ]
    principais = {("p", c["conjunto_id"]): {"recurso_id": "r", "url": f"https://x/{c['conjunto_id']}.csv",
                                            "formato": "CSV"} for c in conjuntos}
    ultimas = {
        ("p", "ontem"): (hoje - dt.timedelta(days=1), "https://x/ontem.csv"),
        ("p", "diario"): (hoje - dt.timedelta(days=1), "https://x/diario.csv"),
        ("p", "semana-passada"): (hoje - dt.timedelta(days=9), "https://x/semana-passada.csv"),
        ("p", "mudou-url"): (hoje - dt.timedelta(days=1), "https://x/endereco-antigo.csv"),
    }
    escolhidos = [a.conjunto_id for a in escolher_alvos(conjuntos, principais, ultimas, hoje, limite=10)]
    assert "ontem" not in escolhidos
    assert set(escolhidos[:2]) == {"novo", "mudou-url"}
    assert set(escolhidos[2:]) == {"diario", "semana-passada"}
    assert len(escolher_alvos(conjuntos, principais, ultimas, hoje, limite=1)) == 1
