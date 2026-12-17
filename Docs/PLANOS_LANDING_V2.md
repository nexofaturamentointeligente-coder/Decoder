# Pendência comercial do NEXO

A tela pública apresenta DOMO, Fenda F1, Fenda F2, Fenda F3, Combo Fenda Completa, Abismo A1, Abismo A2 e Iceberg Total. A operação interna mantém Bronze, Prata e Ouro. Esta candidata mantém o catálogo, os contratos, a cobrança, as permissões e o banco de dados da base homologada.

No dashboard administrativo, o gráfico **Empresas por plano** usa a mesma lista de categorias e os mesmos valores da base. A alteração no script atualiza as cores quando o tema muda. Nas configurações do cliente, a empresa continua exibindo o selo de seu plano atual.

Uma migração futura exige decisão sobre o que constitui uma empresa ativa em cada agrupamento, quais direitos cada módulo concede, o tratamento de contratos vigentes, os preços efetivamente acordados e a consulta de análises históricas. Não foi definida qualquer equivalência entre os modelos.

## Pontos de integração

| Área | Arquivo e linha | Comportamento atual | Decisão futura |
|---|---|---|---|
| Painel administrativo | `templates/admin/dashboard.html` · 121 | O título ainda apresenta Bronze, Prata e Ouro. O gráfico recebe dashboardData.empresas_plano. | Definir como contar uma empresa com mais de um módulo sem duplicar a base. |
| Agregação e receita | `blueprints/admin.py` · 239 | A agregação lê o plano atual da empresa e a lista de categorias é fixa. O cálculo de receita considera contratos e preço de catálogo. | Definir competência, base de contagem e regra para preço contratado e catálogo. |
| Perfil do cliente | `templates/cliente/configuracoes.html` · 34 | A empresa exibe o selo de seu plano atual. | Apresentar os itens contratados e a situação comercial sem substituir identificadores históricos. |
| Selos | `templates/_macros.html` · 109 | O componente compartilhado interpreta o nome do plano. | Inventariar listagens, detalhes e análises que reutilizam o selo. |
| Cadastro | `templates/admin/empresa_form.html` · 93 | A seleção usa o identificador do plano atual. | Definir como contratar e manter base e adicionais. |
| Contrato | `templates/admin/contrato_form.html` · 66 | O contrato de referência seleciona um plano. | Preservar valores, períodos e condições já acordados. |
| Dados e histórico | `models.py` · 87 | Plano, Empresa.id_plano_atual, o plano de referência de análises e os dados contratuais estão relacionados. | Planejar uma estratégia explícita para os registros legados e manter a leitura histórica. |
| Preço contratado | `models.py` · 796 | O valor mensal contratado tem campo próprio. | Distinguir o preço da contratação do preço exibido na landing. |
| Regras de contrato | `contratos/contract_admin.py` · 282 | A efetivação e a alteração de contratos atualizam a referência da empresa. | Tratar vigência, mudanças no contrato e histórico com regras aprovadas. |
| Preços internos | `comercial/plan_catalog.py` · 55 | A atualização de catálogo trabalha com preços e nomes do modelo anterior. | Conferir as condições de fundador e os serviços avulsos em uma decisão comercial independente. |
| Permissões | `comercial/entitlements.py` · 269 | O controle de acesso depende do catálogo de níveis e funcionalidades. | Aprovar a matriz de acesso e testar a autorização de cada recurso antes de mudar o catálogo. |
| Painel de planos | `blueprints/onboarding.py` · 296 | O portal interno consulta o catálogo operacional. | Separar informações públicas, direitos efetivos e recomendações de upgrade. |
| Raio-X | `templates/onboarding/diagnostico.html` · 47 | A recomendação depende do plano da empresa e da apresentação do diagnóstico. | Validar o que fica visível para cada combinação autorizada. |
| Vitrine pública | `templates/_iceberg.html` · 3 | As oito ofertas aprovadas são apresentadas no Iceberg. | Manter a vitrine independente de permissões e faturamento até a aprovação da próxima etapa. |

## Critério de divulgação

Os documentos comerciais somavam 105 itens dos módulos operativos e 18 dos módulos de auditoria. A soma inclui listas, alertas e serviços. Ela não certifica um número de indicadores técnicos distintos. O levantamento histórico de 127 possibilidades de uso dos dados também tinha outro escopo. Consulte o [catálogo de indicadores executivos](INDICADORES_EXECUTIVOS.md) e confira os dados e permissões necessários antes de divulgar contagens. A organização da V2 preserva os preços e a apresentação da landing.
