import datetime as dt
import io
import zipfile

import pytest

from observatorio import enderecos as e
from observatorio.config import Portal
from observatorio.lakehouse import Lakehouse

PBH = Portal("pbh", "Belo Horizonte", "Prefeitura", "Municipal", "https://dados.pbh.gov.br", uf="MG",
             municipio="Belo Horizonte")
MG = Portal("mg", "Minas Gerais", "Governo de MG", "Estadual", "https://dados.mg.gov.br", uf="MG")
CVM = Portal("cvm", "CVM", "Comissão de Valores Mobiliários", "Federal", "https://dados.cvm.gov.br")
HOJE = dt.date(2026, 12, 31)
AGORA = dt.datetime(2026, 12, 31, 10, tzinfo=dt.UTC)


# Colunas -------------------------------------------------------------------------------------

def test_colunas_da_prefeitura_usam_o_municipio_do_portal():
    campos = e.mapear_colunas(["ID_EQ_CT", "NOME", "TIPO_LOGRADOURO", "LOGRADOURO", "NUMERO", "COMPLEMENTO",
                               "NOME_BAIRRO_POPULAR", "GEOMETRIA"], PBH)
    assert (campos.logradouro, campos.tipo_logradouro, campos.numero, campos.bairro, campos.geometria) == (
        "LOGRADOURO", "TIPO_LOGRADOURO", "NUMERO", "NOME_BAIRRO_POPULAR", "GEOMETRIA")
    assert campos.municipio is None and campos.uf is None and campos.tem_coordenadas


def test_colunas_da_cvm_ignoram_o_endereco_do_responsavel():
    campos = e.mapear_colunas(["CNPJ_CIA", "LOGRADOURO_RESP", "LOGRADOURO", "COMPL", "BAIRRO", "MUN", "UF", "CEP",
                               "BAIRRO_RESP", "UF_RESP", "CEP_RESP"], CVM)
    assert campos.descrever() == ["logradouro=LOGRADOURO", "complemento=COMPL", "bairro=BAIRRO", "cep=CEP",
                                  "municipio=MUN", "uf=UF"]


def test_colunas_com_espacos_e_acentos():
    campos = e.mapear_colunas(["Protocolo", "Nome Logradouro", "Número Logradouro", "Bairro"], PBH)
    assert (campos.logradouro, campos.numero, campos.bairro) == ("Nome Logradouro", "Número Logradouro", "Bairro")


@pytest.mark.parametrize("colunas, portal", [
    (["LOGRADOURO", "MUN"], CVM),  # portal federal sem coluna de UF
    (["ID", "NOME", "BAIRRO"], PBH),  # sem logradouro
    (["NOME", "ENDERECO_ELETRONICO"], PBH),  # "endereço eletrônico" é um e-mail
])
def test_sem_colunas_suficientes(colunas, portal):
    assert e.mapear_colunas(colunas, portal) is None


def test_locais_de_votacao_do_tse():
    tse = Portal("tse", "TSE", "Tribunal Superior Eleitoral", "Federal", "https://dadosabertos.tse.jus.br")
    colunas = ["DT_GERACAO", "SG_UF", "CD_MUNICIPIO", "NM_MUNICIPIO", "NR_ZONA", "NM_LOCAL_VOTACAO",
               "DS_LOCAL_VOTACAO_ENDERECO", "NM_BAIRRO", "NR_CEP"]
    campos = e.mapear_colunas(colunas, tse)
    assert (campos.logradouro, campos.bairro, campos.cep, campos.municipio, campos.uf) == (
        "DS_LOCAL_VOTACAO_ENDERECO", "NM_BAIRRO", "NR_CEP", "NM_MUNICIPIO", "SG_UF")
    assert campos.texto_livre  # o endereço vem por extenso, com o número junto
    linha = ["31/12/2026", "TO", "73440", "PALMAS", "29", "ESCOLA X", "QUADRA 104 NORTE, 12", "#NULO#", "77006020"]
    endereco = e.extrair_enderecos(colunas, [linha], campos, tse)[0]
    assert (endereco.logradouro, endereco.numero, endereco.bairro) == ("QUADRA 104 NORTE", "12", None)


