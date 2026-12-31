"""Lakehouse em Apache Iceberg: catálogo SQLite, tabelas, histórico (SCD tipo 2) e manutenção.

As tabelas ficam numa pasta local. No GitHub Actions, essa pasta é guardada entre uma
execução e outra como um arquivo compactado nos releases do repositório.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

import pyarrow as pa
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.exceptions import NamespaceAlreadyExistsError, NoSuchTableError
from pyiceberg.expressions import And, EqualTo, GreaterThanOrEqual, In
from pyiceberg.partitioning import UNPARTITIONED_PARTITION_SPEC, PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.table import Table
from pyiceberg.transforms import IdentityTransform, MonthTransform
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    ListType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from .normalizacao import CAMPOS_VERSIONADOS_CONJUNTO, CAMPOS_VERSIONADOS_RECURSO, calcular_hash

log = logging.getLogger(__name__)

# Regravar uma partição vazia (o primeiro dia de um portal) é normal e não merece aviso.
warnings.filterwarnings("ignore", message="Delete operation did not match any records")

NAMESPACE = "observatorio"
LISTA = "lista_de_texto"
PROPRIEDADES = {
    "write.parquet.compression-codec": "zstd",
    "write.metadata.delete-after-commit.enabled": "true",
    "write.metadata.previous-versions-max": "5",
}


def _esquema(campos: list[tuple[str, object]]) -> Schema:
    """Monta um esquema Iceberg a partir de (nome, tipo). Todos os campos aceitam nulo."""
    nested = []
    for numero, (nome, tipo) in enumerate(campos, start=1):
        if tipo == LISTA:
            tipo = ListType(element_id=500 + numero, element_type=StringType(), element_required=False)
        nested.append(NestedField(numero, nome, tipo, required=False))
    return Schema(*nested)


_SCD = [("hash_atributos", StringType()), ("valido_de", DateType()), ("valido_ate", DateType()),
        ("atual", BooleanType())]

ESQUEMAS: dict[str, Schema] = {
    "conjuntos": _esquema([
        ("portal", StringType()), ("conjunto_id", StringType()), ("nome", StringType()), ("titulo", StringType()),
        ("organizacao", StringType()), ("url_pagina", StringType()), ("licenca", StringType()),
        ("licenca_aberta", BooleanType()), ("tem_descricao", BooleanType()), ("periodicidade_texto", StringType()),
        ("periodicidade", StringType()), ("periodicidade_dias", IntegerType()), ("criado_em", TimestamptzType()),
        ("modificado_em", TimestamptzType()), ("data_arquivos", TimestamptzType()), ("n_recursos", IntegerType()),
        ("formatos", LISTA), ("estrelas", IntegerType()), ("formato_aberto", BooleanType()),
        ("codigo_sgs", StringType()), *_SCD,
    ]),
    "recursos": _esquema([
        ("portal", StringType()), ("conjunto_id", StringType()), ("recurso_id", StringType()), ("nome", StringType()),
        ("formato", StringType()), ("url", StringType()), ("criado_em", TimestamptzType()),
        ("modificado_em", TimestamptzType()), ("tamanho", LongType()), ("posicao", IntegerType()), *_SCD,
    ]),
    "bruto_conjuntos": _esquema([
        ("portal", StringType()), ("conjunto_id", StringType()), ("coletado_em", TimestamptzType()),
        ("modificado_em", TimestamptzType()), ("json", StringType()),
    ]),
    "verificacoes": _esquema([
        ("portal", StringType()), ("conjunto_id", StringType()), ("recurso_id", StringType()), ("url", StringType()),
        ("url_final", StringType()), ("verificado_em", TimestamptzType()), ("metodo", StringType()),
        ("resultado", StringType()), ("status_http", IntegerType()), ("detalhe", StringType()),
        ("tempo_ms", IntegerType()), ("tipo_conteudo", StringType()), ("tamanho_bytes", LongType()),
        ("modificado_http", TimestamptzType()), ("aceita_range", BooleanType()), ("esquema_tipo", StringType()),
        ("esquema_assinatura", StringType()), ("n_colunas", IntegerType()), ("detalhe_esquema", StringType()),
        ("ultimo_dado", DateType()),
    ]),
    "esquemas": _esquema([
        ("portal", StringType()), ("conjunto_id", StringType()), ("recurso_id", StringType()),
        ("verificado_em", TimestamptzType()), ("tipo", StringType()), ("membro", StringType()),
        ("assinatura", StringType()), ("colunas", LISTA), ("n_colunas", IntegerType()),
    ]),
    "eventos": _esquema([
        ("data", DateType()), ("registrado_em", TimestamptzType()), ("portal", StringType()),
        ("conjunto_id", StringType()), ("titulo", StringType()), ("tipo", StringType()), ("detalhe", StringType()),
    ]),
    "indicadores_diarios": _esquema([
        ("data", DateType()), ("portal", StringType()), ("n_conjuntos", IntegerType()), ("n_recursos", LongType()),
        ("pct_atualizado", DoubleType()), ("pct_em_dia", DoubleType()), ("pct_no_ar", DoubleType()),
        ("pct_aberto", DoubleType()), ("pct_documentado", DoubleType()), ("indice", DoubleType()),
        ("n_verificados_7d", IntegerType()), ("n_fora_do_ar", IntegerType()), ("n_atrasados", IntegerType()),
        ("n_inconclusivos", IntegerType()),
    ]),
    "amostras_enderecos": _esquema([
        ("portal", StringType()), ("conjunto_id", StringType()), ("recurso_id", StringType()), ("url", StringType()),
        ("amostrado_em", TimestamptzType()), ("resultado", StringType()), ("detalhe", StringType()),
        ("campos", LISTA), ("n_linhas", IntegerType()), ("n_enderecos", IntegerType()), ("n_amostra", IntegerType()),
        ("n_com_coordenadas", IntegerType()), ("versao_regras", IntegerType()),
    ]),
    "enderecos": _esquema([
        ("portal", StringType()), ("conjunto_id", StringType()), ("recurso_id", StringType()),
        ("amostrado_em", TimestamptzType()), ("linha", IntegerType()), ("texto", StringType()),
        ("logradouro", StringType()), ("numero", StringType()), ("bairro", StringType()), ("cep", StringType()),
        ("municipio", StringType()), ("uf", StringType()), ("lat", DoubleType()), ("lon", DoubleType()),
        ("precisao", StringType()), ("tipo_resultado", StringType()), ("desvio_metros", DoubleType()),
        ("endereco_encontrado", StringType()), ("lat_publicada", DoubleType()), ("lon_publicada", DoubleType()),
        ("distancia_m", DoubleType()),
    ]),
}

CHAVES_SCD = {"conjuntos": ["portal", "conjunto_id"], "recursos": ["portal", "conjunto_id", "recurso_id"]}
CAMPOS_HASH = {"conjuntos": CAMPOS_VERSIONADOS_CONJUNTO, "recursos": CAMPOS_VERSIONADOS_RECURSO}


def _particao(nome: str, esquema: Schema) -> PartitionSpec:
    def campo(coluna: str, transformacao, nome_particao: str, numero: int) -> PartitionField:
        return PartitionField(source_id=esquema.find_field(coluna).field_id, field_id=numero,
                              transform=transformacao, name=nome_particao)

    if nome in CHAVES_SCD:
        return PartitionSpec(campo("atual", IdentityTransform(), "atual", 1000),
                             campo("portal", IdentityTransform(), "portal", 1001))
    por_mes = {"bruto_conjuntos": "coletado_em", "verificacoes": "verificado_em", "eventos": "data",
               "amostras_enderecos": "amostrado_em", "enderecos": "amostrado_em"}
    if nome in por_mes:
        return PartitionSpec(campo(por_mes[nome], MonthTransform(), f"{por_mes[nome]}_mes", 1000))
    return UNPARTITIONED_PARTITION_SPEC


def caminho_local(uri: str) -> Path:
    """Converte um endereço file:// do Iceberg num caminho do sistema de arquivos."""
    partes = urlparse(uri)
    if partes.scheme in ("", "file"):
        caminho = url2pathname(unquote(partes.path)) if partes.scheme else uri
        return Path(caminho).resolve()
    raise ValueError(f"o lakehouse só aceita arquivos locais: {uri}")


