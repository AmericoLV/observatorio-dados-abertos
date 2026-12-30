import io
import random
import zipfile

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from observatorio.esquema import colunas_csv, ler_esquema, tipo_de_esquema
from observatorio.rede import ArquivoRemoto, SemLeituraParcial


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