@pytest.mark.parametrize("titulo, colunas, esperado", [
    # Ocorrências policiais da PCES: o número do boletim e a data do fato bastam.
    ("ROUBO EM RESIDENCIA", ["Nº OCORRÊNCIA", "DATA DO FATO", "MUNICÍPIO", "BAIRRO", "LOGRADOURO"], True),
    ("Procedimentos instaurados", ["Nº PROCEDIMENTO", "Nº OCORRÊNCIA", "LOGRADOURO", "NÚMERO"], True),
    # Uma linha por pessoa: chamadas do SAMU e matrículas de alunos.
    ("Atendimentos 2024", ["data", "bairro", "endereco", "sexo", "idade"], True),
    ("Alunos matriculados", ["NOME_ESCOLA", "ENDERECO", "NUMERO", "SEXO", "IDADE"], True),
    ("Homicídios e feminicídios", ["Nº OCORRENCIA", "LOGRADOURO", "IDADE", "GENERO", "COR"], True),
    ("Serviço de Atendimento Móvel de Urgência - SAMU 2016", ["data", "bairro", "endereco"], True),
    # Prédios têm idade, e programas esportivos contam vagas por sexo: nada disso é dado de uma pessoa.
    ("Condomínios de Fortaleza", ["id_condominio", "endereco", "idade", "qtd_elevadores"], False),
    ("Projeto Atleta Cidadão", ["NÚCLEO", "ENDEREÇO", "TOTAL DE VAGAS", "SEXO M", "SEXO F"], False),
    ("Escolas municipais", ["LOGRADOURO", "NUMERO", "BAIRRO"], False),
])
def test_dados_de_pessoas_ficam_fora_do_mapa(titulo, colunas, esperado):
    assert e.dados_de_pessoas(titulo, colunas) is esperado


# Partes do endereço -----------------------------------------------------------------------

@pytest.mark.parametrize("texto, esperado", [
    ("Avenida Dr. Chucri Zaidan, 1550", ("Avenida Dr. Chucri Zaidan", "1550")),
    ("Av. Presidente Antônio Carlos, nº 51", ("Av. Presidente Antônio Carlos", "51")),
    ("Rua Doutor Calil, n°380", ("Rua Doutor Calil", "380")),
    ("RUA ARACATI 275", ("RUA ARACATI", "275")),
    ("RUA DOS CRAVOS, 95-N.IGUACU", ("RUA DOS CRAVOS", "95")),
    ("Rua Vereador José Afonso de Souza, s/n", ("Rua Vereador José Afonso de Souza", None)),
    ("Rodovia MG 050", ("Rodovia MG 050", None)),
    ("BR 040, km 12", ("BR 040, km 12", None)),
    ("Rua 2", ("Rua 2", None)),
])
def test_separar_numero(texto, esperado):
    assert e.separar_numero(texto) == esperado


@pytest.mark.parametrize("texto, esperado", [
    ("Rua Bambuí n° 81 – Vale das Palmeiras", ("Rua Bambuí", "81", "Vale das Palmeiras")),
    ("Rua Santos Dumont nº 274 - Bairro Largo do Rosário", ("Rua Santos Dumont", "274", "Largo do Rosário")),
    ("Igreja Matriz – Praça Manoel Saint Clair s/nº - Centro", ("Praça Manoel Saint Clair", None, "Centro")),
    ("Fazenda Boa Vista", ("Fazenda Boa Vista", None, None)),
])
def test_ler_por_extenso(texto, esperado):
    assert e.ler_por_extenso(texto) == esperado


