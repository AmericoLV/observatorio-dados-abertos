import gzip
import io
import random
import zipfile

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from observatorio.esquema import abrir_amostra, colunas_csv, ler_esquema, mudanca_de_colunas, tipo_de_esquema
from observatorio.rede import ArquivoRemoto, SemLeituraParcial


def test_mudanca_de_colunas():
    # O arquivo principal passou de Parquet para CSV com as mesmas colunas: não é uma mudança.
    assert mudanca_de_colunas("parquet", ["data:date32[day]", "valor:double"], "csv", ["data", "valor"]) is None
    assert mudanca_de_colunas("parquet", ["data:date32[day]"], "csv", ["data", "valor"]) == "entraram valor"
    assert mudanca_de_colunas("csv", ["a", "b"], "csv", ["a", "c"]) == "entraram c; saíram b"
    assert mudanca_de_colunas("parquet", ["v:int64"], "parquet", ["v:double"]) == "entraram v:double; saíram v:int64"
    assert mudanca_de_colunas("csv", ["a", "b"], "csv", ["b", "a"]) == "a ordem ou o tipo das colunas mudou"
    # Antes, os bytes de um .gz foram lidos como se fossem texto: ler as colunas de verdade não é uma mudança.
    assert mudanca_de_colunas("csv", ["\x1f\x8b\x08\x00\ufffd"], "csv", ["ano", "valor"]) is None


def test_csv_comprimido_com_gzip():
    conteudo = "ano;municipio;valor\n" + "".join(f"2026;Belo Horizonte;{i}\n" for i in range(5000))
    comprimido = gzip.compress(conteudo.encode("utf-8"))
    assert ler_esquema(io.BytesIO(comprimido), "csv").colunas == ["ano", "municipio", "valor"]
    # Um trecho cortado do arquivo comprimido também serve: o zlib entrega o começo.
    assert abrir_amostra(comprimido[:1000]).startswith(b"ano;municipio;valor\n2026;")


def test_arquivo_binario_nao_vira_colunas():
    with pytest.raises(ValueError):
        ler_esquema(io.BytesIO(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"), "csv")


def test_colunas_csv_com_ponto_e_virgula_bom_e_aspas():
    amostra = '\ufeff"ano";"mes";"valor";\n2026;12;1,5\n'.encode()
    assert colunas_csv(amostra) == ["ano", "mes", "valor"]


def test_colunas_csv_em_windows_1252_e_virgula():
    amostra = "município,população\nBH,2300000\n".encode("cp1252")
    assert colunas_csv(amostra) == ["município", "população"]


def test_colunas_csv_cortado_no_meio_de_um_caractere():
    amostra = "nome;descrição\n".encode() + "ação".encode()[:2]
    assert colunas_csv(amostra) == ["nome", "descrição"]


def test_tipo_de_esquema_pela_url_e_pelo_formato():
    assert tipo_de_esquema("https://x/a.parquet", "LINK") == "parquet"
    assert tipo_de_esquema("https://x/download", "CSV") == "csv"
    assert tipo_de_esquema("https://x/a.zip", "ZIP") == "zip"
    assert tipo_de_esquema("https://x/a.pdf", "PDF") is None


def _parquet() -> bytes:
    gerador = random.Random(42)
    tabela = pa.table({"usina": [f"usina-{gerador.getrandbits(48):x}" for _ in range(50_000)],
                       "geracao_mw": [gerador.random() for _ in range(50_000)]})
    buffer = io.BytesIO()
    pq.write_table(tabela, buffer, row_group_size=10_000)
    return buffer.getvalue()


def _zip_com_csv() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as pacote:
        pacote.writestr("leia-me.pdf", b"%PDF" + b"0" * 1000)
        pacote.writestr("inf_diario_fi_202612.csv", "CNPJ_FUNDO;DT_COMPTC;VL_QUOTA\n" + "1;2026-12-01;1,0\n" * 20_000)
    return buffer.getvalue()


def test_le_o_esquema_do_parquet_pelo_rodape(sessao_falsa):
    url = "https://x/geracao.parquet"
    dados = _parquet()
    sessao = sessao_falsa({url: dados})
    arquivo, info = ArquivoRemoto.abrir(sessao, url, bloco=4096)
    assert info.status == 206 and arquivo.tamanho == len(dados)
    esquema = ler_esquema(arquivo, "parquet")
    assert esquema.colunas == ["usina:string", "geracao_mw:double"]
    assert arquivo.baixados < len(dados) / 2  # leu só pedaços do arquivo


def test_le_o_csv_de_dentro_do_zip(sessao_falsa):
    url = "https://x/inf_diario.zip"
    sessao = sessao_falsa({url: _zip_com_csv()})
    arquivo, _ = ArquivoRemoto.abrir(sessao, url, bloco=8192)
    esquema = ler_esquema(arquivo, "zip")
    assert esquema.membro == "inf_diario_fi_202612.csv"
    assert esquema.colunas == ["CNPJ_FUNDO", "DT_COMPTC", "VL_QUOTA"]


def test_servidor_sem_range_ainda_permite_ler_o_cabecalho_do_csv(sessao_falsa):
    url = "https://x/dados.csv"
    sessao = sessao_falsa({url: b"a;b;c\n" + b"1;2;3\n" * 100_000}, aceita_range=False)
    arquivo, info = ArquivoRemoto.abrir(sessao, url, bloco=1024)
    assert info.status == 200 and not arquivo.aceita_range
    assert ler_esquema(arquivo, "csv").colunas == ["a", "b", "c"]


def test_servidor_sem_range_nao_permite_ler_o_rodape_do_parquet(sessao_falsa):
    url = "https://x/geracao.parquet"
    sessao = sessao_falsa({url: _parquet()}, aceita_range=False)
    arquivo, _ = ArquivoRemoto.abrir(sessao, url, bloco=1024)
    with pytest.raises((SemLeituraParcial, OSError)):
        ler_esquema(arquivo, "parquet")


def test_assinatura_muda_quando_as_colunas_mudam():
    from observatorio.esquema import Esquema

    assert Esquema("csv", ["a", "b"]).assinatura != Esquema("csv", ["a", "c"]).assinatura
    assert Esquema("csv", ["a", "b"]).assinatura == Esquema("zip", ["a", "b"], "x.csv").assinatura
