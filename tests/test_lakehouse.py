import datetime as dt

from pyiceberg.expressions import EqualTo

from observatorio.lakehouse import Lakehouse

DIA_1 = dt.date(2026, 12, 30)
DIA_2 = dt.date(2026, 12, 31)


def _conjunto(conjunto_id: str, titulo: str, portal: str = "p") -> dict:
    return {
        "portal": portal, "conjunto_id": conjunto_id, "nome": conjunto_id, "titulo": titulo, "organizacao": "Org",
        "url_pagina": f"https://x/dataset/{conjunto_id}", "licenca": "cc-by", "licenca_aberta": True,
        "tem_descricao": True, "periodicidade_texto": "Mensal", "periodicidade": "mensal", "periodicidade_dias": 31,
        "criado_em": dt.datetime(2026, 1, 1, tzinfo=dt.UTC), "modificado_em": dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
        "data_arquivos": dt.datetime(2026, 12, 1, tzinfo=dt.UTC), "n_recursos": 1, "formatos": ["CSV"],
        "estrelas": 3, "formato_aberto": True, "codigo_sgs": None,
    }


def _versoes(lakehouse: Lakehouse) -> list[dict]:
    linhas = lakehouse.ler("conjuntos").to_pylist()
    return sorted(linhas, key=lambda x: (x["conjunto_id"], x["valido_de"], x["atual"]))


def test_historico_scd2(tmp_path):
    lakehouse = Lakehouse(tmp_path / "lh")
    primeira = lakehouse.atualizar_historico(
        "conjuntos", [_conjunto("a", "A"), _conjunto("b", "B")], {"p"}, DIA_1)
    assert sorted(primeira.novos) == [("p", "a"), ("p", "b")]

    # No dia seguinte: "a" muda de título, "b" some e "c" aparece.
    segunda = lakehouse.atualizar_historico(
        "conjuntos", [_conjunto("a", "A, revisado"), _conjunto("c", "C")], {"p"}, DIA_2)
    assert segunda.alterados == [("p", "a")]
    assert segunda.novos == [("p", "c")]
    assert [r["conjunto_id"] for r in segunda.removidos] == ["b"]

    versoes = _versoes(lakehouse)
    resumo = [(v["conjunto_id"], v["titulo"], v["valido_de"], v["valido_ate"], v["atual"]) for v in versoes]
    assert resumo == [
        ("a", "A", DIA_1, DIA_2, False),
        ("a", "A, revisado", DIA_2, None, True),
        ("b", "B", DIA_1, DIA_2, False),
        ("c", "C", DIA_2, None, True),
    ]

    # Rodar de novo no mesmo dia não cria versões novas.
    terceira = lakehouse.atualizar_historico(
        "conjuntos", [_conjunto("a", "A, revisado"), _conjunto("c", "C")], {"p"}, DIA_2)
    assert terceira.mantidos == 2 and not terceira.novos and not terceira.alterados
    assert len(_versoes(lakehouse)) == 4


def test_historico_nao_mexe_em_portal_que_nao_foi_coletado(tmp_path):
    lakehouse = Lakehouse(tmp_path / "lh")
    lakehouse.atualizar_historico("conjuntos", [_conjunto("a", "A", "p1"), _conjunto("b", "B", "p2")], {"p1", "p2"},
                                  DIA_1)
    # Só o portal p1 respondeu no dia 2: o p2 continua como estava.
    lakehouse.atualizar_historico("conjuntos", [_conjunto("a", "A", "p1")], {"p1"}, DIA_2)
    atuais = lakehouse.ler("conjuntos", EqualTo("atual", True)).to_pylist()
    assert sorted(x["conjunto_id"] for x in atuais) == ["a", "b"]


def test_coluna_nova_entra_na_tabela_existente(tmp_path, monkeypatch):
    from observatorio import lakehouse as modulo

    completo = modulo.ESQUEMAS["amostras_enderecos"]
    antigo = modulo._esquema([(c.name, c.field_type) for c in completo.fields if c.name != "versao_regras"])
    monkeypatch.setitem(modulo.ESQUEMAS, "amostras_enderecos", antigo)
    Lakehouse(tmp_path / "lh").anexar("amostras_enderecos", [{"portal": "p", "conjunto_id": "c", "n_amostra": 3}])

    monkeypatch.setitem(modulo.ESQUEMAS, "amostras_enderecos", completo)
    lakehouse = Lakehouse(tmp_path / "lh")  # reabrir acrescenta a coluna que faltava
    lakehouse.anexar("amostras_enderecos", [{"portal": "p", "conjunto_id": "d", "n_amostra": 5, "versao_regras": 2}])
    linhas = sorted(lakehouse.ler("amostras_enderecos").to_pylist(), key=lambda x: x["conjunto_id"])
    assert [(x["conjunto_id"], x["n_amostra"], x["versao_regras"]) for x in linhas] == [("c", 3, None), ("d", 5, 2)]


def test_substituir_dia_e_manutencao(tmp_path):
    lakehouse = Lakehouse(tmp_path / "lh")
    linha = {"data": DIA_1, "portal": "p", "n_conjuntos": 1, "indice": 50.0}
    lakehouse.substituir_dia("indicadores_diarios", DIA_1, [linha])
    lakehouse.substituir_dia("indicadores_diarios", DIA_1, [{**linha, "indice": 60.0}])
    assert [x["indice"] for x in lakehouse.ler("indicadores_diarios").to_pylist()] == [60.0]
    lakehouse.manutencao(manter_dias=0)
    assert [x["indice"] for x in lakehouse.ler("indicadores_diarios").to_pylist()] == [60.0]
    # O lakehouse reaberto do disco continua legível.
    assert len(Lakehouse(tmp_path / "lh").ler("indicadores_diarios")) == 1