def test_tipo_de_logradouro():
    assert [e.e_tipo_de_via(v) for v in ("RUA", "Av.", "AVE", "Praça", "Trecho Logradouro", "", None)] == [
        True, True, True, True, False, False, False]
    assert [e.comeca_com_tipo(v) for v in ("RUA DA BAHIA", "Av. Afonso Pena", "DA BAHIA", "")] == [
        True, True, False, False]
    assert e.tipo_na_frente("JOAO PINHEIRO, AVE") == "AVE JOAO PINHEIRO"
    assert e.tipo_na_frente("BAHIA, R.") == "R BAHIA"
    assert e.tipo_na_frente("CENTRO, BELO HORIZONTE") == "CENTRO, BELO HORIZONTE"


def test_coluna_de_tipo_que_nao_guarda_tipo_e_ignorada():
    colunas = ["ID", "NOME_LOGRADOURO", "TIPO_LOGRADOURO", "DESC_LOGRADOURO_X"]
    linhas = [["1", "RUA ADALBERTO FERRAZ", "Trecho Logradouro", ""]]
    achado = e.extrair_enderecos(colunas, linhas, e.mapear_colunas(colunas, PBH), PBH)[0]
    assert (achado.logradouro, achado.texto) == ("RUA ADALBERTO FERRAZ", "RUA ADALBERTO FERRAZ")

    colunas = ["DESC_LOGRADOURO", "NOME_LOGRADOURO", "NUMERO_IMOVEL", "NOME_BAIRRO"]
    linhas = [["RUA", "DOUTOR JARBAS VIDAL GOMES", "30", "CIDADE NOVA"]]
    achado = e.extrair_enderecos(colunas, linhas, e.mapear_colunas(colunas, PBH), PBH)[0]
    assert (achado.logradouro, achado.numero, achado.texto) == (
        "RUA DOUTOR JARBAS VIDAL GOMES", "30", "RUA DOUTOR JARBAS VIDAL GOMES, 30 - CIDADE NOVA")

    colunas = ["LOGRADOURO", "BAIRRO"]
    linhas = [["JOAO PINHEIRO, AVE", "CENTRO"]]
    achado = e.extrair_enderecos(colunas, linhas, e.mapear_colunas(colunas, PBH), PBH)[0]
    assert achado.logradouro == "AVE JOAO PINHEIRO" and achado.texto == "JOAO PINHEIRO, AVE - CENTRO"


def test_marcadores_de_ausencia_nao_viram_endereco():
    assert [e.limpar_texto(v) for v in ("  Rua   da Bahia ", "NAO DISPONIVEL", "Não informado", "-", "")] == [
        "Rua da Bahia", None, None, None, None]


def test_limpeza_de_numero_cep_e_complemento():
    assert [e.limpar_numero(v) for v in ("59.0", "1025", "S/N", "0", "123A", None)] == [
        "59", "1025", None, None, "123", None]
    assert [e.limpar_cep(v) for v in ("3630900", "30.130-010", "227750", "00000000", None)] == [
        "03630900", "30130010", None, None, None]
    assert e.numero_do_complemento("116, SALA 2201") == "116"
    assert e.numero_do_complemento("8 and-conj 815-sl 1") is None


# Coordenadas --------------------------------------------------------------------------------

def test_coordenada_publicada():
    assert e.coordenada_publicada("-23,1509274892", "-46,4544107493", None) == (
        "graus", -23.1509274892, -46.4544107493)
    assert e.coordenada_publicada(None, None, "POINT (611089.512 7797120.458)") == ("utm", 611089.512, 7797120.458)
    assert e.coordenada_publicada(None, None, "POINT (-43.9386 -19.9191)") == ("graus", -19.9191, -43.9386)
    assert e.coordenada_publicada("0", "0", None) is None
    assert e.coordenada_publicada("-46.6", "-23.5", None) is None  # latitude e longitude trocadas
    assert e.coordenada_publicada(None, None, "POLYGON ((1 2, 3 4, 5 6, 1 2))") is None


