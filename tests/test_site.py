import datetime as dt
import json
import xml.etree.ElementTree as ET

import pytest

from observatorio.config import URL_PAINEL, Portal
from observatorio.indicadores import agregar, avaliar_conjunto
from observatorio.site import (
    caminho_conjunto,
    data_br,
    data_hora,
    escrever_feed,
    evento_falso,
    gerar,
    linha_do_tempo,
    montar_esquemas,
    montar_versoes,
    numero,
    porcentagem,
    tamanho,
)

HOJE = dt.date(2026, 12, 31)
ONTEM = dt.date(2026, 12, 30)
HOJE_UTC = dt.datetime(2026, 12, 31, 10, 5, tzinfo=dt.UTC)


def test_formatacao_em_portugues():
    assert numero(12345) == "12.345"
    assert porcentagem(0.456) == "46%"
    assert porcentagem(None) == "Sem dados"
    assert data_br(dt.date(2026, 12, 31)) == "31/12/2026"
    assert data_br(None) == "Não informado"
    assert tamanho(1536) == "1,5 KB" and tamanho(3 * 1024 ** 2) == "3,0 MB" and tamanho(10) == "10 bytes"
    assert data_hora(dt.datetime(2026, 12, 31, 10, 5, tzinfo=dt.UTC)) == "31/12/2026 07:05"


def test_caminho_da_pagina_de_cada_conjunto():
    assert caminho_conjunto("pbh", "6cec580c-a3f2-404a") == "conjunto/pbh/6cec580c-a3f2-404a.html"
    estranho = caminho_conjunto("pbh", "../../etc/passwd")  # um id que não serve como nome de arquivo
    assert estranho.startswith("conjunto/pbh/") and ".." not in estranho and estranho.endswith(".html")


@pytest.mark.parametrize("detalhe, falso", [
    ("entraram \x1f\x8b\x08\x00\ufffd; saíram \x03k", True),  # bytes de um .gz lidos como texto
    ("entraram data, valor; saíram data:string, valor:double", True),  # só passou de Parquet para CSV
    ("entraram valor:double; saíram valor:int64", False),  # o tipo mudou de verdade, num Parquet
    ("entraram LOGRADOURO; saíram ENDERECO", False),
    ("a ordem ou o tipo das colunas mudou", False),
])
def test_eventos_de_colunas_registrados_por_engano(detalhe, falso):
    assert evento_falso({"tipo": "colunas_mudaram", "detalhe": detalhe}) is falso
    assert evento_falso({"tipo": "arquivo_fora_do_ar", "detalhe": detalhe}) is False


def test_feed_sem_caracteres_proibidos_no_xml(tmp_path):
    evento = {"data": HOJE, "registrado_em": dt.datetime(2026, 12, 31, 10, tzinfo=dt.UTC), "portal": "p",
              "portal_nome": "Portal P", "conjunto_id": "c1", "titulo": "Escolas\x0b municipais",
              "tipo": "conjunto_novo", "detalhe": None, "url_pagina": "https://p.gov.br/dataset/c1",
              "pagina": "conjunto/p/c1.html"}
    escrever_feed(tmp_path / "feed.xml", "Mudanças", "Teste", URL_PAINEL, [evento], HOJE_UTC)
    item = ET.parse(tmp_path / "feed.xml").getroot().find("channel/item")  # um caractere de controle quebraria aqui
    assert item.findtext("title") == "Conjunto novo: Escolas municipais (Portal P)"


def test_colunas_ilegiveis_ficam_fora_da_pagina():
    momento = dt.datetime(2026, 12, 30, 10, tzinfo=dt.UTC)
    esquemas = montar_esquemas([
        {"verificado_em": momento, "tipo": "csv", "colunas": ["\x1f\x8b\x08\x00\ufffd"], "n_colunas": 1},
        {"verificado_em": momento + dt.timedelta(days=1), "tipo": "csv", "colunas": ["ano", "valor"], "n_colunas": 2},
    ])
    assert [e["colunas"] for e in esquemas] == [["ano", "valor"]] and esquemas[0]["mudanca"] is None


def test_versoes_mostram_o_que_mudou():
    versoes = montar_versoes([
        {"valido_de": HOJE, "valido_ate": None, "atual": True, "hash_atributos": "b" * 40, "titulo": "Escolas 2026",
         "n_recursos": 3, "formatos": ["CSV", "JSON"]},
        {"valido_de": ONTEM, "valido_ate": HOJE, "atual": False, "hash_atributos": "a" * 40, "titulo": "Escolas",
         "n_recursos": 2, "formatos": ["CSV"]},
    ])
    assert [v["atual"] for v in versoes] == [True, False]  # a mais nova primeiro
    assert versoes[1]["primeira"] and versoes[0]["hash"] == "b" * 10
    assert {(m["campo"], m["antes"], m["depois"]) for m in versoes[0]["mudancas"]} == {
        ("Título", "Escolas", "Escolas 2026"), ("Número de arquivos", "2", "3"), ("Formatos", "CSV", "CSV, JSON")}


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
    # Sem amostras de endereços, a página do mapa existe e explica por que está vazia.
    assert "ainda não foram feitas" in (site / "mapa.html").read_text(encoding="utf-8")
    assert 'href="mapa.html"' in inicio


