# Painel de Acidentes em Rodovias Federais

Dashboard interativo para explorar registros de acidentes em rodovias federais brasileiras entre 2017 e 2024. O painel combina indicadores, gráficos, distribuições, registros detalhados, mapa vetorial e um analista que responde perguntas sobre os dados por meio de consultas controladas.

**[Acessar o dashboard](https://dashboard-acidentes-prf.guisoaresg7.workers.dev/)**

## Objetivo e limites de interpretação

O painel facilita a exploração descritiva dos registros da Polícia Rodoviária Federal (PRF). Ele permite observar como os registros se distribuem por ano, UF, rodovia, horário, condição meteorológica, causa informada e outros campos.

Os resultados representam o que foi registrado na base. Por si só, não demonstram que uma condição causou um acidente, não medem o risco de uma rodovia ou grupo de usuários e não justificam alertas operacionais. Para comparar risco seriam necessários denominadores de exposição ao tráfego, como volume de veículos e distância percorrida, que não fazem parte deste conjunto de dados. O painel também não prevê acidentes futuros.

## O que o site oferece

- **Filtros globais de ano e UF:** atualizam indicadores, gráficos, distribuições, registros e ocorrências do mapa.
- **Indicadores e gráficos:** totais de acidentes, mortes e feridos; séries anuais; distribuição por horário; causas registradas; e ranking estadual por taxa de severidade.
- **Exploração de dimensões:** tabela paginada que agrupa a base por dimensões categóricas e ordena por acidentes, mortes, feridos, pessoas, veículos e outras métricas.
- **Comparação de indicadores:** comparação direta de duas UFs em um período ou de dois anos para a mesma UF, com acidentes, mortes, feridos, diferenças absolutas e variação percentual.
- **Registros completos:** tabela paginada dos registros, com os 30 campos da base disponíveis em cada linha.
- **Mapa:** limites do Brasil e das UFs, traçados de rodovias, ocorrências geolocalizadas e modos de exibição por pontos, calor ou ocultação.
- **Analista de dados:** perguntas em português sobre os dados, incluindo comparações, séries, distribuições e consultas detalhadas com filtros combinados.

O seletor de BR é independente dos demais componentes: ele destaca o traçado e filtra as ocorrências **do mapa**, mas não altera indicadores, gráficos nem tabelas.

## O conjunto em números

Na versão de dados preparada neste projeto, referente a 2017–2024, há **547.347 acidentes registrados**, **43.635 mortes** e **604.570 feridos**. A série anual contém 89.567 acidentes registrados em 2017 e 60.365 em 2024. São contagens da base histórica; diferenças entre anos não medem, sozinhas, mudanças no risco de trânsito. Os números podem mudar quando a fonte for atualizada.

## Arquitetura

O CSV bruto é processado antes da publicação. O Worker não baixa nem percorre o CSV a cada acesso; ele consulta os arquivos preparados publicados como Static Assets. A interface obtém dados da API ou carrega diretamente os recursos públicos necessários ao mapa.

![Fluxograma da arquitetura do Painel de Acidentes em Rodovias Federais](docs/fluxograma-sistema.svg)

### Componentes

- **Pré-processamento:** `tools/build_data.py` lê o CSV, normaliza valores e gera resumos, distribuições, páginas iniciais, partições de registros e recursos geográficos. Essa etapa usa pandas e acontece fora das requisições do site.
- **Arquivos publicados:** `public/` é o diretório de Static Assets configurado no Wrangler. Os recursos em `public/data/` são públicos; não devem conter segredos nem dados privados.
- **Worker e API:** `src/worker.py` expõe as rotas Flask `/api/*`. O binding `ASSETS` lê os JSONs e GeoJSONs publicados. Resumos e o manifesto de registros são mantidos em cache durante a vida de uma instância do Worker.
- **Consultas detalhadas do analista:** usam Cloudflare D1 pelo binding `DB` nesta implantação. Os JSONs continuam alimentando o dashboard; distribuições e consultas agregadas preparadas não migram para o banco.
- **Interface:** `templates/index.html`, `static/script.js` e `static/style.css` são as cópias de desenvolvimento. O Wrangler publica a interface e os arquivos estáticos correspondentes em `public/`. Ao alterar a interface, as cópias `templates/index.html` / `public/index.html`, `static/script.js` / `public/static/script.js` e `static/style.css` / `public/static/style.css` devem permanecer sincronizadas; no HTML, os caminhos de assets podem diferir entre o template Flask e a versão estática.
- **Mapa:** Leaflet desenha as geometrias vetoriais próprias do projeto. Chart.js cria os gráficos; bibliotecas e fontes da interface são carregadas por CDNs. O mapa não depende de tiles de mapa-base externos.

## Preparação e organização dos dados

As fontes do projeto são:

- **Acidentes:** dataset [Acidentes em Rodovias Federais](https://www.kaggle.com/datasets/guilherme2008/acidentes-em-rodovias-federais), baseado em registros da PRF.
- **Rodovias federais:** geometrias do [DNIT / Infra S.A.](https://geo.infrasa.gov.br/server/rest/services/Hosted/Rodovias_Federais/FeatureServer/0).
- **Brasil e UFs:** malhas geográficas da [API de Malhas do IBGE](https://servicodados.ibge.gov.br/api/docs/malhas?versao=3).

Na preparação, o CSV é lido como arquivo separado por ponto e vírgula e codificado em Latin-1. O processo valida as colunas esperadas, converte campos numéricos, normaliza BR e UF, interpreta as datas com o mês antes do dia, como a fonte as grava (`M/D/AA` e `MM/DD/AAAA`), e deriva ano, mês e hora para as análises. A geração é interrompida se as datas não corresponderem ao dia da semana registrado. Registros sem coordenadas válidas continuam nos resumos, distribuições e consultas tabulares; apenas registros com coordenadas válidas e plausíveis podem ser desenhados no mapa.

Na versão dos dados atualmente preparada, o manifesto contabiliza 547.347 registros e 30 campos por registro. Essa contagem pode mudar quando a fonte for atualizada.

Os principais recursos gerados em `public/data/` são:

| Arquivo ou diretório | Conteúdo e uso |
|---|---|
| `summary.json` | Indicadores, séries, causas, estados, severidade e horário, preparados para cada combinação de filtros globais. |
| `analytics/` | Distribuições completas por dimensão e métrica, também preparadas para os recortes de ano e UF. |
| `records/manifest.json` | Esquema, quantidade de registros, tamanho dos blocos e partições de ano e UF. |
| `records/` | Registros completos em blocos JSON; cada linha preserva os 30 campos da base. |
| `maps/` | Ocorrências geolocalizadas preparadas para os filtros de ano e UF. |
| `tables/` | Recortes tabulares compactos mantidos para a rota de tabela detalhada compatível. |
| `roads/` | Geometrias das rodovias e limites do Brasil e dos estados em GeoJSON. |
| `roads/accidents/` | Ocorrências geolocalizadas organizadas por BR para a seleção de rodovia no mapa. |

Resumos e distribuições são preparados para “todos”, cada ano, cada UF e cada combinação de ano e UF. Os registros completos são organizados em blocos por ano e UF; a API lê apenas os blocos necessários à página e aos filtros solicitados, em vez de enviar todos os registros em uma única resposta.

**Totais e amostras são coisas diferentes.** Resumos e distribuições contam os registros do recorte, inclusive os que não têm coordenadas. O mapa apresenta somente ocorrências geolocalizadas e pode limitar os pontos desenhados para manter a navegação responsiva: até 2.000 no mapa geral, até 500 nos mapas com filtros de ano/UF e até 5.000 pontos exibidos quando uma BR está selecionada. Quando houver limite, pontos visíveis não devem ser interpretados como todos os acidentes do recorte; o status do mapa informa quantos foram exibidos e o total correspondente.

## Como o dashboard carrega os dados

1. A interface inicia as consultas de indicadores, gráficos, distribuições, registros e mapa.
2. Os filtros globais são enviados como `ano` e `uf` às rotas correspondentes. A API valida esses parâmetros e seleciona os JSONs já preparados para o recorte.
3. A tabela de distribuições busca uma dimensão e uma métrica por página; a tabela de registros solicita uma página do manifesto e dos blocos necessários.
4. O mapa obtém a amostra geolocalizada adequada ao filtro. Ao selecionar uma BR, carrega as ocorrências e o traçado da rodovia e aplica ano/UF no mapa.
5. A interface sincroniza as respostas com os filtros atuais, para que uma consulta iniciada antes de uma mudança rápida não substitua os dados do recorte mais recente.

Erros de API ou de carregamento do mapa são sinalizados na interface; os dados anteriores não devem ser apresentados como se correspondessem a um novo recorte.

## API

As rotas retornam JSON. Rotas que recebem filtros de ano/UF aceitam os anos de 2017 a 2024 e siglas válidas de UFs. Os erros também são devolvidos em JSON, com uma mensagem no campo `erro`.

| Rota | Função |
|---|---|
| `GET /api/stats_gerais` | Totais de acidentes, mortes e feridos e outras métricas gerais. |
| `GET /api/acidentes_por_ano` | Série de acidentes por ano. |
| `GET /api/mortos_por_ano` | Série de mortes por ano. |
| `GET /api/taxa_severidade` | Mortes por acidente e comparação com o período anterior disponível. É uma métrica descritiva da base, não uma medida de risco. |
| `GET /api/heatmap_horarios` | Registros por faixa horária e severidade descritiva. |
| `GET /api/ranking_estados` | Ranking preparado de UFs por taxa de severidade. |
| `GET /api/causas` | Causas registradas mais frequentes. |
| `GET /api/estados` | Totais por UF. |
| `GET /api/mapa` | Ocorrências geolocalizadas para os filtros `ano` e `uf`. |
| `GET /api/tabela_detalhada` | Recorte compacto de tabela mantido para compatibilidade. |
| `GET /api/distribuicao` | Distribuição paginada por dimensão e métrica; aceita `ano`, `uf`, `dimensao`, `metrica`, `pagina` e `por_pagina`. |
| `GET /api/registros` | Registros completos paginados; aceita `ano`, `uf`, `pagina` e `por_pagina`. |
| `POST /api/analista/consulta` | Executa uma consulta determinística permitida, sem chamar um modelo de IA. Consultas detalhadas de registros têm limite de chamadas por IP. |
| `GET /api/analista/status` | Informa se o analista com IA está habilitado e com os bindings necessários. |
| `POST /api/analista/perguntar` | Interpreta uma pergunta com Workers AI e executa consultas determinísticas permitidas. |

### Distribuições e registros

`GET /api/distribuicao` agrupa por dimensões como ano, mês, dia da semana, fase do dia, condição meteorológica, tipo e classificação de acidente, UF, BR, município, causa, regional, delegacia e unidade operacional. As métricas incluem acidentes, mortes, tipos de feridos, pessoas, ilesos, ignorados e veículos. O endpoint aceita até 100 categorias por página; a interface apresenta 25 por página.

`GET /api/registros` retorna o total do recorte e os registros de uma página. A página padrão tem 50 linhas, com máximo de 100. Sem filtros, a rota pode paginar o conjunto completo; aplicar ano ou UF restringe a consulta às partições correspondentes. Cada linha contém os 30 campos da fonte, incluindo data, horário, UF, BR, km, município, condições, classificação, pessoas, vítimas, veículos, coordenadas e unidades da PRF.

## Analista de dados com Workers AI

O analista combina linguagem natural com consultas determinísticas ao conteúdo estruturado em `public/data/`. O modelo **não recebe o DataFrame nem a base inteira** e não executa código Python ou SQL arbitrário.

O fluxo de uma pergunta é:

1. O navegador verifica `GET /api/analista/status` e só habilita o formulário quando o recurso está disponível.
2. A pergunta é enviada a `POST /api/analista/perguntar`. O Worker valida que há um texto e limita a pergunta a 500 caracteres.
3. Um ranking de causas pode seguir uma rota determinística, mas só quando todas as palavras da pergunta foram reconhecidas; se houver um filtro que essa rota não trata, a pergunta segue para o modelo. Previsões, anos fora de 2017 a 2024, risco e explicações de por que os acidentes acontecem recebem uma recusa fixa, sem chamar o modelo. Nas demais, Workers AI seleciona uma ou mais ferramentas de domínio — resumo, comparação de UFs, causas, série, distribuição, análise de registros ou recusa.
4. O Worker valida os argumentos e calcula ou carrega os resultados dos JSONs preparados. O plano pode conter até cinco consultas, no máximo duas delas detalhadas.
5. Para registros, `analisar_registros` combina filtros exatos em até dez campos, intervalos inclusivos de data ou km, agrupamento por campo ou amostra de linhas. É necessário informar ano ou UF e são devolvidos até dez grupos ou exemplos. Nesta implantação, o Worker executa consultas SQL fixas e parametrizadas no D1; em outros ambientes sem o binding `DB`, há um leitor JSON alternativo que limita cada busca a 40.000 registros. A API valida campos, tipos, rótulos conhecidos (como fase do dia e condição meteorológica) e limites antes de consultar qualquer origem. O modelo não escreve nem executa SQL.
6. Quando a pergunta usa o planejamento por IA, um segundo passo de Workers AI redige a explicação somente a partir dos resultados. Rotas determinísticas usam uma resposta formatada pelos próprios dados. Em ambos os casos, a resposta não deve inventar números nem transformar associação em causalidade. Quando uma busca detalhada não encontra registros, a resposta avisa que o termo pode ter sido registrado de outra forma, em vez de afirmar um total zero. Perguntas com termos vagos como “mais impactantes” ou “mais perigosa” pedem um critério antes da análise.
7. A API devolve a resposta, as consultas, os filtros, os resultados e a fonte em campos separados. A interface mostra o texto e permite abrir os detalhes da consulta e da fonte.

Antes de responder, o Worker confere se o mês, o ano, a UF e a BR citados na pergunta foram aplicados às consultas. Se algum ficou de fora, o modelo refaz o plano uma vez; persistindo o problema, o analista pede uma pergunta mais direta em vez de apresentar números de outro recorte. Variações, diferenças e percentuais são calculados pelo código. Se a resposta trouxer um número que não está nos dados nem nesses cálculos, ou disser que o clima causou acidentes, ela é reescrita uma vez; se o problema continuar, o trecho é retirado ou a resposta é trocada por um resumo direto dos resultados.

Os filtros globais do dashboard não são aplicados automaticamente à pergunta: o usuário deve incluir na pergunta o ano, a UF ou outro recorte desejado. Buscas detalhadas muito amplas são recusadas e solicitam um recorte menor. Perguntas fora do escopo, previsões futuras, explicações de causalidade e cálculos de risco sem dados de exposição também devem ser recusados.

O modelo configurado é `@cf/zai-org/glm-4.7-flash`, vinculado pelo binding `AI`. As chamadas passam pelo AI Gateway `default`, que permite observar requisições, latência, erros e consumo e configurar recursos como cache e limites. O Gateway não altera o planejamento ou a qualidade das respostas do modelo. O recurso é controlado pela variável `ANALYST_AI_ENABLED` em `wrangler.jsonc`.

O Worker limita a frequência das perguntas e, em um contador separado, das consultas detalhadas feitas direto pela API. Ele também registra métricas operacionais sem incluir o texto enviado nem o IP. Esse controle não é um teto global de consumo. A aplicação não armazena conversas. O AI Gateway fornece métricas próprias das chamadas roteadas por ele; confira as opções de retenção e coleta de conteúdo no painel antes de habilitar logs de payload. Consulte o [guia operacional](docs/operations.md) para detalhes de observabilidade e limites da plataforma.

### Consultas detalhadas com Cloudflare D1

D1 é o banco ativo para consultas detalhadas feitas pelo analista. Os registros paginados do dashboard, indicadores e distribuições continuam sendo carregados dos arquivos JSON preparados. O Worker valida os filtros e executa consultas parametrizadas no D1; o modelo não escreve nem executa SQL. O leitor JSON permanece como alternativa para ambientes sem o binding `DB`. Nas respostas de consultas detalhadas, os campos `fonte` e `backend` identificam se a execução ocorreu no D1 ou nos JSONs publicados como Static Assets. Os detalhes de provisionamento, carga e limites do D1 estão no [guia operacional](docs/operations.md).

### Exemplo de pergunta ao analista

O endpoint recebe uma pergunta em português e retorna a resposta junto com a operação, os filtros, os dados consultados e a fonte. Exemplo para `POST /api/analista/perguntar`:

```json
{
  "pergunta": "Quantos acidentes foram registrados em 2022?"
}
```

Resposta ilustrativa, baseada nos dados preparados do projeto:

```json
{
  "status": "respondida",
  "resposta": "Em 2022, foram registrados 64.606 acidentes.",
  "consulta": {
    "operacao": "consultar_resumo",
    "filtros": { "ano": 2022, "uf": null }
  },
  "resultado": { "acidentes": 64606 },
  "consultas": [
    {
      "operacao": "consultar_resumo",
      "filtros": { "ano": 2022, "uf": null },
      "resultado": { "acidentes": 64606 }
    }
  ],
  "fonte": "Dados PRF pré-processados do painel (2017–2024)."
}
```

O texto da resposta pode variar; a consulta, os filtros e o resultado estruturado permitem conferir de onde veio a informação.

## Fontes, testes e estrutura do repositório

Os testes cobrem o pré-processamento, a validação e execução de consultas, a paginação de registros, os limites da análise detalhada, os filtros macro da API, perguntas de referência, os estados de carregamento e erro da interface, a acessibilidade básica da página e a sincronização dos assets fonte/publicados. O GitHub Actions executa essa suíte em cada push para `main` ou branches `codex/**` e `claude/**` e em pull requests para `main`.

### Avaliação do analista

O conjunto versionado em `tests/fixtures/analyst_questions.json` tem **45 casos de referência**: 32 perguntas respondíveis, dez situações que o analista deve recusar e três perguntas ambíguas, que pedem um critério. Os exemplos cobrem diferentes formas de perguntar sobre clima, causas, mortes, municípios, rodovias, comparações entre UFs, recortes por ano e estado, além de variações sem acentos, erros simples de digitação, previsões futuras, anos fora da base, causalidade e cálculos de risco sem dados de exposição ao tráfego. Cada caso registra a operação esperada, os filtros e os dados de referência; os que têm `"route": "deterministica"` são respondidos sem chamar o modelo.

O avaliador opcional `tools/evaluate_analyst.py` envia essas perguntas ao Worker publicado e apresenta métricas separadas de seleção de ferramenta, acerto dos filtros, resultado estruturado, presença de resposta, fonte, recusas e pedidos de esclarecimento corretos, além da latência média. Essa avaliação é distinta da suíte automática: ela chama o endpoint real de Workers AI, pode consumir uso do serviço e respeita o limite por IP com uma pausa entre chamadas. O GitHub Actions valida o código e as consultas de referência sem executar automaticamente as perguntas no modelo publicado. Consulte o [guia de operação e avaliação](docs/operations.md) para atualizar dados do D1, executar o avaliador e interpretar os logs.

Principais diretórios e arquivos:

| Caminho | Responsabilidade |
|---|---|
| `src/worker.py` | Rotas Flask, acesso a Static Assets, cache do manifesto e ligação com Workers AI. |
| `src/analyst_ai.py` | Ferramentas do modelo, limites, validação do plano e síntese das respostas. |
| `src/analyst_queries.py` | Operações determinísticas sobre resumos e distribuições. |
| `src/record_queries.py` | Paginação, filtros, agrupamentos e amostras dos registros completos. |
| `src/d1_record_queries.py` | Consultas detalhadas parametrizadas no binding D1. |
| `src/data_schema.py` | Esquema comum de campos, dimensões e métricas. |
| `tools/build_data.py` | Pré-processamento e geração de JSON/GeoJSON. |
| `tools/build_d1_seed.py` | Exportação dos registros JSON preparados para SQL em lotes retomáveis. |
| `tools/evaluate_analyst.py` | Avaliação opt-in das respostas do analista publicado usando perguntas de referência. |
| `migrations/` | Esquema e índices destinados ao D1. |
| `templates/`, `static/` | Interface de origem. |
| `public/` | Interface publicada e dados públicos preparados. |
| `tests/` | Testes unitários e casos de referência do analista. |
| `wrangler.jsonc` | Configuração do Worker, Static Assets, Workers AI, rate limit, observabilidade e binding D1. |

O desenvolvimento combinou decisões e iterações do autor com o uso do **ChatGPT (modelo GPT-6, acessado pelo Codex)** como ferramenta de apoio. A IA auxiliou na implementação de funcionalidades, investigação de problemas, ajustes de responsividade e documentação. O autor definiu objetivos e prioridades, avaliou sugestões e conduziu a evolução do produto.

## Código-fonte e licença

O código está disponível no [GitHub](https://github.com/guig7/Dashboard_acidentes). Este projeto está sob a licença MIT; consulte o arquivo [License](License).