# Valores de referência calculados com o pyproj (SIRGAS 2000 / UTM, EPSG 31974 a 31983).
@pytest.mark.parametrize("x, y, zona, sul, lat, lon", [
    (611089.512, 7797120.458, 23, True, -19.9191, -43.9386),  # Praça Sete, Belo Horizonte
    (333226.409, 7394609.768, 23, True, -23.5503, -46.6339),  # Praça da Sé, São Paulo
    (831071.822, 9654784.864, 20, True, -3.1190, -60.0217),  # Manaus
    (479010.601, 6677360.718, 22, True, -30.0346, -51.2177),  # Porto Alegre
    (758384.404, 312342.381, 20, False, 2.8235, -60.6758),  # Boa Vista, no hemisfério norte
])
def test_utm_para_graus(x, y, zona, sul, lat, lon):
    calculado = e.utm_para_graus(x, y, zona, sul)
    assert calculado == pytest.approx((lat, lon), abs=1e-6)


def test_comparar_com_o_ponto_achado():
    assert e.distancia_m(-19.0, -44.0, -20.0, -44.0) == pytest.approx(111_195, rel=1e-3)
    lat, lon, distancia = e.comparar(("utm", 611089.512, 7797120.458), -19.9192, -43.9386)
    assert (lat, lon) == pytest.approx((-19.9191, -43.9386), abs=1e-6) and distancia == pytest.approx(11.1, abs=0.2)
    assert e.comparar(("graus", -19.9191, -43.9386), None, None) == (-19.9191, -43.9386, None)
    assert e.comparar(("utm", 611089.512, 7797120.458), None, None) == (None, None, None)
    assert e.comparar(None, -19.9, -43.9) == (None, None, None)


# Leitura do arquivo ------------------------------------------------------------------------

def test_ler_tabela_cortada_e_em_windows_1252():
    texto = 'TIPO_LOGRADOURO;LOGRADOURO;NUMERO\nRUA;"BAHIA; TRECHO 2";1148\nAVENIDA;AFONSO PENA;1212\nRUA;SAPU'
    colunas, linhas = e.ler_tabela(texto.encode("cp1252"), cortado=True)
    assert colunas == ["TIPO_LOGRADOURO", "LOGRADOURO", "NUMERO"]
    assert linhas == [["RUA", "BAHIA; TRECHO 2", "1148"], ["AVENIDA", "AFONSO PENA", "1212"]]
    assert e.ler_tabela("Município;Endereço\nSão João;Praça Ã".encode("cp1252"), cortado=False)[1] == [
        ["São João", "Praça Ã"]]
    assert e.ler_tabela(b"", cortado=False) == ([], [])


def test_extrair_enderecos_da_prefeitura():
    colunas = ["TIPO_LOGRADOURO", "LOGRADOURO", "NUMERO", "NOME_BAIRRO_POPULAR", "GEOMETRIA"]
    linhas = [["RUA", "DA BAHIA", "1148", "CENTRO", "POINT (611089.512 7797120.458)"],
              ["", "", "", "", ""], ["AVENIDA", "AFONSO PENA", "S/N", "", ""]]
    campos = e.mapear_colunas(colunas, PBH)
    achados = e.extrair_enderecos(colunas, linhas, campos, PBH)
    assert [(x.linha, x.texto, x.logradouro, x.numero, x.bairro, x.municipio, x.uf) for x in achados] == [
        (2, "RUA DA BAHIA, 1148 - CENTRO", "RUA DA BAHIA", "1148", "CENTRO", "Belo Horizonte", "MG"),
        (4, "AVENIDA AFONSO PENA, S/N", "AVENIDA AFONSO PENA", None, None, "Belo Horizonte", "MG"),
    ]
    assert achados[0].publicada == ("utm", 611089.512, 7797120.458)