@dataclass
class MudancasSCD:
    novos: list[tuple] = field(default_factory=list)
    alterados: list[tuple] = field(default_factory=list)
    removidos: list[dict] = field(default_factory=list)  # última versão de cada registro que sumiu
    mantidos: int = 0


class Lakehouse:
    def __init__(self, pasta: str | Path):
        self.pasta = Path(pasta).resolve()
        self.pasta.mkdir(parents=True, exist_ok=True)
        (self.pasta / "armazem").mkdir(exist_ok=True)
        self.catalogo = SqlCatalog(
            "observatorio",
            uri=f"sqlite:///{(self.pasta / 'catalogo.db').as_posix()}",
            warehouse=(self.pasta / "armazem").as_uri(),
            **{"py-io-impl": "pyiceberg.io.fsspec.FsspecFileIO"},
        )
        try:
            self.catalogo.create_namespace(NAMESPACE)
        except NamespaceAlreadyExistsError:
            pass
        for nome, esquema in ESQUEMAS.items():
            identificador = f"{NAMESPACE}.{nome}"
            try:
                tabela = self.catalogo.load_table(identificador)
            except NoSuchTableError:
                self.catalogo.create_table(identificador, schema=esquema, partition_spec=_particao(nome, esquema),
                                           properties=PROPRIEDADES)
                continue
            self._acrescentar_colunas(tabela, esquema)

    @staticmethod
    def _acrescentar_colunas(tabela: Table, esquema: Schema) -> None:
        """Evolução de esquema: uma coluna nova em ESQUEMAS entra na tabela que já existe.

        Os dados antigos não são regravados: nas linhas gravadas antes da mudança, a coluna nova vale nulo.
        """
        existentes = {campo.name for campo in tabela.schema().fields}
        novas = [campo for campo in esquema.fields if campo.name not in existentes]
        if novas:
            with tabela.update_schema() as atualizacao:
                for campo in novas:
                    atualizacao.add_column(campo.name, campo.field_type)
            log.info("%s: colunas novas no esquema: %s", tabela.name()[-1], ", ".join(c.name for c in novas))

    # Leitura e escrita ------------------------------------------------------
    def tabela(self, nome: str) -> Table:
        return self.catalogo.load_table(f"{NAMESPACE}.{nome}")

    def arrow(self, nome: str, linhas: list[dict]) -> pa.Table:
        # O esquema vem da tabela, e não de ESQUEMAS: ao criar a tabela, o Iceberg renumera os campos.
        return pa.Table.from_pylist(linhas, schema=self.tabela(nome).schema().as_arrow())

    def ler(self, nome: str, filtro=None, colunas: tuple[str, ...] = ("*",)) -> pa.Table:
        tabela = self.tabela(nome)
        if filtro is None:
            return tabela.scan(selected_fields=colunas).to_arrow()
        return tabela.scan(row_filter=filtro, selected_fields=colunas).to_arrow()

    def anexar(self, nome: str, linhas: list[dict]) -> int:
        if linhas:
            self.tabela(nome).append(self.arrow(nome, linhas))
        return len(linhas)

    def substituir_dia(self, nome: str, dia: dt.date, linhas: list[dict]) -> None:
        """Troca as linhas de um dia (para que rodar duas vezes no mesmo dia não duplique nada)."""
        self.tabela(nome).overwrite(self.arrow(nome, linhas), overwrite_filter=EqualTo("data", dia))

    def ler_desde(self, nome: str, coluna: str, desde: dt.datetime | dt.date, colunas=("*",)) -> pa.Table:
        return self.ler(nome, GreaterThanOrEqual(coluna, desde.isoformat()), colunas)

    # Histórico (SCD tipo 2) ---------------------------------------------------
    def atualizar_historico(self, nome: str, registros: list[dict], portais: set[str], hoje: dt.date) -> MudancasSCD:
        """Aplica a foto de hoje a uma tabela com histórico (SCD tipo 2), numa única transação.

        - registro novo: entra como versão atual a partir de hoje;
        - registro com campos versionados diferentes: a versão anterior é fechada (valido_ate = hoje)
          e a nova passa a ser a atual;
        - registro que sumiu do portal: a versão atual é fechada.

        A partição atual=true de cada portal é regravada inteira, e as versões fechadas são
        acrescentadas na partição atual=false.
        """
        chave = CHAVES_SCD[nome]
        campos_hash = CAMPOS_HASH[nome]
        filtro = And(EqualTo("atual", True), In("portal", sorted(portais)))
        atuais = {tuple(linha[c] for c in chave): linha for linha in self.ler(nome, filtro).to_pylist()}
        mudancas = MudancasSCD()
        novos_atuais: list[dict] = []
        fechados: list[dict] = []
        vistos: set[tuple] = set()

        for registro in registros:
            identificador = tuple(registro[c] for c in chave)
            if identificador in vistos:
                continue
            vistos.add(identificador)
            linha = {**registro, "hash_atributos": calcular_hash(registro, campos_hash), "valido_ate": None,
                     "atual": True}
            anterior = atuais.get(identificador)
            if anterior is None:
                linha["valido_de"] = hoje
                mudancas.novos.append(identificador)
            elif anterior["hash_atributos"] == linha["hash_atributos"]:
                linha["valido_de"] = anterior["valido_de"]
                mudancas.mantidos += 1
            else:
                linha["valido_de"] = hoje
                if anterior["valido_de"] != hoje:
                    fechados.append({**anterior, "valido_ate": hoje, "atual": False})
                mudancas.alterados.append(identificador)
            novos_atuais.append(linha)

        for identificador, anterior in atuais.items():
            if identificador not in vistos:
                fechados.append({**anterior, "valido_ate": hoje, "atual": False})
                mudancas.removidos.append(anterior)

        tabela = self.tabela(nome)
        with tabela.transaction() as transacao:
            transacao.overwrite(self.arrow(nome, novos_atuais), overwrite_filter=filtro)
            if fechados:
                transacao.append(self.arrow(nome, fechados))
        return mudancas

    # Manutenção -----------------------------------------------------------------
    def manutencao(self, manter_dias: int = 30) -> dict[str, int]:
        """Expira snapshots com mais de `manter_dias` dias e apaga os arquivos que nenhum snapshot usa."""
        limite = dt.datetime.now(dt.UTC) - dt.timedelta(days=manter_dias)
        apagados: dict[str, int] = {}
        for nome in ESQUEMAS:
            tabela = self.tabela(nome)
            atual = tabela.metadata.current_snapshot_id
            antigos = [s for s in tabela.metadata.snapshots
                       if s.timestamp_ms < limite.timestamp() * 1000 and s.snapshot_id != atual]
            if antigos:
                tabela.maintenance.expire_snapshots().older_than(limite).commit()
            apagados[nome] = self._apagar_orfaos(self.tabela(nome))
        return apagados

    def _apagar_orfaos(self, tabela: Table, idade_minima: dt.timedelta = dt.timedelta(hours=6)) -> int:
        base = caminho_local(tabela.location())
        if not base.exists():
            return 0
        usados: set[Path] = set()
        arquivos = tabela.inspect.all_files()
        usados.update(caminho_local(c) for c in arquivos.column("file_path").to_pylist())
        manifestos = tabela.inspect.all_manifests()
        usados.update(caminho_local(c) for c in manifestos.column("path").to_pylist())
        usados.update(caminho_local(s.manifest_list) for s in tabela.metadata.snapshots)
        usados.add(caminho_local(tabela.metadata_location))
        usados.update(caminho_local(e.metadata_file) for e in tabela.metadata.metadata_log)
        corte = dt.datetime.now().timestamp() - idade_minima.total_seconds()
        apagados = 0
        for arquivo in base.rglob("*"):
            if not arquivo.is_file() or arquivo.suffix not in (".parquet", ".avro", ".json"):
                continue
            if arquivo.resolve() in usados or arquivo.stat().st_mtime > corte:
                continue
            os.remove(arquivo)
            apagados += 1
        return apagados
