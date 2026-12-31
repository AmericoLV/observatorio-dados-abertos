# Manual do desenvolvedor

Este manual explica como o Observatório dos Dados Abertos funciona por dentro: o que acontece em cada execução, o papel de cada arquivo, como os dados ficam guardados, como cada número do painel é calculado e como mudar o projeto sem quebrar nada. O [README](../README.md) mostra o projeto para quem chega; este documento é para quem vai manter ou explicar o código.

**Por onde começar.** Para entender o projeto de ponta a ponta, leia nesta ordem: a seção 1 (o que ele faz), a 2 (uma execução, passo a passo), a 5 (o lakehouse e o histórico) e a 13 (por que cada escolha foi feita). As outras seções servem de consulta quando for mexer numa parte específica. Os termos técnicos estão explicados no glossário, na seção 14.

## Sumário

1. [O projeto em poucas palavras](#1-o-projeto-em-poucas-palavras)
2. [Uma execução, do começo ao fim](#2-uma-execução-do-começo-ao-fim)
3. [Mapa do código](#3-mapa-do-código)
4. [Módulo por módulo](#4-módulo-por-módulo)
5. [O lakehouse por dentro](#5-o-lakehouse-por-dentro)
6. [Como os indicadores são calculados](#6-como-os-indicadores-são-calculados)
7. [O mapa dos endereços](#7-o-mapa-dos-endereços)
8. [O painel](#8-o-painel)
9. [Os workflows do GitHub Actions](#9-os-workflows-do-github-actions)
10. [Rodar no seu computador](#10-rodar-no-seu-computador)
11. [Testes](#11-testes)
12. [Tarefas comuns](#12-tarefas-comuns)
13. [Decisões de projeto e alternativas descartadas](#13-decisões-de-projeto-e-alternativas-descartadas)
14. [Glossário](#14-glossário)

---

## 1. O projeto em poucas palavras

Todo dia, por volta das 7h (horário de Brasília), um workflow do GitHub Actions:

1. baixa os metadados de cerca de 7.400 conjuntos de dados de 13 portais públicos que usam o CKAN;
2. guarda o histórico desses metadados num lakehouse em Apache Iceberg;
3. confere se o arquivo principal de cada conjunto ainda está no ar e lê as colunas dele;
4. sorteia endereços dos conjuntos que publicam endereços e procura cada um no CNEFE, o cadastro de endereços do IBGE;
5. calcula os indicadores de cada conjunto e de cada portal com DuckDB;
6. gera um site estático, com uma página por conjunto e feeds RSS das mudanças, e o publica no GitHub Pages.

Se algum portal não responder, ele é tentado de novo na mesma execução, e uma repescagem perto do meio-dia roda tudo outra vez.

Nada disso custa dinheiro: o GitHub Actions é gratuito em repositório público, o lakehouse fica guardado como arquivo nos releases do repositório, e o site é estático.

| Tecnologia | Para que serve aqui |
| --- | --- |
| Python 3.11+ | Todo o código. |
| API do CKAN (`package_search`) | Lista de conjuntos e arquivos de cada portal. |
| Requests e HTTP `HEAD`/`Range` | Verificar arquivos e ler só os trechos necessários. |
| Apache Iceberg, com PyIceberg e catálogo SQLite | Tabelas com histórico, transações e snapshots, sem servidor. |
| DuckDB | Indicadores agregados e resumo do mapa, em SQL. |
| geocodebr (Ipea) e CNEFE (IBGE) | Achar as coordenadas dos endereços, sem limite de consultas. |
| Jinja2 | Gerar as páginas HTML do painel. |
| `xml.etree.ElementTree` (biblioteca padrão) | Gerar os feeds RSS. |
| Leaflet e OpenStreetMap | O mapa interativo. |
| GitHub Actions, Pages e Releases | Agendar, publicar o site e guardar o lakehouse. |
| pytest e ruff | Testes automáticos e padrão de código. |

---

## 2. Uma execução, do começo ao fim

```mermaid
flowchart TD
    A0["GitHub Actions: 9h37 UTC (6h37 em Brasília)<br/>ou repescagem às 14h37 UTC"] --> A1{"Precisa rodar?<br/>(job decidir)"}
    A1 -->|"não: a coleta de hoje está completa"| FIM["Termina sem mudar nada"]
    A1 -->|sim| B["Restaura o lakehouse do release 'dados'"]
    B --> C["Restaura as tabelas do CNEFE do cache"]
    C --> D["python -m observatorio executar"]
    D --> E["1. Coleta dos metadados (ckan.py)"]
    E --> F["2. Histórico SCD tipo 2 e camada bruta (lakehouse.py)"]
    F --> G["3. Estado atual e arquivo principal de cada conjunto"]
    G --> H["4. Verificação dos arquivos (verificacao.py)"]
    H --> I["5. Amostra e geolocalização de endereços (enderecos.py)"]
    I --> J["6. Indicadores com DuckDB (indicadores.py)"]
    J --> K["7. Manutenção do lakehouse"]
    K --> L["8. Painel, páginas dos conjuntos e feeds RSS (site.py)"]
    L --> M["Guarda o lakehouse no release 'dados'"]
    M --> N["Publica o painel no GitHub Pages"]
```

O passo a passo abaixo segue a função `executar()` de `src/observatorio/pipeline.py`, que é o coração do projeto.

1. **Coleta.** Para cada portal de `portais.toml`, `ckan.coletar_pacotes()` pede todos os conjuntos à API, em páginas de 500, ordenadas por nome. Cada pacote do CKAN vira um registro de conjunto e uma lista de registros de arquivos (`normalizacao.converter_pacote()`). Se um portal falha, os outros continuam; depois da primeira passada, os portais que falharam são tentados de novo uma vez, três minutos depois (`Opcoes.espera_nova_tentativa`). O resumo registra o número de tentativas de cada portal e, se a segunda também falhar, o erro.
2. **Proteção contra coleta ruim.** Se um portal devolve menos da metade dos conjuntos da coleta anterior, a coleta dele é descartada no dia. Sem isso, uma falha da API pareceria uma remoção em massa no histórico.
3. **Histórico.** `Lakehouse.atualizar_historico()` compara a foto de hoje com a versão atual de cada conjunto e de cada arquivo e grava as mudanças no formato SCD tipo 2 (seção 5). O JSON original de cada conjunto novo ou alterado vai para a tabela `bruto_conjuntos`.
4. **Estado atual.** `_estado_atual()` lê a versão atual de todos os conjuntos, inclusive dos portais que falharam hoje, e escolhe o arquivo principal de cada um (`escolher_principal()`).
5. **Verificações.** `verificacao.escolher_alvos()` monta a lista do dia (no máximo 2.500 arquivos) e `verificar_todos()` confere cada arquivo em paralelo. Quando dá, lê as colunas. Mudanças viram eventos: arquivo que saiu do ar, que voltou, colunas que mudaram. Um arquivo principal que só trocou de Parquet para CSV, com as mesmas colunas, não vira evento (`esquema.mudanca_de_colunas()`).
6. **Endereços.** `enderecos.escolher_candidatos()` escolhe os conjuntos com colunas de endereço que precisam de amostra hoje, `amostrar_todos()` lê o começo dos arquivos e sorteia os endereços, e `geolocalizar_com_geocodebr()` procura todos de uma vez no CNEFE. Se essa etapa falhar, o erro vai para o resumo e o resto da execução segue; o mapa continua com as amostras anteriores.
7. **Indicadores.** `indicadores.avaliar_conjunto()` avalia cada conjunto e `indicadores.agregar()` soma por portal e por organização em SQL, no DuckDB. O resumo de cada portal no dia vai para `indicadores_diarios`.
8. **Manutenção.** Snapshots do Iceberg com mais de 30 dias expiram e os arquivos que nenhum snapshot usa são apagados.
9. **Painel.** `pipeline._historicos()` lê do lakehouse o histórico de cada conjunto (versões, arquivos, verificações dos últimos 60 dias, colunas e eventos), e `site.gerar()` escreve as páginas HTML, uma página por conjunto, os feeds RSS, os arquivos de dados e os arquivos estáticos na pasta `site`.

Depois do Python, o workflow compacta a pasta do lakehouse, envia o arquivo para o release `dados` e apaga as cópias além das 7 mais recentes. Por fim, publica a pasta `site` no GitHub Pages.

A repescagem das 14h37 UTC passa pelo mesmo caminho, mas antes o job `decidir` lê o `ultima_execucao.json` publicado no painel. Se a coleta de hoje aconteceu e nenhum portal ficou com erro, a repescagem termina ali, sem restaurar nem gravar nada.

---

## 3. Mapa do código

```text
observatorio-dados-abertos/
├── src/observatorio/
│   ├── __main__.py        linha de comando (executar, painel)
│   ├── config.py          constantes e leitura de portais.toml
│   ├── portais.toml       os portais monitorados
│   ├── ckan.py            coleta dos metadados pela API do CKAN
│   ├── normalizacao.py    periodicidade, formatos, licenças, estrelas e arquivo principal
│   ├── rede.py            sessão HTTP, limite por servidor, robots.txt e leitura por trechos
│   ├── esquema.py         colunas de CSV, Parquet e ZIP remotos
│   ├── verificacao.py     verificação dos arquivos e escolha do que verificar no dia
│   ├── enderecos.py       amostra de endereços, geocodebr e comparação com coordenadas
│   ├── lakehouse.py       tabelas Iceberg, SCD tipo 2 e manutenção
│   ├── indicadores.py     indicadores de cada conjunto e agregados em DuckDB
│   ├── pipeline.py        uma execução completa, do começo ao fim
│   ├── site.py            painel, página de cada conjunto, feeds RSS e arquivos de dados
│   ├── templates/         páginas HTML (Jinja2), entre elas conjunto.html
│   └── estaticos/         CSS, JavaScript, Leaflet e ícone
├── tests/                 testes com pytest, sem acesso à internet
├── docs/                  este manual e as imagens do README
├── .github/workflows/     testes.yml e observatorio.yml
└── pyproject.toml         dependências, versão e configuração do ruff e do pytest
```

As pastas `dados/` (lakehouse local) e `site/` (painel gerado) não vão para o Git: estão no `.gitignore`.

---

## 4. Módulo por módulo

### `config.py` e `portais.toml`

`portais.toml` lista os portais. Cada bloco `[[portal]]` tem `id`, `nome`, `orgao`, `esfera` e `url`, e pode ter `uf` e `municipio`, usados quando um arquivo de endereços não traz essas colunas (a Prefeitura de Belo Horizonte só publica endereços de BH). `carregar_portais()` lê o arquivo e recusa ids repetidos.

`config.py` também define o fuso (`America/Sao_Paulo`), os endereços do projeto e do painel e o `User-Agent` com que o observatório se identifica para os servidores.

### `ckan.py`

`coletar_pacotes()` chama `/api/3/action/package_search` com `rows=500`, `start` e `sort=name asc`. A ordem fixa por nome evita que um conjunto alterado durante a coleta troque de página. Há uma pausa de 1 segundo entre as páginas, e os repetidos são removidos pelo id. A sessão usada aqui tenta de novo até 4 vezes em falhas temporárias, porque sem a coleta o portal fica sem dados novos no dia.

### `normalizacao.py`

Cada portal escreve periodicidade, formato e licença do seu jeito. Este módulo traduz esses campos para categorias fixas.

- **Periodicidade.** `normalizar_periodicidade()` procura padrões no texto ("diária", "mensal", "a cada 15 dias"). Quando o texto cita mais de uma, vale a mais longa, para não acusar atraso de quem cumpre a mais lenta. "Sob demanda" e textos não reconhecidos viram `irregular`; texto vazio vira `nao_declarada`. A periodicidade pode estar em campos diferentes e nos `extras` do CKAN (`extrair_periodicidade()`).
- **Formatos.** `normalizar_formato()` padroniza o formato informado e, quando ele é vago ("URL", "arquivo"), usa a extensão do endereço.
- **Licença e estrelas.** `licenca_e_aberta()` compara o `license_id` com uma lista de licenças abertas. `estrelas()` aplica a escala de Tim Berners-Lee até a terceira estrela: licença aberta, formato estruturado e formato não proprietário.
- **Descrição.** `tem_descricao()` exige pelo menos 40 caracteres de texto, sem contar marcação HTML ou Markdown.
- **Hash.** `calcular_hash()` resume os campos versionados de um registro. Se o hash muda, nasce uma versão nova no histórico.
- **Arquivo principal.** `escolher_principal()` escolhe o arquivo que representa o conjunto: o mais recente, e entre arquivos do mesmo dia, o formato mais fácil de ler (Parquet, depois CSV, depois JSON). PDFs, páginas HTML e documentação de API só entram quando o conjunto não tem outra coisa.

### `rede.py`

- `criar_sessao()` cria uma sessão HTTP com o `User-Agent` do projeto e novas tentativas em respostas 429, 502, 503 e 504, respeitando o cabeçalho `Retry-After`.
- `LimitePorServidor` garante no máximo 2 pedidos simultâneos por servidor, com um intervalo mínimo entre eles. É o que impede o observatório de sobrecarregar um portal.
- `Robots` baixa o `robots.txt` de cada servidor uma vez e responde se um endereço pode ser acessado.
- `ArquivoRemoto` é um arquivo que só baixa os trechos lidos, em blocos de 256 KB, com pedidos HTTP `Range`. Com ele, o `pyarrow` lê o esquema de um Parquet baixando só o começo e o fim, e o `zipfile` lê o índice de um ZIP sem baixar tudo. Há um limite de 8 MB por arquivo. Quando o servidor não aceita `Range`, só o primeiro bloco fica disponível.

### `esquema.py`

Descobre as colunas de um arquivo remoto. Para CSV, lê os primeiros 64 KB e escolhe o delimitador mais frequente na primeira linha (`;`, `,`, tabulação ou `|`). Para texto, tenta UTF-8 e, se falhar, Windows-1252, comum nos portais brasileiros (`decodificar()`). Para Parquet, lê o rodapé. Para ZIP, abre o primeiro CSV ou TXT de dentro dele. A `assinatura` de um esquema é um resumo das colunas, usado para saber se elas mudaram.

- `abrir_amostra()` descomprime um CSV comprimido com gzip (`.csv.gz`, comum no portal de Minas Gerais), mesmo que o trecho lido termine no meio do arquivo, e recusa um arquivo binário. Sem isso, os bytes comprimidos viravam "colunas" sem sentido, diferentes a cada leitura.
- `mudanca_de_colunas()` diz o que mudou entre duas leituras, ou `None` se nada mudou de fato. Quando o arquivo passa de Parquet para CSV, só os nomes contam (a leitura do Parquet traz o tipo de cada coluna, como `valor:double`, e a do CSV não). Uma leitura anterior ilegível também não conta como mudança (`legivel()`).

### `verificacao.py`

Confere se o arquivo principal de cada conjunto está no ar.

- **Três caminhos.** Séries temporais do Banco Central (SGS) são conferidas pela API do SGS, que devolve o último valor e a data dele. Arquivos CSV, Parquet e ZIP são conferidos com um pedido do primeiro trecho (`RANGE`), que também permite ler as colunas. Os demais endereços recebem um `HEAD` e, se o servidor recusar, um `GET` de um byte.
- **Classificação.** Respostas 2xx e 3xx são `ok`; 404 e 410, `quebrado`; 5xx, `erro_servidor`. Acesso negado (401, 403), limite de acessos (429), tempo esgotado e erro de certificado são `inconclusivo`, porque podem ser bloqueios ao próprio observatório, que roda em servidores fora do Brasil. Uma página HTML no lugar de um arquivo de dados conta como `quebrado`.
- **O que verificar hoje.** `escolher_alvos()` coloca primeiro os arquivos nunca verificados e os que mudaram de endereço, depois os mais atrasados. Conjuntos diários são verificados todo dia; os demais, pelo menos uma vez por semana (`intervalo_de_verificacao()`). Empates são sorteados com uma semente que depende da data.
- **Paralelismo.** `verificar_todos()` usa 12 threads, intercala os servidores e para de começar verificações novas depois de 25 minutos. O que sobra fica para o dia seguinte.

### `enderecos.py`

É o módulo do mapa. A seção 7 explica o fluxo; aqui estão as peças.

- `mapear_colunas()` reconhece as colunas de endereço pelo nome exato, depois de tirar acentos e trocar espaços por `_` (`chave_coluna()`). A lista de nomes aceitos fica em `NOMES_DE_COLUNA`, do preferido para o menos preferido.
- `separar_numero()` e `ler_por_extenso()` tiram o número e o bairro de endereços escritos por extenso, como "Rua Frei Orlando nº 404 - Centro".
- `limpar_numero()`, `limpar_cep()` e `numero_do_complemento()` limpam cada parte.
- `coordenada_publicada()`, `utm_para_graus()`, `distancia_m()` e `comparar()` tratam as coordenadas que o próprio arquivo publica.
- `baixar_inicio()`, `baixar_inicio_zip()` e `ler_tabela()` leem o começo do arquivo.
- `extrair_enderecos()` e `sortear()` montam a amostra.
- `escolher_candidatos()`, `amostrar()` e `amostrar_todos()` decidem e executam as amostras do dia.
- `dados_de_pessoas()` tira do mapa os conjuntos em que cada linha descreve uma pessoa ou uma ocorrência policial (seção 7).
- `geolocalizar_com_geocodebr()` chama o geocodebr; `montar_linhas()` monta as linhas das tabelas; `resumir_mapa()` prepara os dados do painel com DuckDB.

### `lakehouse.py`

A classe `Lakehouse` abre o catálogo SQLite, cria as tabelas que faltam e oferece operações simples: `ler()`, `ler_desde()`, `anexar()`, `substituir_dia()`, `atualizar_historico()` e `manutencao()`. A seção 5 descreve as tabelas.

### `indicadores.py`

Avalia cada conjunto (`avaliar_conjunto()`) e agrega por portal e por organização (`agregar()`), com uma consulta SQL no DuckDB. A seção 6 explica as regras.

### `pipeline.py`

`Opcoes` guarda as opções de uma execução (portais, limites de tempo e de quantidade, espera antes da nova tentativa de coleta). `executar()` faz a execução completa e devolve um resumo, que também é gravado em `ultima_execucao.json`. `_historicos()` lê de uma vez as tabelas `conjuntos`, `recursos`, `verificacoes` (60 dias), `esquemas` e `eventos` e agrupa as linhas por conjunto, para as páginas de cada um. `regerar_painel()` gera o painel de novo a partir do lakehouse, sem coletar nada, o que é útil para mudar só o visual.

### `site.py`, `templates/` e `estaticos/`

`gerar()` apaga a pasta do site, renderiza as páginas com Jinja2 e grava os arquivos de dados. O Jinja2 escapa todo texto vindo dos portais, para que um título com `<script>` apareça como texto. Os filtros `numero`, `porcentagem`, `data_br`, `data_hora`, `dias`, `metros`, `tamanho` e `duracao` formatam os números no padrão brasileiro. A seção 8 lista as páginas.

Peças da página de cada conjunto e dos feeds:

- `caminho_conjunto()` dá o endereço da página: `conjunto/<portal>/<id do CKAN>.html`. Um id com caracteres que não servem num nome de arquivo vira um resumo SHA-1.
- `montar_versoes()` ordena as versões do SCD tipo 2 e compara cada uma com a anterior, campo a campo, para mostrar o que mudou ("Título: Escolas → Escolas municipais").
- `montar_recursos()` mostra os arquivos que o conjunto tem hoje, com o número de versões de cada um, e conta os que saíram do portal.
- `montar_esquemas()` mostra as colunas a cada mudança.
- `escrever_feed()` monta um feed RSS 2.0 com `xml.etree.ElementTree`, que escapa o texto dos portais.
- As páginas em subpastas recebem `raiz="../../"`, o caminho de volta à raiz do site, e o modelo `base.html` o usa em todos os links.

### `__main__.py`

A linha de comando. `python -m observatorio executar` roda tudo; `python -m observatorio painel` só gera o painel. O comando devolve erro (código 1) apenas quando todos os portais falharam.

---

## 5. O lakehouse por dentro

### Onde fica

```text
dados/lakehouse/                  (no GitHub Actions: /tmp/observatorio/lakehouse)
├── catalogo.db                   catálogo SQLite: o endereço dos metadados atuais de cada tabela
├── ultima_execucao.json          resumo da última execução
└── armazem/observatorio.db/
    └── <tabela>/
        ├── metadata/             arquivos de metadados do Iceberg (JSON e Avro)
        └── data/                 arquivos Parquet com os dados, separados por partição
```

O catálogo do Iceberg normalmente é um serviço (como o AWS Glue Data Catalog). Aqui ele é um arquivo SQLite, o que permite guardar o lakehouse inteiro numa pasta e levá-lo de uma execução para outra como um arquivo compactado.

### As tabelas

| Tabela | Camada | Uma linha por | Partição |
| --- | --- | --- | --- |
| `bruto_conjuntos` | Bronze | conjunto novo ou alterado, com o JSON original do CKAN | mês da coleta |
| `conjuntos` | Prata | versão de cada conjunto (SCD tipo 2) | `atual`, `portal` |
| `recursos` | Prata | versão de cada arquivo (SCD tipo 2) | `atual`, `portal` |
| `verificacoes` | Prata | verificação de arquivo: status, tempo, tamanho, data no servidor | mês da verificação |
| `esquemas` | Prata | conjunto de colunas de um arquivo, sempre que muda | sem partição |
| `eventos` | Prata | mudança: conjunto novo ou removido, arquivo fora do ar ou de volta, colunas | mês do evento |
| `amostras_enderecos` | Prata | tentativa de amostra de endereços de um conjunto | mês da amostra |
| `enderecos` | Prata | endereço sorteado, com o resultado do geocodebr | mês da amostra |
| `indicadores_diarios` | Ouro | portal por dia | sem partição |

Os esquemas ficam no dicionário `ESQUEMAS` de `lakehouse.py`. Todos os campos aceitam nulo, e cada tabela é criada automaticamente na primeira vez que o `Lakehouse` abre a pasta, inclusive num lakehouse antigo: foi assim que as tabelas de endereços apareceram no lakehouse de produção.

Uma coluna nova em `ESQUEMAS` também entra sozinha numa tabela que já existe (`_acrescentar_colunas()`). É a evolução de esquema do Iceberg: os arquivos antigos não são regravados, e nas linhas antigas a coluna nova vale nulo. A coluna `versao_regras` de `amostras_enderecos` entrou assim. Renomear ou apagar uma coluna não é feito automaticamente; isso exige uma mudança pensada caso a caso.

### SCD tipo 2, com um exemplo

As tabelas `conjuntos` e `recursos` guardam todas as versões de cada registro, com três colunas de controle: `valido_de`, `valido_ate` e `atual`. Imagine um conjunto "Escolas" que muda de título no dia 31:

| conjunto | titulo | valido_de | valido_ate | atual |
| --- | --- | --- | --- | --- |
| escolas | Escolas | 30/12 | 31/12 | false |
| escolas | Escolas municipais | 31/12 | | true |

Em cada coleta, `atualizar_historico()`:

1. lê a versão atual de cada registro dos portais coletados;
2. calcula o hash dos campos versionados de cada registro de hoje;
3. se o registro é novo, ele entra como versão atual; se o hash mudou, a versão anterior é fechada (`valido_ate` = hoje, `atual` = false) e a nova entra; se o registro sumiu do portal, a versão atual é fechada;
4. numa única transação do Iceberg, regrava a partição `atual=true` dos portais coletados e acrescenta as versões fechadas na partição `atual=false`.

A transação única é o que garante consistência: se a execução cair no meio, nenhuma das duas partes fica gravada pela metade. Rodar duas vezes no mesmo dia não cria versões novas, porque o hash é o mesmo.

### Snapshots e viagem no tempo

Cada gravação no Iceberg cria um snapshot, uma foto da tabela naquele momento. Dá para ler a tabela como ela estava num snapshot antigo (o README tem um exemplo em Python). A manutenção expira os snapshots com mais de 30 dias e apaga os arquivos Parquet e de metadados que nenhum snapshot usa, desde que tenham mais de 6 horas.

### Abrir uma cópia de produção

O release [`dados`](https://github.com/AmericoLV/observatorio-dados-abertos/releases/tag/dados) guarda as 7 cópias mais recentes, como `lakehouse-AAAAMMDD-HHMM.tar.gz`. Os metadados do Iceberg guardam caminhos absolutos que começam em `/tmp/observatorio`, a pasta usada no GitHub Actions. Para abrir uma cópia com o PyIceberg, extraia o arquivo nessa pasta num Linux (ou no WSL). No Windows também dá, com uma unidade virtual:

```powershell
mkdir C:\lake\tmp\observatorio
tar -xzf lakehouse-AAAAMMDD-HHMM.tar.gz -C C:\lake\tmp\observatorio
subst T: C:\lake          # o caminho /tmp/observatorio passa a ser T:\tmp\observatorio
cd T:\
python -m observatorio painel --lakehouse T:\tmp\observatorio\lakehouse --site C:\lake\site
subst T: /D               # desfaz a unidade no fim
```

O comando `painel` gera o painel de produção no seu computador, sem coletar nada. Para só consultar os dados, dá para ler os Parquet de `armazem/observatorio.db/<tabela>/data/` direto com o DuckDB, lembrando que podem existir arquivos de snapshots antigos ainda não apagados.

---

## 6. Como os indicadores são calculados

Cada conjunto recebe quatro respostas, de sim ou não, e cada portal recebe o percentual de "sim".

### Atualizados

1. **Data da última atualização.** `data_de_atualizacao()` usa a melhor evidência disponível, nesta ordem: a data do último valor da série (SGS do Banco Central); a data do arquivo informada pelo servidor (`Last-Modified`), se o portal não registrou um arquivo mais novo depois da verificação; a data do arquivo registrada no portal; a data da última alteração dos metadados. Em conjuntos servidos por API, vale a data mais recente registrada no portal, porque a data do recurso é a do cadastro do endereço.
2. **Prazo.** `limite_de_dias()` dá o dobro da periodicidade, com folga mínima de 3 dias. Nas séries do SGS, cuja data é a do período de referência, o prazo é de três períodos, com mínimo de 7 dias.
3. **Situação.** Dentro do prazo, `em_dia`; fora, `atrasado`; sem periodicidade regular, `sem_periodicidade`. Um conjunto sem periodicidade conta como atualizado se mudou nos últimos 12 meses.

Exemplo: um conjunto mensal (31 dias) tem prazo de 62 dias. Atualizado há 70 dias, está atrasado.

### No ar

O resultado da última verificação. `ok` conta como sim; `quebrado` e `erro_servidor`, como não; `inconclusivo` e `nao_verificado` ficam fora da conta.

### Abertos

Licença aberta e pelo menos um arquivo em formato aberto e estruturado (CSV, JSON, Parquet, XML, ODS e outros). Um ZIP conta quando a verificação confirma que ele tem um CSV dentro.

### Documentados

Descrição com pelo menos 40 caracteres e periodicidade declarada.

### Índice

A média simples das quatro dimensões, de 0 a 100 (`indice()`). Quando ainda não há verificações, "No ar" fica de fora e o índice usa as outras três. As agregações ficam na consulta `_SQL_AGREGADO`, executada no DuckDB sobre uma tabela Arrow com os conjuntos avaliados.

---

## 7. O mapa dos endereços

O mapa responde a uma pergunta de qualidade: os endereços que os portais publicam podem ser colocados num mapa? Ele não entra no índice dos portais.

### O fluxo

1. **Candidatos.** `escolher_candidatos()` aceita um conjunto quando: o arquivo principal estava no ar na última verificação; o esquema dele é CSV ou ZIP com CSV; as colunas têm um logradouro e dá para saber o município e o estado, pelas colunas ou pelo portal; o título não diz que o conjunto foi descontinuado ou desativado; e o conjunto não descreve pessoas nem ocorrências policiais (veja "Dados sobre pessoas", abaixo).
2. **Quando refazer.** Primeiro os conjuntos nunca amostrados, os que mudaram de arquivo e os que foram amostrados com regras antigas (a constante `VERSAO_REGRAS` fica gravada em cada amostra). Uma amostra bem-sucedida é refeita depois de 30 dias; uma que falhou, depois de 2, porque a falha pode ser um bloqueio passageiro do servidor. No máximo 150 conjuntos por execução.
3. **Leitura.** `baixar_inicio()` pede os primeiros 2 MB com `Range`. Num servidor que não aceita `Range`, lê os 2 MB do começo da resposta e fecha a conexão. Num ZIP, `baixar_inicio_zip()` usa o `ArquivoRemoto` para ler o índice e o trecho comprimido. Se a leitura foi cortada, `ler_tabela()` descarta a última linha, que pode estar pela metade.
4. **Endereços.** `extrair_enderecos()` monta cada endereço só com as colunas de endereço e de coordenadas. O tipo de logradouro ("RUA") é juntado ao nome ("DA BAHIA"), mas só quando o valor da coluna de tipo é mesmo um tipo: em alguns arquivos da Prefeitura, a coluna `TIPO_LOGRADOURO` guarda "Trecho Logradouro" (`e_tipo_de_via()`). Um tipo escrito depois do nome, como em "JOAO PINHEIRO, AVE", vai para a frente (`tipo_na_frente()`). Textos como "NÃO INFORMADO" contam como vazios; o número é limpo ("59.0" vira "59"); o CEP ganha o zero perdido ("3630900" vira "03630900"); o município e a UF vêm do portal quando o arquivo não tem essas colunas.
5. **Amostra.** `sortear()` tira os endereços repetidos e sorteia até 150, com uma semente fixa por conjunto: a mesma entrada dá sempre a mesma amostra.
6. **Geolocalização.** `geolocalizar_com_geocodebr()` monta uma tabela Arrow com todos os endereços do dia e faz uma única chamada a `geocodebr.geocode()`. O geocodebr padroniza os endereços com o enderecobr e procura cada um nas tabelas do CNEFE, do encontro mais preciso para o menos preciso.
7. **Comparação.** `montar_linhas()` junta o resultado de cada endereço e, quando o arquivo publica coordenadas, calcula a distância até elas (`comparar()`).
8. **Gravação.** Primeiro as linhas de `enderecos`, depois as de `amostras_enderecos`. O painel só usa uma amostra que tenha a linha em `amostras_enderecos`, então uma gravação interrompida no meio não aparece no mapa.

### Precisão

O geocodebr devolve, para cada endereço, a precisão do ponto:

| Precisão | Significado |
| --- | --- |
| `numero` | O CNEFE tem esse número nessa rua. |
| `numero_aproximado` | A rua existe, mas o número não; o ponto é interpolado entre números vizinhos. |
| `logradouro` | O endereço não tem número; o ponto é a média da rua. |
| `cep`, `localidade`, `municipio` | A rua não foi achada; o ponto é a média do CEP, do bairro ou do município. |
| vazio | Não foi achado. |

O `desvio_metros` diz o raio em que estão 95% dos pontos do CNEFE usados no cálculo. O `tipo_resultado` (como `dn01`) diz quais campos coincidiram; a [documentação do geocodebr](https://ipea.github.io/geocodebr/articles/geocode.html) explica cada código.

### Coordenadas publicadas

`coordenada_publicada()` aceita colunas de latitude e longitude (com ponto ou vírgula decimal) ou uma geometria WKT de ponto, como `POINT (611089.5 7797120.4)`. Valores em graus são usados direto. Valores grandes são tratados como UTM no SIRGAS 2000, o sistema da Prefeitura de Belo Horizonte. A zona UTM não vem no arquivo, então ela é deduzida da longitude do ponto achado no CNEFE, e `utm_para_graus()` converte as coordenadas com a série de Krüger. Os testes comparam essa conversão com o pyproj em cinco cidades. Pontos zerados, fora do Brasil ou com latitude e longitude trocadas são ignorados.

A distância é a de linha reta na superfície da Terra (fórmula de haversine). Uma distância grande diz que o endereço e a coordenada não combinam, mas não diz qual dos dois está errado.

### O CNEFE e o cache

Na primeira vez, o geocodebr baixa cerca de 1,1 GB de tabelas Parquet do CNEFE, de um release do Ipea no GitHub. No GitHub Actions, elas ficam em `~/.cache/geocodebr` e entram no cache do Actions com a chave `cnefe-<versão dos dados>`. A versão vem de `geocodebr.constants.DATA_RELEASE`, então uma atualização do geocodebr que mude os dados cria uma chave nova automaticamente. No Windows, o cache fica em `%LOCALAPPDATA%\geocodebr\geocodebr\Cache`.

O geocodebr só carrega na memória as linhas do CNEFE dos municípios presentes na amostra. Endereços de Belo Horizonte carregam só BH; os da CVM, de vários estados, carregam mais.

### Privacidade

Só as colunas de endereço e de coordenadas são lidas. Nomes, CPFs, telefones e qualquer outra coluna das linhas são descartados antes de qualquer gravação. Os endereços publicados são os dos próprios dados abertos dos portais.

### Dados sobre pessoas

Alguns portais publicam registros em que cada linha é uma pessoa ou um caso: chamadas do SAMU com sexo e idade do paciente (Recife), boletins de ocorrência com o endereço do fato e o perfil da vítima (Polícia Civil do Espírito Santo). Num mapa, esses endereços podem apontar a casa de uma vítima ou de um paciente. `dados_de_pessoas()` deixa esses conjuntos de fora por dois sinais:

- **Colunas.** Qualquer coluna de `COLUNAS_DE_PESSOAS` (como `sexo`, `genero`, `raca_cor`, `data_nascimento`, `orientacao_sexual`) ou de `COLUNAS_DE_OCORRENCIAS` (como `no_ocorrencia`, `data_do_fato`, `tipo_de_boletim`), comparadas depois de `chave_coluna()`. A coluna `idade` sozinha não conta, porque também aparece como a idade de um prédio.
- **Título.** Palavras como homicídio, feminicídio, roubo, furto, violência, crime e SAMU.

A regra vale também para as amostras antigas: `pipeline._mapa()` não mostra a amostra de um conjunto que hoje cai na regra. Os falsos positivos, como uma lista de matrículas com o endereço da escola e o sexo do aluno, são aceitos de propósito: é melhor perder um conjunto do mapa do que mostrar a casa de alguém.

### Locais de votação do TSE

Os arquivos do TSE trazem o endereço do local de votação numa coluna só, por extenso (`DS_LOCAL_VOTACAO_ENDERECO` ou `DS_ENDERECO`), e marcam valores ausentes com `#NULO#` e `#NE#`. Os dois nomes de coluna estão no fim da lista de logradouros, para não mudar a leitura dos outros portais, e `Campos.texto_livre` trata como texto por extenso qualquer coluna cujo nome contém `endereco`.

---

## 8. O painel

O ranking dos portais, na visão geral:

![Ranking dos portais](painel.png)

O mapa dos endereços, com todos os portais:

![Mapa dos endereços](mapa-brasil.png)

A página de um conjunto, com a situação do dia, as verificações e as versões guardadas no lakehouse:

![Página de um conjunto](conjunto.png)

| Página | Modelo | O que mostra |
| --- | --- | --- |
| `index.html` | `index.html` | Números gerais, ranking dos portais, cartões e mudanças dos últimos 30 dias. |
| `conjuntos.html` | `conjuntos.html` | Tabela pesquisável de todos os conjuntos (filtros em `conjuntos.js`). |
| `mapa.html` | `mapa.html` | Mapa dos endereços, filtros e tabela por conjunto (`mapa.js`). |
| `portal-<id>.html` | `portal.html` | Um portal: organizações, atrasados, fora do ar, motivos e eventos. |
| `conjunto/<portal>/<id>.html` | `conjunto.html` | Um conjunto: situação do dia, arquivo principal e colunas, verificações dos últimos 60 dias, versões (SCD tipo 2), arquivos, colunas ao longo do tempo, eventos e endereços. |
| `metodologia.html` | `metodologia.html` | As regras de cada indicador e do mapa. |
| `feed.xml` e `feed-<portal>.xml` | (gerados em Python) | Feeds RSS com os eventos dos últimos 30 dias, até 200 itens. |

Arquivos de dados publicados em `site/dados/`: `conjuntos.json`, `conjuntos.csv`, `conjuntos.parquet`, `portais.json`, `historico.json`, `eventos.json`, `ultima_execucao.json`, `enderecos.json`, `enderecos.csv` e `enderecos.parquet`. O `conjuntos.json` também traz o campo `pagina`, o endereço da página de cada conjunto, que a tabela de conjuntos e o mapa usam nos links.

### A página de cada conjunto

São cerca de 7.400 páginas, uma para cada conjunto atual e uma para cada conjunto que saiu do portal desde o início do acompanhamento (com um aviso no topo). Cada página tem cerca de 10 KB, e a geração de todas leva uns 15 segundos. O título nas tabelas do painel, no mapa e nos feeds leva a essa página, e ela tem o link para a página do conjunto no portal. O fim de cada página mostra o código em Python que lê o mesmo histórico no lakehouse.

### Os feeds RSS

Cada item do feed é um evento: título com o tipo e o conjunto, link para a página do conjunto, descrição com o detalhe e o link do portal, data em `pubDate` e um `guid` que não muda entre uma geração e outra (portal, conjunto, tipo e momento do evento). O leitor de feeds usa o `guid` para saber o que já mostrou. As páginas declaram o feed no `<head>` (`<link rel="alternate" type="application/rss+xml">`), para que navegadores e leitores o encontrem sozinhos.

O mapa usa o Leaflet 1.9.4, copiado para `estaticos/` com a licença dele (`LICENCA-leaflet.txt`), e os blocos de fundo do OpenStreetMap, com a atribuição exigida. Os pontos são desenhados num `canvas`, que aguenta dezenas de milhares de pontos. Os textos das janelas dos pontos vêm dos portais e são inseridos como texto, nunca como HTML. No modo escuro, o fundo do mapa é invertido por CSS. O endereço da página guarda o filtro (`mapa.html?conjunto=pbh:<id>`), o que permite os links "Ver no mapa" da tabela.

---

## 9. Os workflows do GitHub Actions

### `testes.yml`

Roda a cada envio para a `main`, em cada pull request e manualmente. Instala o projeto com as ferramentas de teste e roda `ruff check src tests` e `pytest -q`, no Linux e no Windows. Os testes não usam a internet.

### `observatorio.yml`

| Passo | O que faz |
| --- | --- |
| Gatilhos | Todo dia às 9h37 UTC (6h37 em Brasília, `cron: "37 9 * * *"`), uma repescagem às 14h37 UTC (`"37 14 * * *"`) ou manualmente, com dois parâmetros: máximo de arquivos verificados e minutos de verificação. Os minutos fora da hora cheia são de propósito: na hora cheia o GitHub Actions tem mais fila, e o agendamento de 10h UTC chegou a começar com 7 horas de atraso. |
| Job `decidir` | Na repescagem, lê o `dados/ultima_execucao.json` publicado no painel e só deixa a execução seguir se a coleta de hoje não aconteceu ou se algum portal ficou com erro. No agendamento da manhã e na execução manual, sempre segue. |
| Permissões | `contents: write` (release), `pages: write` e `id-token: write` (Pages), `actions: write` (reativar o agendamento). O único segredo é o `GITHUB_TOKEN` automático. |
| `concurrency` | Impede duas execuções ao mesmo tempo, que gravariam o mesmo lakehouse. |
| Instalar | `pip install .` com o Python 3.13. |
| CNEFE | Descobre a versão dos dados, restaura o cache e baixa o que faltar. |
| Restaurar o lakehouse | Baixa a cópia mais recente do release `dados` e extrai em `/tmp/observatorio`. Na primeira execução, o lakehouse começa vazio. |
| Executar | `python -m observatorio executar` com os parâmetros do dia. |
| Resumo | Copia `ultima_execucao.json` para o resumo da execução, visível na página do workflow. |
| Guardar o lakehouse | Compacta, envia ao release e apaga as cópias além das 7 mais recentes. A cópia nova é enviada antes de as antigas serem apagadas. |
| Pages | Envia a pasta `site` e publica no GitHub Pages, num segundo job. |
| Manter o agendamento | O GitHub pausa agendamentos de repositórios sem commits há 60 dias. Como este workflow não faz commits, ele se reativa pela API a cada execução. |

Para rodar fora do horário: na aba **Actions** do repositório, escolha **Observatório**, clique em **Run workflow** e, se quiser, mude os parâmetros.

---

## 10. Rodar no seu computador

No Windows, no PowerShell:

```powershell
git clone https://github.com/AmericoLV/observatorio-dados-abertos.git
cd observatorio-dados-abertos
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

pytest -q
python -m observatorio executar --portais cvm,mg --limite-verificacoes 300
python -m http.server 8000 --bind 127.0.0.1 --directory site
```

Depois, abra `http://127.0.0.1:8000`. No Linux e no macOS, a ativação do ambiente é `source .venv/bin/activate`. Se o PowerShell recusar o `Activate.ps1` por causa da política de execução de scripts, pule a ativação e chame o Python do ambiente direto: `.\.venv\Scripts\python.exe -m observatorio executar ...`.

| Opção de `executar` | Para que serve |
| --- | --- |
| `--portais cvm,mg` | Só alguns portais (os ids de `portais.toml`). |
| `--limite-verificacoes N` | Máximo de arquivos verificados (padrão 2.500). |
| `--tempo-maximo M` | Minutos de verificação (padrão 25). |
| `--sem-verificacoes` | Só coleta os metadados. |
| `--sem-enderecos` | Pula a amostra e a geolocalização de endereços (e o download do CNEFE). |
| `--limite-enderecos N` | Máximo de conjuntos com amostra de endereços (padrão 150). |
| `--tempo-maximo-enderecos M` | Minutos de leitura das amostras (padrão 8). |
| `--lakehouse PASTA` e `--site PASTA` | Onde ficam o lakehouse e o painel (padrão `dados/lakehouse` e `site`). |
| `-v` | Mensagens detalhadas. |

`python -m observatorio painel` gera o painel de novo a partir do lakehouse local, sem acessar a internet. É o jeito mais rápido de testar uma mudança visual.

Cuidados:

- A primeira execução com endereços baixa o CNEFE (cerca de 1,1 GB) para o cache do geocodebr. Use `--sem-enderecos` se não quiser esse download.
- O geocodebr pode usar mais de 1 GB de memória quando a amostra tem endereços de cidades grandes. No Windows, ele limita o DuckDB a 4 threads e mostra um aviso sobre o "heap NT legacy"; o aviso não muda o resultado.
- Alguns portais bloqueiam acessos repetidos de um mesmo computador. Se um portal responder "Acesso Bloqueado", espere algumas horas antes de tentar de novo.

---

## 11. Testes

Os testes ficam em `tests/` e não acessam a internet. `conftest.py` define a `SessaoFalsa`, que imita uma sessão do Requests servindo arquivos da memória, com ou sem suporte a `Range`, e registra cada pedido feito. Assim, um teste consegue conferir, por exemplo, que o observatório pediu só os primeiros 4 KB de um arquivo. Na geolocalização, os testes trocam o geocodebr por uma função falsa que devolve resultados prontos, porque o geocodebr de verdade precisaria do CNEFE. A opção `Opcoes.geolocalizador` existe para isso.

| Arquivo | O que cobre |
| --- | --- |
| `test_normalizacao.py` | Periodicidade, formatos, licenças, estrelas, descrição, conversão de pacotes e escolha do arquivo principal. |
| `test_esquema.py` | Colunas de CSV (delimitadores, codificação, BOM), CSV comprimido com gzip, arquivo binário, Parquet pelo rodapé, CSV dentro de ZIP, servidores sem `Range` e o que conta como mudança de colunas. |
| `test_verificacao.py` | Classificação de respostas e erros, verificação de CSV, HTML no lugar de arquivo, SGS e escolha dos alvos. |
| `test_lakehouse.py` | SCD tipo 2, portal que não foi coletado, substituição de um dia e manutenção. |
| `test_indicadores.py` | Prazos, ordem das evidências de atualização, situações, estrelas, agregação e índice. |
| `test_enderecos.py` | Colunas de endereço (inclusive os locais de votação do TSE), números e bairros por extenso, CEP, coordenadas e UTM, leitura parcial, amostra, candidatos, conjuntos sobre pessoas fora do mapa e o caminho completo até o mapa, passando pelo lakehouse. |
| `test_site.py` | Formatação em português, gráficos, páginas geradas, escape de HTML, os arquivos do mapa, a página de cada conjunto (versões, arquivos, verificações, conjunto removido) e os feeds RSS. |
| `test_pipeline.py` | A execução completa sem rede: a nova tentativa de coleta de um portal que falhou, o histórico de cada conjunto lido do lakehouse e o painel gerado a partir dele. |

Comandos úteis:

```powershell
pytest -q                               # todos
pytest -q tests/test_enderecos.py       # um arquivo
pytest -q -k utm                        # só os testes com "utm" no nome
ruff check src tests                    # padrão de código
```

Ao mudar uma regra, mude também o teste que a descreve. Um teste novo segue o formato dos existentes: monta a entrada à mão, chama a função e compara com o resultado esperado.

---

## 12. Tarefas comuns

### Incluir um portal

1. Confirme que o portal usa o CKAN e responde sem chave: abra `https://<portal>/api/3/action/package_search?rows=1`.
2. Confira o `robots.txt` do portal (`https://<portal>/robots.txt`). Se ele proibir o caminho dos arquivos (como `/dataset/`), o observatório não verifica nada ali, e o portal não vale a pena. Foi o caso da Prefeitura de São Paulo.
3. Confirme que o portal responde a partir do GitHub Actions, que roda nos Estados Unidos: alguns servidores do governo recusam acessos de fora do Brasil. Um jeito simples é um workflow temporário num ramo, que pede a API e um arquivo de cada portal; depois, apague o ramo e as execuções.
4. Acrescente um bloco `[[portal]]` em `src/observatorio/portais.toml`. Se o portal for de um só estado ou município, preencha `uf` e `municipio`.
5. Rode localmente só esse portal, sem endereços: `python -m observatorio executar --portais <id> --limite-verificacoes 300 --sem-enderecos`. Depois, veja quais conjuntos entrariam no mapa com `enderecos.escolher_candidatos()` e olhe as colunas de cada um: se aparecerem dados sobre pessoas que a regra de `dados_de_pessoas()` não pega, acrescente as colunas ou as palavras do título nela antes de publicar.
6. Abra um pull request. Na execução seguinte do workflow, o portal entra no painel. No primeiro dia de um portal, os conjuntos dele não viram eventos de "conjunto novo".

### Mudar uma regra

As regras ficam em poucos lugares: periodicidade, formatos e licenças em `normalizacao.py`; classificação das verificações em `verificacao.py`; prazos, dimensões e índice em `indicadores.py`; colunas e limpeza de endereços em `enderecos.py`. Depois de mudar, atualize o teste correspondente e a página `templates/metodologia.html`, que descreve as regras para o público.

Mudanças nos campos versionados (`CAMPOS_VERSIONADOS_CONJUNTO` e `CAMPOS_VERSIONADOS_RECURSO`) mudam o hash de todos os registros e criam uma versão nova de cada um no dia seguinte. Evite, a menos que seja a intenção.

Ao mudar a leitura dos endereços em `enderecos.py`, aumente `VERSAO_REGRAS`. Sem isso, as amostras antigas só seriam refeitas depois de 30 dias, e o mapa misturaria amostras feitas com regras diferentes.

### Mudar o visual

Edite os modelos em `templates/` e o CSS em `estaticos/estilo.css`. Para ver o resultado sem coletar nada, rode `python -m observatorio painel` sobre um lakehouse local.

### Investigar uma falha

1. Na aba **Actions**, abra a execução e veja o **resumo**: ele traz o `ultima_execucao.json`, com os conjuntos coletados por portal, os erros de coleta, as verificações por resultado e a etapa de endereços.
2. Os registros (logs) de cada passo mostram as mensagens do Python, como `verificações: 750 de 2500` e `endereços: procurando 9000 endereços no CNEFE`.
3. Um portal com erro de coleta aparece num aviso no topo do painel, que mantém os números da última coleta boa.
4. Se a etapa de endereços falhar, o resumo traz `"enderecos": {"erro": ...}` e o mapa continua com as amostras anteriores.

### Atualizar dependências

O `pyproject.toml` fixa a versão do PyIceberg (`0.12.0`) e do geocodebr (`0.2.0`), porque mudanças nessas bibliotecas podem mudar o formato do lakehouse ou os resultados do mapa. Para atualizar, mude a versão, rode os testes e uma execução local e confira o painel. Uma versão nova do geocodebr pode trazer dados novos do CNEFE; o workflow troca o cache sozinho.

### Começar o lakehouse do zero

Apagar as cópias do release `dados` faz a próxima execução começar com o lakehouse vazio, e todo o histórico se perde. Antes, baixe uma cópia.

---

## 13. Decisões de projeto e alternativas descartadas

| Decisão | Alternativa | Por que a decisão |
| --- | --- | --- |
| Apache Iceberg com PyIceberg e catálogo SQLite | CSVs no repositório ou um banco SQLite | O Iceberg dá transações, histórico por snapshots, partições e evolução de esquema, e é o formato de lakehouse usado no mercado. O PyIceberg dispensa Spark e servidor. |
| Lakehouse guardado no release | Commits no repositório ou um bucket na nuvem | Commits diários incharíam o Git; um bucket teria custo e exigiria credenciais. O release é gratuito e fica ao lado do código. |
| SCD tipo 2 numa única transação | Guardar só a foto do dia | O histórico permite saber quando cada conjunto mudou, e a transação única evita um histórico pela metade. |
| DuckDB para os agregados | pandas ou Python puro | SQL é mais fácil de ler e conferir, e o DuckDB lê tabelas Arrow sem cópia. |
| Leitura por trechos (`Range`) | Baixar os arquivos inteiros | Poupa os servidores dos portais e o tempo de execução: o observatório lê kilobytes, e não gigabytes. |
| `inconclusivo` fora do percentual | Contar 403 e tempo esgotado como fora do ar | Esses casos podem ser bloqueios ao observatório, e não falhas do portal. |
| geocodebr com o CNEFE | Nominatim (OpenStreetMap) ou APIs pagas | O geocodebr roda localmente, sem limite de consultas e sem custo, e usa o cadastro oficial do IBGE. O Nominatim público limita a um pedido por segundo e proíbe uso em massa. |
| Amostra de até 150 endereços dos primeiros 2 MB | Geolocalizar o arquivo inteiro | Mantém a execução curta e o download pequeno. 150 endereços bastam para estimar o percentual de um conjunto com margem de cerca de 8 pontos percentuais. |
| Site estático no GitHub Pages | Um servidor com banco de dados | Sem custo, sem manutenção de servidor e com os dados publicados em arquivos abertos. |
| Leaflet copiado para o projeto | Carregar o Leaflet de uma CDN | O painel não depende de outro serviço além dos blocos do mapa. |
| Uma página estática por conjunto | Uma página só, que monta o histórico no navegador com JavaScript | Funciona sem JavaScript, cada conjunto tem um endereço próprio que buscadores e feeds podem apontar, e o custo é pequeno: cerca de 10 KB por página e 15 segundos para gerar todas. |
| Id do CKAN no endereço da página | Nome do conjunto (`escolas-municipais`) | O nome muda quando o portal renomeia o conjunto, e o link de um feed antigo quebraria. O id não muda. |
| Feed RSS 2.0 | Avisos por e-mail ou num canal de mensagens | O feed é um arquivo estático, sem servidor, sem cadastro de assinantes e sem dados pessoais. Qualquer leitor de feeds o lê. |
| Nova tentativa e repescagem | Aceitar a falha do dia | As falhas observadas foram passageiras (tempo esgotado e acesso recusado que voltaram horas depois). Tentar de novo custa poucos minutos, e a repescagem só roda quando falta algum portal. |
| Conjuntos sobre pessoas fora do mapa | Mostrar todos os endereços publicados | O portal publicou, mas o mapa tornaria fácil achar a casa de uma vítima ou de um paciente. A regra aceita perder alguns conjuntos inofensivos. |

---

## 14. Glossário

- **CKAN:** software de catálogo de dados abertos usado pela maioria dos portais públicos. Cada **conjunto** (pacote) tem metadados e uma lista de **recursos** (arquivos ou endereços de API).
- **Metadados:** dados sobre os dados: título, organização, licença, periodicidade, formatos e datas.
- **Apache Iceberg:** formato de tabela para lakehouses. Guarda os dados em Parquet e um registro de metadados que permite transações, snapshots e viagem no tempo.
- **Catálogo:** o lugar que aponta para a versão atual dos metadados de cada tabela. Aqui é um arquivo SQLite.
- **Snapshot:** a foto de uma tabela depois de uma gravação.
- **Partição:** divisão dos arquivos de uma tabela por um valor (como o mês), para que uma consulta leia só o necessário.
- **Bronze, prata e ouro:** as camadas do lakehouse: dado bruto, dado tratado e indicadores prontos.
- **SCD tipo 2:** forma de guardar histórico em que cada mudança cria uma versão nova do registro, com início e fim de validade.
- **HTTP `HEAD`:** pedido que traz só os cabeçalhos da resposta, sem o conteúdo.
- **HTTP `Range` e resposta 206:** pedido de um trecho de um arquivo, em bytes, e a resposta do servidor que aceita esse tipo de pedido.
- **robots.txt:** arquivo em que um site diz o que robôs podem acessar.
- **User-Agent:** o nome com que um programa se identifica para o servidor.
- **DuckDB:** banco de dados analítico que roda dentro do processo, sem servidor.
- **Parquet:** formato de arquivo colunar, comprimido, com o esquema guardado no rodapé.
- **Jinja2:** biblioteca de modelos que gera o HTML do painel.
- **CNEFE:** Cadastro Nacional de Endereços para Fins Estatísticos, do IBGE, com os endereços e as coordenadas levantados no Censo de 2022.
- **geocodebr:** pacote do Ipea que procura endereços no CNEFE e devolve as coordenadas.
- **Geolocalização (geocodificação):** transformar um endereço em latitude e longitude.
- **SIRGAS 2000:** o sistema de referência geodésico oficial do Brasil.
- **UTM:** projeção que divide a Terra em zonas de 6 graus e usa metros no lugar de graus. Belo Horizonte fica na zona 23 sul.
- **WKT:** formato de texto para geometrias, como `POINT (x y)`.
- **Haversine:** fórmula da distância entre dois pontos na superfície de uma esfera.
- **GitHub Actions:** serviço de automação do GitHub, que roda os testes e a coleta diária.
- **GitHub Pages:** hospedagem de sites estáticos do GitHub.
- **RSS:** formato de arquivo com uma lista de novidades. Um leitor de feeds (Feedly, Inoreader, Thunderbird, Outlook) confere o arquivo de tempos em tempos e avisa quando aparece um item novo.
- **gzip:** formato de compressão de um arquivo só, como `dados.csv.gz`. Os primeiros bytes são sempre `1f 8b`.
- **Repescagem:** a segunda execução agendada do dia, que só roda quando a primeira não aconteceu ou falhou em algum portal.
- **Release:** versão publicada de um repositório, que pode ter arquivos anexados. O release `dados` guarda as cópias do lakehouse.
