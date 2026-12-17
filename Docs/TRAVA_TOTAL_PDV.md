# Trava de validação do total do PDV

Impede publicar uma devolutiva cujo faturamento não bate com o total que o PDV mostra.

## Como funciona

1. No envio do relatório de **Vendas**, pelo cliente ou pelo consultor, a pessoa informa o total de vendas do período. Sem um valor válido, o envio é recusado no servidor. O valor fica em `validacao_pdv`, com status `PENDENTE`.
2. Ao processar, depois do cálculo e na mesma transação dos KPIs, o sistema compara o **faturamento bruto calculado** com o valor informado, em centavos:
   - diferença de até R$ 1,00: status `CONCLUIDO`;
   - diferença acima de R$ 1,00: status `DIVERGENTE_PDV`.
3. Ao publicar, o servidor relê a conferência sob o mesmo lock do processamento e recusa `DIVERGENTE_PDV` e `PENDENTE`.

Reenviar Vendas ou corrigir o total volta a conferência de vendas para `PENDENTE`. Reenviar Compras pode preservar o resultado específico do PDV, mas invalida a correspondência do par com o cálculo anterior. Processe o par novo antes de publicar.

## Conferência do par mensal

1. Exporte uma única tabela por arquivo com os valores calculados, sem fórmulas ou erros de célula. Uma segunda aba de dados, mesmo oculta, exige nova exportação. O limite de arquivo é de 20 MiB na configuração padrão. Uma política de servidor mais restrita continua valendo.
2. Confira empresa, filial, período, tipo do arquivo e códigos dos itens. Informe quantidades de movimentos, inclusive devoluções. Uma compra resumida por nota sem coluna de quantidade permite apurar o valor, mas não o saldo por produto. Um campo vazio dentro de uma coluna de quantidades exige correção.
3. Um total líquido tem prioridade. Para preço unitário e quantidade, especifique se o desconto é percentual ou por unidade. Sem esse qualificador, `Desconto` em dinheiro corresponde ao total da linha. No caso de estorno, confira a operação e os sinais para que o movimento reduza o total uma única vez.
4. O fechamento mensal calcula o líquido de cada linha em decimal antes de arredondá-lo ao centavo mais próximo. Na metade exata, arredonda para longe de zero. Assim, três itens a R$ 0,005 cada somam R$ 0,03. Um valor não nulo que seria arredondado a zero exige reexportação. Preços unitários podem ter mais casas. A soma usa centavos inteiros. Cada montante e o acumulado de lançamentos de mesmo sinal estão limitados a R$ 999.999.999.999,99 em módulo.
5. Para a primeira publicação do par, o consultor confirma a origem e digita o total líquido de compras obtido de forma independente no ERP. A tolerância de R$ 1,00 se aplica somente ao PDV de vendas. Nas compras, qualquer centavo de diferença bloqueia a publicação. Devoluções podem resultar em total líquido negativo.
6. Documento e item repetidos pedem verificação. Confira no ERP se houve dois recebimentos ou duplicação de linha. Se legítimos, informe o motivo com 12 a 500 caracteres no editor, sem dados pessoais. Para arquivo incorreto, substitua o arquivo e reprocesse. A conferência guarda a versão, o responsável e a data. Um clique repetido no formulário anterior não gera uma nova versão.
7. Aplique as [migrações de conferência e permissões](PREPARACAO_RENDER.md#conferência-de-migrações) antes do uso. Reprocesse pares antigos ainda não publicados que não tenham registro de conferência. A edição de texto de um relatório já publicado preserva o histórico.

A regressão mensal fica em [conciliação do par](../tests/test_conciliacao_mensal.py), [valores e classificação](../tests/test_etl_regras_financeiras.py), [publicação](../tests/test_trava_pdv.py) e [concorrência no PostgreSQL](../tests/test_trava_pdv_postgresql.py).

## O que é cada status

`CONCLUIDO` e `DIVERGENTE_PDV` são o resultado da **conferência**, e não o da análise. `Analise.status_analise` continua `EM_ANALISE` nos dois casos e só vira `CONCLUIDO` quando o consultor publica. Se o ETL gravasse `CONCLUIDO` na análise, o painel do cliente mostraria os KPIs sem revisão humana.

## O que é comparado

O faturamento bruto é a soma das vendas válidas: sem as linhas canceladas e antes de deduzir devoluções e trocas. O KPI `faturamento_total` continua líquido.

Isso depende de o relatório trazer coluna de status ou operação. Sem ela, nada identifica devolução, e o bruto é a soma direta das linhas, com as negativas já incluídas. Linhas que não são produto, como desconto e frete, ficam fora dos dois casos, e um PDV que as some ao total vai divergir.

## Quem vê o quê

| Tela | Conteúdo |
|---|---|
| Painel e telas da análise do consultor | Informado, calculado, divergência, devoluções e cancelamentos |
| Painel do cliente, período liberado pelo contrato | Informado, calculado e divergência, marcados como preliminares |
| Painel do cliente, período não pago | Só o total digitado por um usuário da própria empresa; se o consultor digitou, nenhum valor |
| Sininho do cliente | Aviso sem valores |

Durante a divergência ou com a conferência pendente, ficam bloqueados publicar e gerar texto por IA. Salvar rascunho segue liberado. O PDF, o histórico e a exportação de dados já exigem publicação.

## Como sair da divergência

Na tela da análise, o consultor corrige só o total, quando o erro foi de digitação, ou reenvia o relatório de Vendas. Depois, processa de novo. Fica registrado quem informou o total, mas não há histórico de valores anteriores.

Não existe liberação manual: se os dois totais divergem por um motivo legítimo, a análise fica presa, ou alguém precisa informar o valor calculado para liberá-la.

## Análises sem conferência

Uma análise legada pode estar sem registro em `validacao_pdv`. A tela avisa sobre a ausência de conferência de vendas. Informe o total na tela da análise e processe de novo para conferir. A exigência da conferência de compras para um par a publicar continua valendo.

## Implantação

A revisão `e2f7a94c1d35` depende de `c7d41e9a2b60`. Aplicar a nova aplica as duas, e o `upgrade` é manual, como nas demais migrações.

Antes da migração, envio, processamento e painéis seguem funcionando, sem campo e sem card, e **toda nova publicação é recusada**: publicar sem a tabela desligaria a trava sem ninguém saber. Corrigir o texto de uma devolutiva já publicada continua liberado. Aplicada a migração, a trava passa a valer em até 30 segundos, sem reiniciar o processo.

O downgrade recusa apagar dados: só remove a tabela vazia. Rode-o com o serviço parado, porque com tráfego ele pode abortar por deadlock, e aí basta repetir. Depois de um downgrade com o processo no ar, reinicie-o, porque a presença da tabela fica guardada.

Os tópicos do Guia "Como fazer o upload dos relatórios?" e "Como exportar os relatórios do meu sistema PDV?", se já estiverem gravados, não mudam com o `seed_guia.py`, que só insere o que falta. Para citarem o total de vendas, ajuste-os em `/admin/guia`.

## Testes

`tests/test_trava_pdv.py` cobre as regras e as telas em SQLite. `tests/test_trava_pdv_postgresql.py` cobre a migração, o RLS e as corridas com lock de linha em um PostgreSQL temporário, e só roda com `NEXO_TEST_POSTGRES_BIN` definido, como na CI.
