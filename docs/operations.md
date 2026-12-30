# Operação e avaliação

Este guia registra rotinas de qualidade e atualização dos dados. Ele não altera o funcionamento público do dashboard.

## Avaliar o analista de IA publicado

`tests/fixtures/analyst_questions.json` contém variações de perguntas sobre clima, causas, mortes, anos e UFs, além de casos que devem ser recusados ou pedir um critério. Cada caso documenta a ferramenta, os filtros e o resultado esperado. A suíte automatizada verifica as consultas determinísticas e o contrato das respostas. Para medir também o comportamento do modelo implantado — seleção de ferramenta, filtros extraídos, dados retornados, fonte, recusas e latência — use o avaliador:

```powershell
python tools/evaluate_analyst.py --base-url https://dashboard-acidentes-prf.guisoaresg7.workers.dev/
```

O comando faz uma chamada real ao Worker para cada caso. Por padrão, aguarda 13 segundos entre as perguntas para ficar abaixo do limite de cinco chamadas por minuto por IP. As perguntas podem consumir uso do Workers AI. O relatório mostra casos aprovados e precisão separada por ferramenta, filtros, resultado estruturado, presença da resposta, fonte, recusas e esclarecimentos, além da latência. Como a pergunta raramente diz quantas linhas quer, uma lista maior que a esperada é aceita quando começa com as linhas de referência. Um caso só é aprovado se os números do texto estiverem nos dados e ligados ao item certo. Fora isso, o avaliador compara critérios objetivos e não avalia subjetivamente a qualidade da redação.

O fixture deve ser atualizado quando a fonte dos dados mudar. Atualize os valores esperados a partir dos dados preparados, registre o recorte utilizado e mantenha variações de redação, erros simples de digitação e casos negativos para previsão futura e cálculos de risco sem dados de exposição.

## Datas trocadas na primeira carga do D1

A primeira carga do D1 gravou dia e mês trocados quando ambos cabiam em um mês. O Worker compara uma amostra de datas com o dia da semana registrado pela PRF e, ao detectar a troca, corrige as datas dentro da própria consulta (`has_swapped_dates` em `src/d1_record_queries.py`). Em um banco carregado com o exportador atual, a detecção não encontra a troca e nada é ajustado. Recarregar o banco é, portanto, opcional.

## Provisionar outro banco D1

A implantação publicada já usa o banco D1 `dashboard-acidentes-prf`, vinculado como `DB` em `wrangler.jsonc`. A carga conferida contém 547.347 registros e 547.347 IDs únicos. Os passos abaixo se destinam a criar uma cópia em outro ambiente, não a recriar o banco que atende ao site.

1. Crie um banco D1 na conta Cloudflare e configure o binding no Wrangler com o `database_id` fornecido pela Cloudflare:

   ```jsonc
   "d1_databases": [
     {
       "binding": "DB",
       "database_name": "dashboard-acidentes-prf",
       "database_id": "ID_REAL_DO_BANCO",
       "migrations_dir": "migrations"
     }
   ]
   ```

2. Gere os arquivos SQL a partir de `public/data/records/` com `python tools/build_d1_seed.py`. A saída padrão é `build/d1-seed/`, ignorada pelo Git, e precisa estar vazia. Para substituir dados preexistentes em uma base isolada, use `--replace-existing`; o manifesto lista `reset.sql` antes dos lotes de importação.
3. Aplique as migrações com `wrangler d1 migrations apply dashboard-acidentes-prf --remote` e importe os lotes na ordem do `manifest.json`. Valide o total de registros, os IDs únicos, totais por ano/UF e algumas consultas detalhadas antes de apontar um Worker para esse banco. Nunca execute `reset.sql` no banco em uso: durante a recarga, as consultas ficariam incompletas.

A preparação local contém 547.347 registros. Uma validação de carga anterior produziu 343,2 MiB em SQLite; a carga remota reportou 361.828.352 bytes (cerca de 345 MiB), com as contagens conferidas. O tamanho pode variar conforme os dados e índices. Consulte os [limites](https://developers.cloudflare.com/d1/platform/limits/) e [preços](https://developers.cloudflare.com/d1/platform/pricing/) atuais antes de carregar outra base. Na documentação atual, o plano Free inclui 5 milhões de linhas lidas por dia, 100 mil linhas gravadas por dia, 500 MB por banco e 5 GB de armazenamento total por conta; exceder as cotas diárias de leitura ou gravação faz consultas falharem até a renovação dos limites.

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
- as datas correspondem ao dia da semana registrado; a consulta abaixo deve retornar zero:

  ```sql
  SELECT COUNT(*) FROM records
  WHERE substr(dia_semana_norm, 1, 3) <> CASE strftime('%w', data_iso)
    WHEN '0' THEN 'dom' WHEN '1' THEN 'seg' WHEN '2' THEN 'ter' WHEN '3' THEN 'qua'
    WHEN '4' THEN 'qui' WHEN '5' THEN 'sex' ELSE 'sab' END;
  ```

- algumas consultas detalhadas representam o resultado esperado para recortes conhecidos.

Depois da validação, altere o binding D1 do ambiente, publique o Worker e confira uma consulta detalhada no endpoint do analista. Não execute `reset.sql` no banco que atende ao site: a tabela ficaria vazia ou parcial durante a importação.

## Logs operacionais

Eventos `analyst_request` do Worker registram resultado, latência total, quantidade e latência das chamadas ao modelo e consultas D1. O código não grava a pergunta nem o endereço IP. Use o `CF-Ray` quando disponível para localizar uma invocação específica na observabilidade da Cloudflare. As chamadas ao modelo são roteadas pelo AI Gateway `default`; seu painel fornece métricas adicionais de requisições, latência, erros e consumo. Verifique as configurações de coleta e retenção antes de habilitar o armazenamento de payloads. Esses eventos medem atividade da aplicação; para custo e uso faturável, consulte também os painéis de AI Gateway e Workers AI.
