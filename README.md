# Observatório dos Dados Abertos

[![Testes](https://github.com/AmericoLV/observatorio-dados-abertos/actions/workflows/testes.yml/badge.svg)](https://github.com/AmericoLV/observatorio-dados-abertos/actions/workflows/testes.yml)
[![Observatório](https://github.com/AmericoLV/observatorio-dados-abertos/actions/workflows/observatorio.yml/badge.svg)](https://github.com/AmericoLV/observatorio-dados-abertos/actions/workflows/observatorio.yml)
[![Licença MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-blue.svg)](LICENSE)

Todo dia, por volta das 7h, este projeto confere a saúde de 13 portais públicos brasileiros de dados abertos e publica o resultado num painel:

### [americolv.github.io/observatorio-dados-abertos](https://americolv.github.io/observatorio-dados-abertos/)

Para cada um dos cerca de 7.400 conjuntos de dados, o observatório responde a quatro perguntas:

| Dimensão | Pergunta |
| --- | --- |
| **Atualizados** | O conjunto cumpre a periodicidade que o próprio portal declara? |
| **No ar** | O arquivo mais recente do conjunto ainda está disponível? |
| **Abertos** | A licença é aberta e há um arquivo em formato aberto, como CSV, JSON ou Parquet? |
| **Documentados** | A página tem descrição e informa de quanto em quanto tempo os dados mudam? |

O [mapa](https://americolv.github.io/observatorio-dados-abertos/mapa.html) mostra se os endereços publicados nos conjuntos podem ser localizados: o observatório sorteia endereços de cada conjunto e procura cada um no CNEFE, o cadastro de endereços do IBGE.

Cada conjunto também tem uma página com o histórico guardado no lakehouse: as versões dos metadados, os arquivos, as verificações, as colunas e as mudanças. As mudanças saem num [feed RSS](https://americolv.github.io/observatorio-dados-abertos/feed.xml), geral e por portal, para quem quiser ser avisado quando um arquivo sai do ar ou muda de colunas.

[![Página de um conjunto, com as verificações e as versões guardadas no lakehouse](docs/conjunto.png)](https://americolv.github.io/observatorio-dados-abertos/conjunto/cvm/8477d824-5cae-4652-b2ff-6888e7f61678.html)

Tudo roda de graça: a coleta é um workflow agendado do GitHub Actions, o histórico fica num lakehouse em Apache Iceberg guardado nos releases do repositório e o painel é um site estático no GitHub Pages. O [manual do desenvolvedor](docs/manual-do-desenvolvedor.md) explica o funcionamento por dentro.

[![Ranking dos 13 portais no painel](docs/painel.png)](https://americolv.github.io/observatorio-dados-abertos/)

## Primeira coleta (30/12/2026)

- **Tamanho:** 5.679 conjuntos e 62.483 arquivos nos 7 portais; 5.520 arquivos verificados em 30 minutos.
- **Ranking:** a CVM ficou em primeiro, com índice 99, seguida do ONS (93) e da ANEEL (90). O portal do Governo de São Paulo ficou em último, com 36.
- **Banco Central:** o valor mais recente de 1.306 séries trimestrais do SGS é de 2023, embora elas continuem no catálogo como trimestrais.
- **São Paulo:** 99 dos 468 conjuntos estão com o arquivo principal fora do ar; 82 deles não têm nenhum arquivo com endereço.
- **Belo Horizonte:** a Prefeitura informa a periodicidade de atualização em 1 dos 615 conjuntos.

Os números mudam a cada coleta; os do dia estão no [painel](https://americolv.github.io/observatorio-dados-abertos/).

## Mapa dos endereços

Muitos conjuntos publicam endereços: empresas, escolas, licenças, acidentes de trânsito. O observatório sorteia até 150 endereços do arquivo principal de cada um e procura cada endereço no CNEFE, o cadastro de endereços do IBGE, com o [geocodebr](https://github.com/ipea/geocodebr), do Ipea. Cada ponto do [mapa](https://americolv.github.io/observatorio-dados-abertos/mapa.html) é um endereço, na cor da precisão com que foi achado.

[![Mapa dos endereços de Belo Horizonte](docs/mapa.png)](https://americolv.github.io/observatorio-dados-abertos/mapa.html?portal=pbh)

Primeira amostra (31/12/2026):

- **Tamanho:** 101 conjuntos com endereços, em 4 portais, e 10.883 endereços procurados no CNEFE.
- **Precisão:** 47% dos endereços foram achados no número exato e 91% ao menos na rua. Só 5% ficaram no município ou não foram achados.
- **Comparação com as coordenadas publicadas:** 35 conjuntos também publicam coordenadas. Nos 2.190 endereços achados no número exato, o ponto do CNEFE ficou a 13 m da coordenada publicada, na mediana, e 97% ficaram a menos de 100 m.
- **Belo Horizonte:** a Prefeitura tem 91 dos 101 conjuntos, com 49% dos endereços no número exato e 93% ao menos na rua. No cadastro de atividades econômicas, são 89% no número exato.
- **Endereços por extenso:** no cadastro de bens tombados de Minas Gerais, o endereço é um texto livre, às vezes com o nome do prédio no lugar da rua, e 47% dos endereços só foram achados no município.

Com os seis portais novos, na noite de 31/12/2026, o mapa passou a ter 133 conjuntos de 10 portais e 14.409 endereços, de Recife a Porto Alegre e dos locais de votação do TSE em várias regiões:

[![Mapa dos endereços de todos os portais](docs/mapa-brasil.png)](https://americolv.github.io/observatorio-dados-abertos/mapa.html)

- **Precisão:** 41% dos endereços foram achados no número exato e 82% ao menos na rua. A queda em relação à primeira amostra vem dos portais novos, que publicam endereços com menos padrão que a Prefeitura de Belo Horizonte.
- **Recife:** 17 conjuntos e 1.534 endereços, 30% no número exato. Onde a Prefeitura também publica coordenadas, o ponto achado ficou a 22 m dela, na mediana.
- **Locais de votação do TSE:** 43% só foram achados no município. Em Palmas, os endereços seguem o sistema de quadras e alamedas (como "208 Sul, Alameda 13, lote 08"), e nenhum dos 29 locais de votação da amostra foi achado além do município.
- **Ainda crescendo:** 704 arquivos dos portais novos ficaram para as próximas execuções, porque a verificação tem um limite de 25 minutos por dia. Os conjuntos desses arquivos entram no mapa nos próximos dias.

## Portais monitorados

| Portal | Órgão | Esfera |
| --- | --- | --- |
| [dados.ons.org.br](https://dados.ons.org.br) | Operador Nacional do Sistema Elétrico | Federal |
| [dados.cvm.gov.br](https://dados.cvm.gov.br) | Comissão de Valores Mobiliários | Federal |
| [dadosabertos.aneel.gov.br](https://dadosabertos.aneel.gov.br) | Agência Nacional de Energia Elétrica | Federal |
| [dadosabertos.bcb.gov.br](https://dadosabertos.bcb.gov.br) | Banco Central do Brasil | Federal |
| [dados.mg.gov.br](https://dados.mg.gov.br) | Governo de Minas Gerais | Estadual |
| [dadosabertos.sp.gov.br](https://dadosabertos.sp.gov.br) | Governo de São Paulo | Estadual |
| [dados.pbh.gov.br](https://dados.pbh.gov.br) | Prefeitura de Belo Horizonte | Municipal |
| [dadosabertos.tse.jus.br](https://dadosabertos.tse.jus.br) | Tribunal Superior Eleitoral | Federal |
| [dados.es.gov.br](https://dados.es.gov.br) | Governo do Espírito Santo | Estadual |
| [dados.pe.gov.br](https://dados.pe.gov.br) | Governo de Pernambuco | Estadual |
| [dados.recife.pe.gov.br](https://dados.recife.pe.gov.br) | Prefeitura do Recife | Municipal |
| [dados.fortaleza.ce.gov.br](https://dados.fortaleza.ce.gov.br) | Prefeitura de Fortaleza | Municipal |
| [dadosabertos.poa.br](https://dadosabertos.poa.br) | Prefeitura de Porto Alegre | Municipal |

Todos usam o [CKAN](https://ckan.org) e respondem à API sem chave. O portal federal dados.gov.br ficou de fora porque a API dele exige cadastro, e o da Prefeitura de São Paulo, porque o `robots.txt` dele proíbe o acesso automatizado aos arquivos. Os seis últimos da tabela entraram em 31/12/2026, escolhidos entre os portais CKAN que respondem a partir dos servidores do GitHub Actions e que publicam endereços: eles levam o mapa a Recife, Fortaleza, Porto Alegre, Espírito Santo e aos locais de votação do TSE. Para incluir outro portal CKAN, basta acrescentar um bloco em [`src/observatorio/portais.toml`](src/observatorio/portais.toml).

## Arquitetura

```mermaid
flowchart LR
    subgraph Fontes["13 portais CKAN"]
        API["API package_search"]
        ARQ["Arquivos dos conjuntos<br/>CSV, Parquet, ZIP, APIs"]
    end
    subgraph Actions["GitHub Actions, todo dia por volta das 7h"]
        COL["Coleta e normalização<br/>Python"]
        VER["Verificação dos arquivos<br/>HEAD e leitura por trechos"]
        END["Amostra de endereços<br/>geocodebr + CNEFE (IBGE)"]
        IND["Indicadores<br/>DuckDB"]
        PAI["Painel, mapa, página de cada conjunto<br/>e feeds RSS: Jinja2 + Leaflet"]
    end
    subgraph Lake["Lakehouse Apache Iceberg<br/>PyIceberg + catálogo SQLite"]
        B["Bronze: bruto_conjuntos"]
        P["Prata: conjuntos e recursos (SCD 2), verificacoes,<br/>esquemas, eventos, amostras_enderecos, enderecos"]
        O["Ouro: indicadores_diarios"]
    end
    API --> COL --> B --> P
    ARQ --> VER --> P
    ARQ --> END --> P
    P --> IND --> O --> PAI
    PAI --> GP["GitHub Pages"]
    Lake <-->|"restaura e guarda<br/>a cada execução"| REL["Release 'dados'"]
```

## O que acontece a cada execução

1. **Coleta.** O workflow pede a lista completa de conjuntos de cada portal pela API `package_search`, em páginas de 500, em ordem fixa por nome, com uma pausa entre as páginas. Um portal que falha não interrompe os outros e é tentado de novo três minutos depois. Se ainda faltar algum portal, uma repescagem perto do meio-dia roda a coleta outra vez.
2. **Camada bruta (bronze).** O JSON original de cada conjunto novo ou alterado vai para a tabela `bruto_conjuntos`. Se uma regra mudar, dá para reprocessar a camada prata a partir dele.
3. **Histórico (SCD tipo 2).** As tabelas `conjuntos` e `recursos` guardam todas as versões, com `valido_de`, `valido_ate` e `atual`. Tudo acontece numa única transação Iceberg: a partição `atual=true` do portal é regravada e as versões fechadas são acrescentadas na partição `atual=false`.
4. **Verificação dos arquivos.** Cada conjunto tem um arquivo principal, o mais recente, de preferência em formato de dados. Ele é conferido todo dia nos conjuntos diários e pelo menos uma vez por semana nos demais. Nas séries temporais do Banco Central (SGS), o observatório pede à API só o último valor, que também mostra a data do dado mais novo.
5. **Colunas.** Em CSV, Parquet e ZIP, o observatório lê só o trecho do arquivo onde ficam as colunas, com pedidos HTTP `Range`: o começo do CSV, o rodapé do Parquet ou o índice do ZIP e o começo do CSV dentro dele. Quando as colunas mudam de um arquivo para o outro, isso vira um evento.
6. **Endereços.** Nos conjuntos com colunas de endereço, o observatório lê os primeiros 2 MB do arquivo principal, sorteia até 150 endereços e procura todos no CNEFE com o [geocodebr](https://github.com/ipea/geocodebr), do Ipea. Quando o arquivo também publica coordenadas, mede a distância entre o ponto publicado e o achado. A amostra de cada conjunto é refeita quando o arquivo muda e a cada 30 dias.
7. **Indicadores (ouro).** O DuckDB calcula os indicadores de cada conjunto, organização e portal. O resumo do dia vai para `indicadores_diarios`.
8. **Manutenção.** Snapshots com mais de 30 dias expiram, e os arquivos que nenhum snapshot usa são apagados, para o lakehouse não crescer sem controle.
9. **Painel.** O site é gerado com Jinja2, com uma página para cada conjunto e feeds RSS das mudanças. Só o mapa usa um serviço externo: os blocos de fundo do OpenStreetMap. As tabelas de conjuntos e de endereços também são publicadas em CSV, Parquet e JSON.

## Tabelas do lakehouse

| Tabela | Camada | O que guarda | Partição |
| --- | --- | --- | --- |
| `bruto_conjuntos` | Bronze | JSON original de cada conjunto novo ou alterado | mês da coleta |
| `conjuntos` | Prata | Uma linha por versão de cada conjunto (SCD tipo 2) | `atual`, `portal` |
| `recursos` | Prata | Uma linha por versão de cada arquivo (SCD tipo 2) | `atual`, `portal` |
| `verificacoes` | Prata | Cada verificação de arquivo: status HTTP, tempo, tamanho, data no servidor | mês da verificação |
| `esquemas` | Prata | As colunas de cada arquivo, sempre que mudam | sem partição |
| `eventos` | Prata | Conjuntos novos e removidos, arquivos que saíram ou voltaram ao ar, colunas que mudaram | mês do evento |
| `amostras_enderecos` | Prata | Cada amostra de endereços de um conjunto: colunas usadas, linhas lidas e resultado | mês da amostra |
| `enderecos` | Prata | Cada endereço sorteado, com as coordenadas, a precisão do geocodebr e a distância até a coordenada publicada | mês da amostra |
| `indicadores_diarios` | Ouro | Os indicadores de cada portal, um registro por dia | sem partição |

## Decisões de engenharia

- **Custo zero.** O GitHub Actions é gratuito em repositório público e o GitHub Pages hospeda o painel. Não há conta de nuvem nem cartão de crédito envolvidos.
- **Lakehouse guardado no release.** O lakehouse vai e volta entre as execuções como um arquivo compactado no release `dados`. Ficam as 7 cópias mais recentes, e cada uma é enviada antes de as antigas serem apagadas.
- **Histórico sem cluster.** O SCD tipo 2 é feito com o PyIceberg, sem Spark: regravar a partição atual de um portal e acrescentar as versões fechadas na mesma transação mantém as duas partes consistentes mesmo se a execução cair no meio.
- **Evolução de esquema.** Uma coluna nova no código entra sozinha na tabela Iceberg que já existe, sem regravar os dados antigos. Tabelas novas também são criadas no lakehouse de produção na primeira execução depois da mudança.
- **Leitura parcial de arquivos.** A classe `ArquivoRemoto` baixa só os blocos de 256 KB que o leitor pede. Com ela, o `pyarrow` lê o esquema de um Parquet de 15 MB baixando só o começo e o fim do arquivo, e o `zipfile` lê o cabeçalho de um CSV dentro de um ZIP.
- **Educação com os servidores.** O observatório se identifica no `User-Agent`, respeita o `robots.txt`, faz no máximo dois pedidos simultâneos por servidor e lê só os trechos de que precisa, em vez de baixar os arquivos inteiros.
- **Proteção contra coletas ruins.** Se um portal devolver menos da metade dos conjuntos da coleta anterior, a coleta do dia é descartada, para que uma falha da API não pareça uma remoção em massa.
- **Classificação conservadora.** Acesso negado, limite de acessos, tempo esgotado e erro de certificado contam como "inconclusivo" e ficam fora do percentual de arquivos no ar, porque podem ser bloqueios ao próprio observatório, que roda em servidores fora do Brasil.
- **Geolocalização sem API.** O geocodebr roda dentro da execução, sobre as tabelas do CNEFE (cerca de 1,1 GB, guardadas no cache do GitHub Actions), sem limite de consultas. Todos os endereços do dia vão numa única chamada, e só os municípios presentes na amostra são carregados na memória.
- **Coordenadas em UTM.** A Prefeitura de Belo Horizonte publica pontos em UTM (SIRGAS 2000). A conversão para latitude e longitude usa a série de Krüger, com a zona deduzida do ponto achado, e os testes a comparam com o pyproj.
- **Privacidade.** Das linhas dos arquivos, só as colunas de endereço e de coordenadas são lidas; o resto é descartado antes de qualquer gravação. Conjuntos em que cada linha descreve uma pessoa ou uma ocorrência policial, como as chamadas do SAMU ou os boletins de ocorrência, ficam fora do mapa: o endereço pode ser a casa de uma vítima ou de um paciente.
- **Página de cada conjunto.** Cerca de 7.400 páginas estáticas, geradas a cada execução a partir das tabelas do lakehouse. O endereço usa o id do CKAN, que não muda quando o conjunto é renomeado, e a página continua no ar quando o conjunto sai do portal.
- **Feeds RSS.** Os eventos dos últimos 30 dias viram um feed RSS 2.0 geral e um por portal, gerados com a biblioteca padrão do Python.
- **Repescagem.** Uma segunda execução agendada perto do meio-dia só coleta de novo quando a da manhã não aconteceu ou falhou em algum portal. Os horários evitam a hora cheia, quando o GitHub Actions tem mais fila e atrasa os agendamentos.
- **Testes sem internet.** Os 127 testes simulam as respostas dos servidores, inclusive os pedidos por trechos, trocam o geocodebr por uma versão falsa e rodam no Linux e no Windows a cada envio.

A [metodologia completa](https://americolv.github.io/observatorio-dados-abertos/metodologia.html) explica as regras de cada indicador e os limites da medição.

## Como rodar no seu computador

Precisa do Python 3.11 ou mais novo.

```bash
git clone https://github.com/AmericoLV/observatorio-dados-abertos.git
cd observatorio-dados-abertos
python -m venv .venv
source .venv/bin/activate        # no Windows: .venv\Scripts\activate
pip install -e ".[dev]"

pytest -q                                                            # testes
python -m observatorio executar --portais cvm,mg --limite-verificacoes 100
python -m http.server 8000 --bind 127.0.0.1 --directory site          # abra http://127.0.0.1:8000
```

Sem `--portais`, a coleta passa pelos 13 portais e leva alguns minutos. O lakehouse fica em `dados/lakehouse` e o painel em `site`. O comando `python -m observatorio painel` gera o painel de novo a partir do lakehouse, sem coletar nada.

Na primeira execução com endereços, o geocodebr baixa as tabelas do CNEFE (cerca de 1,1 GB) para o cache dele. Para pular a etapa de endereços, use `--sem-enderecos`.

## Como consultar os dados

A tabela de conjuntos do dia está publicada em Parquet, e o DuckDB lê direto do painel:

```sql
SELECT portal, situacao, count(*) AS conjuntos
FROM 'https://americolv.github.io/observatorio-dados-abertos/dados/conjuntos.parquet'
GROUP BY ALL
ORDER BY portal, conjuntos DESC;
```

Os endereços da amostra também estão publicados. Esta consulta mostra, por portal, a parte dos endereços achada no número exato:

```sql
SELECT portal, count(*) AS enderecos,
       round(100 * avg(CASE WHEN precisao = 'numero' THEN 1 ELSE 0 END)) AS pct_numero_exato
FROM 'https://americolv.github.io/observatorio-dados-abertos/dados/enderecos.parquet'
GROUP BY portal
ORDER BY pct_numero_exato DESC;
```

O lakehouse completo, com o histórico, pode ser lido com o PyIceberg depois de uma execução local:

```python
from pyiceberg.expressions import EqualTo
from observatorio.lakehouse import Lakehouse

lakehouse = Lakehouse("dados/lakehouse")
versoes = lakehouse.ler("conjuntos", EqualTo("portal", "cvm")).to_pylist()   # todas as versões, com o histórico
tabela = lakehouse.tabela("indicadores_diarios")
for snapshot in tabela.metadata.snapshots:                 # viagem no tempo do Iceberg
    print(snapshot.snapshot_id, tabela.scan(snapshot_id=snapshot.snapshot_id).to_arrow().num_rows)
```

As cópias diárias do lakehouse de produção ficam no [release `dados`](https://github.com/AmericoLV/observatorio-dados-abertos/releases/tag/dados). Os caminhos gravados nos metadados do Iceberg apontam para `/tmp/observatorio`, a pasta usada no GitHub Actions; para abrir uma cópia, extraia o arquivo nessa pasta num Linux.

## Estrutura do repositório

```text
src/observatorio/
├── portais.toml       portais monitorados
├── ckan.py            coleta dos metadados pela API do CKAN
├── normalizacao.py    periodicidade, formatos, licenças e arquivo principal
├── rede.py            sessão HTTP, limite por servidor, robots.txt e leitura por trechos
├── esquema.py         colunas de CSV, Parquet e ZIP remotos
├── verificacao.py     verificação dos arquivos e escolha do que verificar no dia
├── enderecos.py       amostra de endereços, geocodebr e comparação com as coordenadas
├── lakehouse.py       tabelas Iceberg, SCD tipo 2 e manutenção
├── indicadores.py     indicadores de cada conjunto e agregados em DuckDB
├── pipeline.py        uma execução completa, do começo ao fim
├── site.py            geração do painel
├── templates/         páginas HTML (Jinja2)
└── estaticos/         CSS, JavaScript, Leaflet e ícone
tests/                 testes com pytest, sem acesso à internet
docs/                  manual do desenvolvedor e imagens
.github/workflows/     testes a cada envio e execução diária do observatório
```

## Limitações

- A periodicidade é a que o portal declara. Um conjunto que nunca declarou periodicidade não pode estar atrasado; conta como atualizado se mudou nos últimos 12 meses.
- Só o arquivo principal de cada conjunto é verificado.
- Nas APIs que não são séries do SGS, não há como saber a data do dado mais novo; vale a data registrada no portal.
- Alguns portais bloqueiam acessos automatizados. Nesses dias, o painel mantém os números da última coleta bem-sucedida e mostra um aviso.
- A amostra de endereços vem do começo de cada arquivo e o CNEFE é do Censo de 2022: ruas abertas ou renomeadas depois disso podem não ser achadas. Conjuntos sem coluna de número só podem ser achados até a rua.

## Licença

O código está sob a [licença MIT](LICENSE). Os dados coletados continuam sob as licenças de cada portal.

---

## English summary

**Open Data Observatory** checks the health of 13 Brazilian government open data portals (about 7,400 datasets) every day and publishes the results at [americolv.github.io/observatorio-dados-abertos](https://americolv.github.io/observatorio-dados-abertos/). For each dataset it measures whether it is **up to date** against the publisher's own declared frequency, whether its main file is **online**, whether it is **open** (open license and open format) and whether it is **documented**. A scheduled GitHub Actions workflow collects CKAN metadata, keeps full history in an **Apache Iceberg** lakehouse (PyIceberg with a SQLite catalog, bronze/silver/gold layers, SCD type 2 written as a single Iceberg transaction), checks files with HTTP `HEAD` and `Range` requests (reading only a CSV header, a Parquet footer or a ZIP index), computes indicators with **DuckDB** and publishes a static dashboard on GitHub Pages. An address **map** samples up to 150 addresses from each dataset that publishes them, geocodes them against IBGE's national address file (CNEFE) with Ipea's **geocodebr**, and, when the dataset also publishes coordinates, measures how far the published point is from the geocoded one. In the first sample, 47% of 10,883 addresses matched the exact house number, and for those matches the geocoded point was a median of 13 m from the coordinates published by the portal itself. Every dataset gets a static page with its history from the lakehouse (metadata versions, files, checks, columns and events), and the events are published as RSS feeds, one for all portals and one per portal. The lakehouse is persisted between runs as a GitHub release asset, so the whole project runs at no cost.