def test_gerar_painel_com_mapa(tmp_path):
    portais = [Portal("p", "Portal P", "Órgão P", "Municipal", "https://p.gov.br", uf="MG", municipio="Belo Horizonte")]
    conjunto = {"portal": "p", "conjunto_id": "c1", "titulo": "Escolas <municipais>", "organizacao": "Org",
                "url_pagina": "https://p.gov.br/dataset/c1", "n_recursos": 1, "formatos": ["CSV"]}
    avaliados = [avaliar_conjunto(conjunto, None, None, HOJE)]
    por_portal, por_org = agregar(avaliados)
    amostrado = dt.datetime(2026, 12, 31, 10, tzinfo=dt.UTC)
    mapa = {
        "totais": {"n_conjuntos": 1, "n_portais": 1, "n_amostra": 2, "pct_numero": 0.5, "pct_rua": 0.5,
                   "pct_nao_localizado": 0.5, "n_comparados": 1, "mediana_distancia": 12.0,
                   "por_precisao": {"numero": 1, "numero_aproximado": 0, "logradouro": 0, "cep": 0, "localidade": 0,
                                    "municipio": 0, "nao_encontrado": 1}},
        "conjuntos": [{"portal": "p", "portal_nome": "Portal P", "conjunto_id": "c1", "titulo": "Escolas <municipais>",
                       "url_pagina": "https://p.gov.br/dataset/c1", "amostrado_em": amostrado, "n_amostra": 2,
                       "pct_numero": 0.5, "pct_rua": 0.5, "pct_nao_localizado": 0.5, "n_comparados": 1,
                       "mediana_distancia": 1520.0, "n_com_coordenadas": 1, "sem_numero": False}],
        "pontos": [[-19.9191, -43.9386, 0, 0, "RUA DA BAHIA, 1148", "Belo Horizonte - MG",
                    "RUA DA BAHIA, 1148 - CENTRO, BELO HORIZONTE - MG", 6, 12]],
        "linhas": [{"portal": "p", "titulo": "Escolas <municipais>", "conjunto_id": "c1", "amostrado_em": amostrado,
                    "linha": 2, "texto": "RUA DA BAHIA, 1148", "municipio": "Belo Horizonte", "uf": "MG",
                    "lat": -19.9191, "lon": -43.9386, "precisao": "numero", "tipo_resultado": "dn03",
                    "desvio_metros": 6.0, "endereco_encontrado": "RUA DA BAHIA, 1148", "lat_publicada": -19.9190,
                    "lon_publicada": -43.9386, "distancia_m": 12.0}],
    }
    gerar(tmp_path / "site", portais, avaliados, por_portal, por_org, [], [], {"portais": {}},
          dt.datetime(2026, 12, 31, 10, 5, tzinfo=dt.UTC), mapa=mapa)

    site = tmp_path / "site"
    pagina = (site / "mapa.html").read_text(encoding="utf-8")
    assert "Escolas &lt;municipais&gt;" in pagina and "1,5 km" in pagina and "12 m" in pagina
    assert 'aria-current="page">Mapa' in pagina and "assets/leaflet.js" in pagina
    for nome in ("assets/leaflet.js", "assets/leaflet.css", "assets/mapa.js", "dados/enderecos.csv",
                 "dados/enderecos.parquet"):
        assert (site / nome).exists(), nome
    dados = json.loads((site / "dados" / "enderecos.json").read_text(encoding="utf-8"))
    assert dados["precisoes"][0] == "numero" and dados["conjuntos"][0][3] == "Escolas <municipais>"
    assert dados["pontos"] == mapa["pontos"]
    assert "2026-12-31T10:00:00+00:00" in (site / "dados" / "enderecos.csv").read_text(encoding="utf-8-sig")


