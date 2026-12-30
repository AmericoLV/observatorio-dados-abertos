import datetime as dt
import json

from observatorio.config import Portal
from observatorio.indicadores import agregar, avaliar_conjunto
from observatorio.site import data_br, gerar, linha_do_tempo, numero, porcentagem

HOJE = dt.date(2026, 12, 31)


def test_formatacao_em_portugues():
    assert numero(12345) == "12.345"
    assert porcentagem(0.456) == "46%"
    assert porcentagem(None) == "Sem dados"
    assert data_br(dt.date(2026, 12, 31)) == "31/12/2026"
    assert data_br(None) == "Não informado"


def test_linha_do_tempo():
    assert linha_do_tempo([(HOJE, 50.0)]) is None
    svg = linha_do_tempo([(HOJE - dt.timedelta(days=1), 40.0), (HOJE, 60.0)])
    assert svg.startswith("<svg") and "polyline" in svg


def test_gerar_painel(tmp_path):
    portais = [Portal("p", "Portal P", "Órgão P", "Federal", "https://p.gov.br"),
               Portal("q", "Portal Q", "Órgão Q", "Municipal", "https://q.gov.br")]
    conjunto = {
        "portal": "p", "conjunto_id": "c1", "titulo": "Geração <diária>", "organizacao": "Org",
        "url_pagina": "https://p.gov.br/dataset/c1", "periodicidade": "mensal", "periodicidade_dias": 31,
        "data_arquivos": dt.datetime(2026, 12, 20, tzinfo=dt.UTC), "licenca_aberta": True, "formato_aberto": True,
        "estrelas": 3, "tem_descricao": True, "n_recursos": 3, "formatos": ["CSV"],
    }
    avaliados = [
        avaliar_conjunto(conjunto, {"nome": "a", "formato": "CSV", "url": "https://p.gov.br/a.csv"},
                         {"resultado": "ok", "verificado_em": dt.datetime(2026, 12, 31, tzinfo=dt.UTC)}, HOJE),
        avaliar_conjunto({**conjunto, "portal": "q", "conjunto_id": "c2", "titulo": "Outro"}, None, None, HOJE),
    ]
    por_portal, por_org = agregar(avaliados)
    historico = [{"data": HOJE, "portal": "p", "indice": 90.0}]
    eventos = [{"data": HOJE, "registrado_em": dt.datetime(2026, 12, 31, 10, tzinfo=dt.UTC), "portal": "p",
                "conjunto_id": "c1", "titulo": "Geração <diária>", "tipo": "colunas_mudaram",
                "detalhe": "entraram x"}]
    resumo = {"portais": {"p": {"conjuntos": 1}, "q": {"erro": "tempo esgotado"}}}
    gerar(tmp_path / "site", portais, avaliados, por_portal, por_org, historico, eventos, resumo,
          dt.datetime(2026, 12, 31, 10, 5, tzinfo=dt.UTC))

    site = tmp_path / "site"
    for nome in ("index.html", "conjuntos.html", "metodologia.html", "portal-p.html", "portal-q.html",
                 "assets/estilo.css", "assets/conjuntos.js", "dados/conjuntos.json", "dados/conjuntos.parquet",
                 "dados/conjuntos.csv", ".nojekyll"):
        assert (site / nome).exists(), nome
    inicio = (site / "index.html").read_text(encoding="utf-8")
    assert "Portal P" in inicio and "31/12/2026 às 07:05" in inicio
    assert "Geração &lt;diária&gt;" in inicio  # o texto vindo dos portais é escapado
    assert "tempo esgotado" in inicio  # a falha de coleta aparece no aviso
    dados = json.loads((site / "dados" / "conjuntos.json").read_text(encoding="utf-8"))
    assert len(dados["linhas"]) == 2 and "situacao" in dados["campos"]