def test_extrair_enderecos_da_cvm_e_de_texto_livre():
    colunas = ["LOGRADOURO", "COMPL", "BAIRRO", "MUN", "UF", "CEP"]
    linhas = [["Avenida Erasmo Braga, nº. 299", "sala 703", "Centro", "RIO DE JANEIRO", "RJ", "20020000"],
              ["RUA LAURO MULLER", "116, SALA 2201", "BOTAFOGO", "RIO DE JANEIRO", "rj", "22290160"],
              ["RUA ARACATI 275", "", "PENHA", "SÃO PAULO", "SP", "3630900"]]
    achados = e.extrair_enderecos(colunas, linhas, e.mapear_colunas(colunas, CVM), CVM)
    assert [(x.logradouro, x.numero, x.cep, x.uf) for x in achados] == [
        ("Avenida Erasmo Braga", "299", "20020000", "RJ"), ("RUA LAURO MULLER", "116", "22290160", "RJ"),
        ("RUA ARACATI", "275", "03630900", "SP")]

    colunas = ["cidade", "endereco"]
    linhas = [["Sete Lagoas", "Rua Bambuí n° 81 – Vale das Palmeiras"]]
    achado = e.extrair_enderecos(colunas, linhas, e.mapear_colunas(colunas, MG), MG)[0]
    assert (achado.logradouro, achado.numero, achado.bairro, achado.municipio, achado.uf) == (
        "Rua Bambuí", "81", "Vale das Palmeiras", "Sete Lagoas", "MG")


def test_sortear_tira_repetidos_e_e_sempre_igual():
    base = e.Endereco(2, "Rua A, 1", "Rua A", "1", None, None, "Belo Horizonte", "MG")
    lista = [base, e.Endereco(3, "RUA A, 1", "RUA A", "1", None, None, "BELO HORIZONTE", "mg")] + [
        e.Endereco(10 + i, f"Rua B, {i}", "Rua B", str(i), None, None, "Belo Horizonte", "MG") for i in range(1, 50)]
    amostra, unicos = e.sortear(lista, 10, "pbh:c1")
    assert unicos == 50 and len(amostra) == 10
    assert [x.linha for x in amostra] == sorted(x.linha for x in amostra)
    assert e.sortear(lista, 10, "pbh:c1")[0] == amostra


# Escolha dos conjuntos ------------------------------------------------------------------------

def _estado(conjunto_id: str, titulo: str = "Escolas", url: str | None = None, resultado: str = "ok",
            tipo: str = "csv", colunas: list[str] | None = None):
    url = url or f"https://dados.pbh.gov.br/{conjunto_id}.csv"
    chave = ("pbh", conjunto_id)
    return (
        {"portal": "pbh", "conjunto_id": conjunto_id, "titulo": titulo},
        {chave: {"recurso_id": f"r-{conjunto_id}", "url": url}},
        {chave: {"tipo": tipo, "membro": None, "colunas": colunas or ["LOGRADOURO", "NUMERO"]}},
        {chave: {"resultado": resultado, "url": url}},
    )


