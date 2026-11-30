# Operação e avaliação

Este guia registra rotinas de qualidade e atualização dos dados. Ele não altera o funcionamento público do dashboard.

## Avaliar o analista de IA publicado

`tests/fixtures/analyst_questions.json` contém variações de perguntas sobre clima, causas, mortes, anos e UFs, além de casos que devem ser recusados. Cada caso documenta a ferramenta, os filtros e o resultado esperado. A suíte automatizada verifica as consultas determinísticas e o contrato das respostas. Para medir também o comportamento do modelo implantado — seleção de ferramenta, filtros extraídos, dados retornados, fonte, recusas e latência — use o avaliador:

```powershell
python tools/evaluate_analyst.py --base-url https://dashboard-acidentes-prf.guisoaresg7.workers.dev/
```

O comando faz uma chamada real ao Worker para cada caso. Por padrão, aguarda 13 segundos entre as perguntas para ficar abaixo do limite de cinco chamadas por minuto por IP. As perguntas podem consumir uso do Workers AI. O relatório mostra casos aprovados e precisão separada por ferramenta, filtros, resultado estruturado, presença da resposta, fonte e recusas, além da latência. Ele compara critérios objetivos e não avalia subjetivamente a qualidade da redação.

O fixture deve ser atualizado quando a fonte dos dados mudar. Atualize os valores esperados a partir dos dados preparados, registre o recorte utilizado e mantenha variações de redação, erros simples de digitação e casos negativos para previsão futura e cálculos de risco sem dados de exposição.

## Atualizar o conjunto usado pelo D1

O dashboard e as consultas detalhadas precisam representar a mesma versão da fonte. Gere JSONs e arquivos de carga a partir do mesmo conjunto preparado. Para substituir um dataset previamente carregado, gere a carga incluindo o SQL de limpeza:

```powershell
python tools/build_d1_seed.py --replace-existing
```

O arquivo `build/d1-seed/manifest.json` lista `reset.sql` primeiro e os lotes seguintes em ordem. A pasta de saída precisa estar vazia. A carga usa `INSERT OR IGNORE`, portanto pode ser retomada sem duplicar IDs; a etapa de reset também elimina IDs que existiam somente na versão anterior.

Faça a recarga em um banco D1 isolado da versão publicada. Execute primeiro as migrações necessárias, aplique `reset.sql` nesse banco e importe os arquivos SQL na ordem do manifesto. Antes de apontar o Worker para ele, confira:

- `COUNT(*)` de `records` é igual a `total_registros` no manifesto dos registros;
- `COUNT(DISTINCT id)` é igual ao total;
- totais por ano e UF conferem com os resumos gerados para o mesmo conjunto;
- algumas consultas detalhadas representam o resultado esperado para recortes conhecidos.

Depois da validação, altere o binding D1 do ambiente, publique o Worker e confira uma consulta detalhada no endpoint do analista. Não execute `reset.sql` no banco que atende ao site: a tabela ficaria vazia ou parcial durante a importação.

## Logs operacionais

Eventos `analyst_request` do Worker registram resultado, latência total, quantidade e latência das chamadas ao modelo e consultas D1. O código não grava a pergunta nem o endereço IP. Use o `CF-Ray` quando disponível para localizar uma invocação específica na observabilidade da Cloudflare. Esses eventos medem atividade da aplicação; para custo e uso faturável, consulte também o painel de Workers AI.