def test_paginas_dos_conjuntos_e_feeds(tmp_path):
    portais = [Portal("p", "Portal P", "Órgão P", "Municipal", "https://p.gov.br")]
    url = "https://p.gov.br/escolas.csv"
    conjunto = {"portal": "p", "conjunto_id": "c1", "titulo": "Escolas <municipais>", "organizacao": "Educação",
                "url_pagina": "https://p.gov.br/dataset/escolas", "periodicidade": "mensal", "periodicidade_dias": 31,
                "data_arquivos": dt.datetime(2026, 12, 20, tzinfo=dt.UTC), "licenca": "cc-by", "licenca_aberta": True,
                "formato_aberto": True, "tem_descricao": True, "n_recursos": 2, "formatos": ["CSV"]}
    verificado = dt.datetime(2026, 12, 31, 10, tzinfo=dt.UTC)
    avaliados = [avaliar_conjunto(conjunto, {"nome": "Escolas 2026", "formato": "CSV", "url": url},
                                  {"resultado": "ok", "verificado_em": verificado, "url": url, "status_http": 206},
                                  HOJE)]
    por_portal, por_org = agregar(avaliados)
    versao = {"portal": "p", "conjunto_id": "c1", "organizacao": "Educação", "n_recursos": 2, "formatos": ["CSV"]}
    recurso = {"portal": "p", "conjunto_id": "c1", "nome": "Escolas 2026", "formato": "CSV", "url": url,
               "criado_em": None, "modificado_em": dt.datetime(2026, 12, 20, tzinfo=dt.UTC)}
    historicos = {
        ("p", "c1"): {
            "versoes": [{**versao, "titulo": "Escolas", "valido_de": ONTEM, "valido_ate": HOJE, "atual": False,
                         "hash_atributos": "1" * 40},
                        {**versao, "titulo": "Escolas <municipais>", "valido_de": HOJE, "valido_ate": None,
                         "atual": True, "hash_atributos": "2" * 40}],
            "recursos": [{**recurso, "recurso_id": "r1", "valido_de": ONTEM, "valido_ate": HOJE, "atual": False},
                         {**recurso, "recurso_id": "r1", "valido_de": HOJE, "valido_ate": None, "atual": True},
                         {**recurso, "recurso_id": "r2", "nome": "Dicionário", "url": "https://p.gov.br/d.pdf",
                          "formato": "PDF", "valido_de": ONTEM, "valido_ate": HOJE, "atual": False}],
            "verificacoes": [{"url": url, "verificado_em": verificado, "resultado": "ok", "status_http": 206,
                              "tempo_ms": 420, "tamanho_bytes": 2 * 1024 ** 2, "modificado_http": verificado,
                              "detalhe": None}],
            "esquemas": [{"verificado_em": verificado - dt.timedelta(days=1), "tipo": "csv", "membro": None,
                          "colunas": ["ID", "NOME"], "n_colunas": 2},
                         {"verificado_em": verificado, "tipo": "csv", "membro": None,
                          "colunas": ["ID", "NOME", "LOGRADOURO"], "n_colunas": 3}],
            "eventos": [{"data": HOJE, "registrado_em": verificado, "tipo": "colunas_mudaram",
                         "detalhe": "entraram LOGRADOURO"}],
        },
        # Um conjunto que saiu do portal: só tem a versão fechada.
        ("p", "c9"): {"versoes": [{**versao, "conjunto_id": "c9", "titulo": "Antigo", "valido_de": ONTEM,
                                   "valido_ate": HOJE, "atual": False, "hash_atributos": "9" * 40,
                                   "url_pagina": "https://p.gov.br/dataset/antigo"}],
                      "recursos": [], "verificacoes": [], "esquemas": [], "eventos": []},
    }
    eventos = [{"data": HOJE, "registrado_em": verificado, "portal": "p", "conjunto_id": "c1",
                "titulo": "Escolas <municipais>", "tipo": "colunas_mudaram", "detalhe": "entraram LOGRADOURO"},
               {"data": HOJE, "registrado_em": verificado, "portal": "p", "conjunto_id": "c9", "titulo": "Antigo",
                "tipo": "conjunto_removido", "detalhe": None}]
    gerar(tmp_path / "site", portais, avaliados, por_portal, por_org, [], eventos, {"portais": {}},
          dt.datetime(2026, 12, 31, 10, 5, tzinfo=dt.UTC), historicos=historicos)

    site = tmp_path / "site"
    pagina = (site / "conjunto" / "p" / "c1.html").read_text(encoding="utf-8")
    assert "Escolas &lt;municipais&gt;" in pagina and 'href="../../assets/estilo.css"' in pagina
    assert "Título:</strong> Escolas → Escolas &lt;municipais&gt;" in pagina  # a mudança entre as versões
    assert "Versão atual" in pagina and "2,0 MB" in pagina and "31/12/2026 07:00" in pagina
    assert "entraram LOGRADOURO" in pagina and "https://p.gov.br/dataset/escolas" in pagina
    assert "1 removido" in pagina and 'aria-current="page">Conjuntos' in pagina
    removido = (site / "conjunto" / "p" / "c9.html").read_text(encoding="utf-8")
    assert "saiu do portal em 31/12/2026" in removido and "Antigo" in removido
    assert 'href="conjunto/p/c1.html"' in (site / "index.html").read_text(encoding="utf-8")
    dados = json.loads((site / "dados" / "conjuntos.json").read_text(encoding="utf-8"))
    assert dados["linhas"][0][dados["campos"].index("pagina")] == "conjunto/p/c1.html"

    canal = ET.parse(site / "feed.xml").getroot().find("channel")
    itens = canal.findall("item")
    assert canal.findtext("language") == "pt-BR" and len(itens) == 2
    assert itens[0].findtext("link").startswith(URL_PAINEL + "conjunto/p/")
    assert {i.findtext("title") for i in itens} == {"Colunas mudaram: Escolas <municipais> (Portal P)",
                                                    "Conjunto removido: Antigo (Portal P)"}
    assert itens[0].findtext("pubDate") == "Thu, 31 Dec 2026 10:00:00 GMT"
    assert itens[0].find("guid").get("isPermaLink") == "false"
    assert len(ET.parse(site / "feed-p.xml").getroot().find("channel").findall("item")) == 2