def test_escolher_candidatos():
    casos = [_estado("novo"), _estado("recente"), _estado("antigo"), _estado("falhou_ha_3"), _estado("falhou_ha_1"),
             _estado("mudou"), _estado("regras_antigas"), _estado("fora", resultado="quebrado"),
             _estado("velho", "DESCONTINUADO - Escolas"), _estado("sem_endereco", colunas=["NOME"]),
             _estado("parquet", tipo="parquet"),
             _estado("chamadas", "Chamadas atendidas", colunas=["ENDERECO", "BAIRRO", "SEXO", "IDADE"])]
    conjuntos, principais, esquemas, ultimas = [], {}, {}, {}
    for conjunto, principal, esquema, ultima in casos:
        conjuntos.append(conjunto)
        principais.update(principal)
        esquemas.update(esquema)
        ultimas.update(ultima)

    def amostra(conjunto_id, dias, resultado="ok", url=None, versao=e.VERSAO_REGRAS):
        return {"url": url or f"https://dados.pbh.gov.br/{conjunto_id}.csv", "resultado": resultado,
                "amostrado_em": dt.datetime.combine(HOJE - dt.timedelta(days=dias), dt.time(12), tzinfo=dt.UTC),
                "versao_regras": versao}

    anteriores = {("pbh", "recente"): amostra("recente", 10), ("pbh", "antigo"): amostra("antigo", 40),
                  ("pbh", "falhou_ha_3"): amostra("falhou_ha_3", 3, "erro"),
                  ("pbh", "falhou_ha_1"): amostra("falhou_ha_1", 1, "erro"),
                  ("pbh", "mudou"): amostra("mudou", 2, url="https://dados.pbh.gov.br/antigo.csv"),
                  ("pbh", "regras_antigas"): amostra("regras_antigas", 1, versao=None)}
    escolhidos = e.escolher_candidatos(conjuntos, principais, esquemas, ultimas, anteriores, [PBH], HOJE, 10)
    assert [c.conjunto_id for c in escolhidos] == ["mudou", "novo", "regras_antigas", "antigo", "falhou_ha_3"]
    assert escolhidos[0].url == "https://dados.pbh.gov.br/mudou.csv" and escolhidos[0].recurso_id == "r-mudou"
    assert len(e.escolher_candidatos(conjuntos, principais, esquemas, ultimas, anteriores, [PBH], HOJE, 2)) == 2


# Amostra de um arquivo remoto ----------------------------------------------------------------

CSV_PBH = ("ID;TIPO_LOGRADOURO;LOGRADOURO;NUMERO;NOME_BAIRRO_POPULAR;GEOMETRIA\n"
           + "".join(f"{i};RUA;RUA {i};{i * 10};CENTRO;POINT (611089.512 7797120.458)\n" for i in range(1, 400)))


def _candidato(url: str, tipo: str = "csv", membro: str | None = None) -> e.Candidato:
    return e.Candidato(PBH, "c1", "r1", url, tipo, membro)


@pytest.mark.parametrize("aceita_range", [True, False])
def test_amostrar_le_so_o_comeco_do_arquivo(sessao_falsa, aceita_range):
    url = "https://dados.pbh.gov.br/c1.csv"
    sessao = sessao_falsa({url: CSV_PBH.encode("utf-8")}, aceita_range=aceita_range, tipos={url: "text/csv"})
    amostra = e.amostrar(_candidato(url), sessao, AGORA, tamanho=50, limite=4096)
    assert amostra.resultado == "ok" and len(amostra.enderecos) == 50
    assert 0 < amostra.n_linhas < 399  # só o começo do arquivo foi lido
    assert amostra.n_enderecos == amostra.n_linhas
    assert sessao.pedidos == [(url, "bytes=0-4095")]


def test_amostrar_registra_falhas(sessao_falsa):
    html, sumiu, sem = "https://x.gov.br/a.csv", "https://x.gov.br/b.csv", "https://x.gov.br/c.csv"
    sessao = sessao_falsa({html: b"<!doctype html><html></html>", sem: b"ID;NOME\n1;Escola\n"},
                          tipos={html: "text/html"})
    assert "página HTML" in e.amostrar(_candidato(html), sessao, AGORA).detalhe
    assert e.amostrar(_candidato(sumiu), sessao, AGORA).detalhe == "arquivo não encontrado (404)"
    assert e.amostrar(_candidato(sem), sessao, AGORA).resultado == "sem_colunas"


def test_amostrar_csv_dentro_de_zip(sessao_falsa):
    pacote = io.BytesIO()
    with zipfile.ZipFile(pacote, "w", zipfile.ZIP_DEFLATED) as arquivo:
        arquivo.writestr("leia-me.txt", "Dados da prefeitura")
        arquivo.writestr("dados/enderecos.csv", CSV_PBH)
    url = "https://dados.pbh.gov.br/c1.zip"
    sessao = sessao_falsa({url: pacote.getvalue()})
    amostra = e.amostrar(_candidato(url, "zip", "dados/enderecos.csv"), sessao, AGORA, tamanho=20)
    assert amostra.resultado == "ok" and amostra.n_linhas == 399 and len(amostra.enderecos) == 20


