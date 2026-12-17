"""NEXO Universal Compiler: memória adaptativa de leiautes de relatório e trilha de uso.

Revision ID: a7c3e9f1b5d8
Revises: d3f5b7a9c1e2

Somente tabelas novas (expand), sem tocar em nenhuma existente:
  - compilador_layout: o leiaute aprendido de uma empresa (títulos normalizados, campo do ETL de cada um e a base de
    evidência dele, assinaturas, origem do PDV como hash, evidências, versão do mapeamento, usos e validade:
    APROVADO provisório, CONFIRMADO depois do processamento, INVALIDADO com o motivo);
  - compilador_uso: cada decisão do compilador num upload (NATIVO, APROVADO ou RECUSADO), com análise, leiaute,
    SHA-256 do recebido e do template, mapeamento aplicado, motivo da recusa e o original do upload compilado
    vigente (para reprocessar);
  - compilador_conhecimento e compilador_conhecimento_empresa: a biblioteca global (título feito só de palavras do
    léxico -> campo do ETL) e qual empresa confirmou ou contradisse cada item.
Nenhum valor financeiro é gravado (o original do upload compilado fica com o uso, da própria empresa, e sai com a
análise). As linhas saem com a empresa (e o uso, com a análise) por ON DELETE CASCADE, sem relationship: as
exclusões de empresa e de análise não consultam estas tabelas.

Os novos envios de VENDAS e COMPRAS dependem destas quatro tabelas.
Aplique a revisão antes de publicar o código (Docs/NEXO_ADAPTIVE_DECODER.md).

Revisão ajustada na correção da auditoria independente antes de qualquer implantação: nunca foi aplicada fora de
bancos descartáveis de teste. Um banco descartável com a versão anterior desta revisão deve ser recriado.

No PostgreSQL as tabelas nascem com RLS ligado, sem os privilégios da API do Supabase (anon e authenticated) e com as
políticas deny_api_access e acesso_servidor, como avaliacao_cliente (d3f5b7a9c1e2): a aplicação entra como dona das
tabelas e a API pública do Supabase não lê nem grava nelas.

O downgrade recusa apagar dados: só remove a estrutura com as tabelas vazias.
"""

from alembic import op
import sqlalchemy as sa


revision = "a7c3e9f1b5d8"
down_revision = "d3f5b7a9c1e2"
branch_labels = None
depends_on = None

_TABELAS = ("compilador_conhecimento_empresa", "compilador_conhecimento", "compilador_uso", "compilador_layout")

# O mesmo bloco de d3f5b7a9c1e2, mais as sequências dos SERIAL (como c8e2a4f6b0d1): o Supabase também dá a anon e
# authenticated as tabelas e sequências novas. Sem "%" no texto: a prévia offline (--sql) sai igual ao que roda.
_POLITICAS_POSTGRESQL = """
DO $$
DECLARE
    tabela text;
    sequencia text;
    papeis_api text;
    papeis_servidor text;
BEGIN
    SELECT string_agg(quote_ident(rolname), ', ' ORDER BY rolname) INTO papeis_api
      FROM pg_roles WHERE rolname IN ('anon', 'authenticated');
    SELECT string_agg(quote_ident(rolname), ', ' ORDER BY rolname) INTO papeis_servidor
      FROM pg_roles WHERE rolname IN ('postgres', 'service_role');
    FOREACH tabela IN ARRAY ARRAY['compilador_layout', 'compilador_uso', 'compilador_conhecimento',
                                  'compilador_conhecimento_empresa'] LOOP
        EXECUTE 'ALTER TABLE ' || quote_ident(tabela) || ' ENABLE ROW LEVEL SECURITY';
        IF papeis_api IS NOT NULL THEN
            EXECUTE 'REVOKE ALL ON TABLE ' || quote_ident(tabela) || ' FROM ' || papeis_api;
            IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = current_schema()
                           AND tablename = tabela AND policyname = 'deny_api_access') THEN
                EXECUTE 'CREATE POLICY deny_api_access ON ' || quote_ident(tabela)
                     || ' AS RESTRICTIVE FOR ALL TO ' || papeis_api || ' USING (false) WITH CHECK (false)';
            END IF;
        END IF;
        IF papeis_servidor IS NOT NULL AND NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = current_schema()
                                                       AND tablename = tabela AND policyname = 'acesso_servidor') THEN
            EXECUTE 'CREATE POLICY acesso_servidor ON ' || quote_ident(tabela)
                 || ' AS PERMISSIVE FOR ALL TO ' || papeis_servidor || ' USING (true) WITH CHECK (true)';
        END IF;
    END LOOP;
    IF papeis_api IS NOT NULL THEN
        FOREACH sequencia IN ARRAY ARRAY[pg_get_serial_sequence('compilador_layout', 'id_layout'),
                                         pg_get_serial_sequence('compilador_uso', 'id_uso'),
                                         pg_get_serial_sequence('compilador_conhecimento', 'id_conhecimento')] LOOP
            IF sequencia IS NOT NULL THEN
                EXECUTE 'REVOKE ALL ON SEQUENCE ' || sequencia || ' FROM ' || papeis_api;
            END IF;
        END LOOP;
    END IF;
END
$$;
"""