# Do resultado do geocodebr ao mapa ------------------------------------------------------------

def _geolocalizador_falso(lista: list[e.Endereco]) -> dict[int, dict]:
    """Acha no número exato os endereços com número par e não acha os demais."""
    resultados = {}
    for i, endereco in enumerate(lista):
        if endereco.numero and int(endereco.numero) % 20 == 0:
            resultados[i] = {"lat": -19.9192, "lon": -43.9386, "precisao": "numero", "tipo_resultado": "dn03",
                             "desvio_metros": 6, "endereco_encontrado": f"{endereco.logradouro}, {endereco.numero}"}
        else:
            resultados[i] = {"lat": None, "lon": None, "precisao": None, "tipo_resultado": None,
                             "desvio_metros": None, "endereco_encontrado": None}
    return resultados


def test_do_arquivo_ao_mapa_passando_pelo_lakehouse(tmp_path, sessao_falsa):
    url = "https://dados.pbh.gov.br/c1.csv"
    sessao = sessao_falsa({url: CSV_PBH.encode("utf-8")})
    amostras = e.amostrar_todos([_candidato(url)], sessao, tempo_maximo=60)
    lista = [x for a in amostras for x in a.enderecos]
    linhas_amostras, linhas_enderecos = e.montar_linhas(amostras, _geolocalizador_falso(lista))

    lakehouse = Lakehouse(tmp_path / "lh")
    lakehouse.anexar("enderecos", linhas_enderecos)
    lakehouse.anexar("amostras_enderecos", linhas_amostras)
    # Uma amostra antiga do mesmo conjunto não entra no mapa.
    antiga = {**linhas_amostras[0], "amostrado_em": linhas_amostras[0]["amostrado_em"] - dt.timedelta(days=40)}
    lakehouse.anexar("amostras_enderecos", [antiga])
    lakehouse.anexar("enderecos", [{**linhas_enderecos[0], "amostrado_em": antiga["amostrado_em"]}])

    avaliados = [{"portal": "pbh", "conjunto_id": "c1", "titulo": "Escolas <municipais>", "organizacao": "SMED",
                  "url_pagina": "https://dados.pbh.gov.br/dataset/c1"}]
    mapa = e.resumir_mapa(lakehouse.ler("amostras_enderecos").to_pylist(), lakehouse.ler("enderecos").to_pylist(),
                          avaliados, {"pbh": "Belo Horizonte"})
    n = len(lista)
    achados = sum(1 for x in lista if int(x.numero) % 20 == 0)
    assert mapa["totais"]["n_amostra"] == n and mapa["totais"]["n_conjuntos"] == 1
    assert mapa["totais"]["pct_numero"] == pytest.approx(achados / n)
    assert mapa["totais"]["por_precisao"]["nao_encontrado"] == n - achados
    conjunto = mapa["conjuntos"][0]
    assert conjunto["titulo"] == "Escolas <municipais>" and conjunto["portal_nome"] == "Belo Horizonte"
    assert conjunto["n_comparados"] == achados and conjunto["mediana_distancia"] == pytest.approx(11.1, abs=0.3)
    assert conjunto["pct_ate_100m"] == 1.0 and not conjunto["sem_numero"]
    assert len(mapa["pontos"]) == achados
    ponto = mapa["pontos"][0]
    assert ponto[:4] == [-19.9192, -43.9386, 0, 0] and ponto[5] == "Belo Horizonte - MG" and ponto[7] == 6
    assert len(mapa["linhas"]) == n and mapa["linhas"][0]["titulo"] == "Escolas <municipais>"
    # Um conjunto que saiu do portal some do mapa.
    assert e.resumir_mapa(lakehouse.ler("amostras_enderecos").to_pylist(), lakehouse.ler("enderecos").to_pylist(),
                          [], {})["conjuntos"] == []