def upgrade():
    op.create_table(
        "compilador_layout",
        sa.Column("id_layout", sa.Integer(), nullable=False),
        sa.Column("id_empresa", sa.Integer(), nullable=False),
        sa.Column("tipo_relatorio", sa.String(length=10), nullable=False),
        sa.Column("assinatura", sa.String(length=64), nullable=False),
        sa.Column("assinatura_conjunto", sa.String(length=64), nullable=False),
        sa.Column("identificacao_pdv", sa.String(length=120), nullable=True),
        sa.Column("titulos", sa.Text(), nullable=False),
        sa.Column("mapeamento", sa.Text(), nullable=False),
        sa.Column("bases", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("evidencias", sa.Text(), nullable=False),
        sa.Column("versao_compilador", sa.String(length=80), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("estado", sa.String(length=12), nullable=False),
        sa.Column("usos", sa.Integer(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ultimo_uso_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("motivo_invalidacao", sa.String(length=300), nullable=True),
        sa.CheckConstraint("tipo_relatorio IN ('VENDAS', 'COMPRAS')", name="ck_compilador_layout_tipo"),
        sa.CheckConstraint("estado IN ('APROVADO', 'CONFIRMADO', 'INVALIDADO')", name="ck_compilador_layout_estado"),
        sa.CheckConstraint("(estado IN ('APROVADO', 'CONFIRMADO') AND invalidado_em IS NULL) OR "
                           "(estado = 'INVALIDADO' AND invalidado_em IS NOT NULL)",
                           name="ck_compilador_layout_validade"),
        sa.CheckConstraint("estado <> 'CONFIRMADO' OR confirmado_em IS NOT NULL",
                           name="ck_compilador_layout_confirmacao"),
        sa.CheckConstraint("versao >= 1 AND usos >= 1", name="ck_compilador_layout_contagem"),
        sa.ForeignKeyConstraint(["id_empresa"], ["empresa.id_empresa"], name="fk_compilador_layout_empresa",
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id_layout"),
        sa.UniqueConstraint("id_empresa", "tipo_relatorio", "assinatura", "versao",
                            name="uq_compilador_layout_versao"),
    )
    op.create_index("ix_compilador_layout_empresa", "compilador_layout",
                    ["id_empresa", "tipo_relatorio", "estado"], unique=False)
    op.create_table(
        "compilador_uso",
        sa.Column("id_uso", sa.Integer(), nullable=False),
        sa.Column("id_empresa", sa.Integer(), nullable=False),
        sa.Column("id_analise", sa.Integer(), nullable=False),
        sa.Column("id_layout", sa.Integer(), nullable=True),
        sa.Column("tipo_relatorio", sa.String(length=10), nullable=False),
        sa.Column("decisao", sa.String(length=10), nullable=False),
        sa.Column("origem", sa.String(length=12), nullable=True),
        sa.Column("sha256_original", sa.String(length=64), nullable=False),
        sa.Column("sha256_template", sa.String(length=64), nullable=True),
        sa.Column("mapeamento", sa.Text(), nullable=True),
        sa.Column("motivo", sa.String(length=300), nullable=True),
        sa.Column("celulas_recodificadas", sa.Integer(), nullable=True),
        sa.Column("original", sa.LargeBinary(), nullable=True),
        sa.Column("versao_compilador", sa.String(length=80), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("tipo_relatorio IN ('VENDAS', 'COMPRAS')", name="ck_compilador_uso_tipo"),
        sa.CheckConstraint("decisao IN ('NATIVO', 'APROVADO', 'RECUSADO')", name="ck_compilador_uso_decisao"),
        sa.CheckConstraint("origem IS NULL OR origem IN ('MEMORIA', 'INVESTIGACAO')", name="ck_compilador_uso_origem"),
        sa.CheckConstraint("(decisao = 'APROVADO' AND origem IS NOT NULL AND sha256_template IS NOT NULL "
                           "AND mapeamento IS NOT NULL) OR (decisao <> 'APROVADO' AND origem IS NULL "
                           "AND original IS NULL)", name="ck_compilador_uso_coerencia"),
        sa.ForeignKeyConstraint(["id_empresa"], ["empresa.id_empresa"], name="fk_compilador_uso_empresa",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["id_analise"], ["analise.id_analise"], name="fk_compilador_uso_analise",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["id_layout"], ["compilador_layout.id_layout"], name="fk_compilador_uso_layout",
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id_uso"),
    )
    op.create_index("ix_compilador_uso_empresa", "compilador_uso", ["id_empresa"], unique=False)
    op.create_index("ix_compilador_uso_analise", "compilador_uso", ["id_analise"], unique=False)
    op.create_index("ix_compilador_uso_layout", "compilador_uso", ["id_layout"], unique=False)
    op.create_table(
        "compilador_conhecimento",
        sa.Column("id_conhecimento", sa.Integer(), nullable=False),
        sa.Column("tipo_relatorio", sa.String(length=10), nullable=False),
        sa.Column("titulo", sa.String(length=120), nullable=False),
        sa.Column("campo", sa.String(length=20), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("versao_compilador", sa.String(length=80), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("tipo_relatorio IN ('VENDAS', 'COMPRAS')", name="ck_compilador_conhecimento_tipo"),
        sa.CheckConstraint("versao >= 1", name="ck_compilador_conhecimento_versao"),
        sa.PrimaryKeyConstraint("id_conhecimento"),
        sa.UniqueConstraint("tipo_relatorio", "titulo", "campo", name="uq_compilador_conhecimento"),
    )
    op.create_table(
        "compilador_conhecimento_empresa",
        sa.Column("id_conhecimento", sa.Integer(), nullable=False),
        sa.Column("id_empresa", sa.Integer(), nullable=False),
        sa.Column("papel", sa.String(length=10), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("papel IN ('CONFIRMA', 'CONTRADIZ')", name="ck_compilador_conhecimento_empresa_papel"),
        sa.ForeignKeyConstraint(["id_conhecimento"], ["compilador_conhecimento.id_conhecimento"],
                                name="fk_compilador_conhecimento_empresa_conhecimento", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["id_empresa"], ["empresa.id_empresa"],
                                name="fk_compilador_conhecimento_empresa_empresa", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id_conhecimento", "id_empresa"),
    )
    op.create_index("ix_compilador_conhecimento_empresa_empresa", "compilador_conhecimento_empresa",
                    ["id_empresa"], unique=False)
    if op.get_bind().dialect.name == "postgresql":
        op.execute(_POLITICAS_POSTGRESQL)


def downgrade():
    conexao = op.get_bind()
    if conexao.dialect.name == "postgresql":
        # Uma escrita em andamento não aparece na contagem e seria apagada pelo DROP: espera por ela. As tabelas-mãe
        # primeiro, na ordem das requisições (como e2f7a94c1d35 e d3f5b7a9c1e2): o DROP das FKs também as trava.
        op.execute("LOCK TABLE empresa, analise, " + ", ".join(_TABELAS) + " IN ACCESS EXCLUSIVE MODE")
    for tabela in _TABELAS:
        if conexao.execute(sa.text(f"SELECT COUNT(*) FROM {tabela}")).scalar():
            raise RuntimeError(
                f"Downgrade do NEXO Universal Compiler recusado: há dados em {tabela}. "
                "Faça backup e decida o que fazer com eles antes de remover a estrutura."
            )
    op.drop_index("ix_compilador_conhecimento_empresa_empresa", table_name="compilador_conhecimento_empresa")
    op.drop_table("compilador_conhecimento_empresa")
    op.drop_table("compilador_conhecimento")
    op.drop_index("ix_compilador_uso_layout", table_name="compilador_uso")
    op.drop_index("ix_compilador_uso_analise", table_name="compilador_uso")
    op.drop_index("ix_compilador_uso_empresa", table_name="compilador_uso")
    op.drop_table("compilador_uso")
    op.drop_index("ix_compilador_layout_empresa", table_name="compilador_layout")
    op.drop_table("compilador_layout")
