"""Reservar os dados privados ao servidor, em instalações com os papéis da Data API.

A aplicação Flask entra como proprietária das tabelas. Não mudar o regime de
outros bancos, do catálogo de segmentos e planos ou das tabelas que já receberam
a proteção completa nas respectivas revisões. Nenhuma permissão é concedida.
"""
from alembic import op


revision = "e70b4ac91d36"
down_revision = "a7c3e9f1b5d8"
branch_labels = None
depends_on = None


# Somente recursos mediados pelo servidor. Inclusive documentos e Guia: o
# servidor escolhe o que está publicado e filtra o que exige autenticação.
# ACLs das sequências são independentes das ACLs das respectivas tabelas.
_RESERVAR_AO_SERVIDOR = """
DO $nexo$
DECLARE
    esquema text := current_schema();
    papeis text;
    tabela text;
    relacao text;
    sequencia text;
BEGIN
    SELECT string_agg(quote_ident(rolname), ', ' ORDER BY rolname) INTO papeis
      FROM pg_roles WHERE rolname IN ('anon', 'authenticated');
    IF papeis IS NULL THEN
        RETURN;
    END IF;

    FOREACH tabela IN ARRAY ARRAY[
        'empresa', 'usuario', 'sessao_autenticada',
        'analise', 'upload_relatorio', 'arquivo_armazenado', 'indicador_analise',
        'relatorio_analise', 'produto_curva_abc', 'validacao_pdv',
        'chamado_suporte', 'mensagem_suporte', 'notificacao', 'guia_topico',
        'regime_contratual', 'contrato', 'cobertura_paga', 'evento_contratual', 'historico_preco_plano',
        'preferencia_usuario', 'documento_legal', 'aceite_documento', 'configuracao_sistema'
    ] LOOP
        relacao := quote_ident(esquema) || '.' || quote_ident(tabela);
        EXECUTE 'REVOKE ALL ON TABLE ' || relacao || ' FROM ' || papeis;
        FOR sequencia IN
            SELECT pg_get_serial_sequence(relacao, attname)
            FROM pg_attribute
            WHERE attrelid = relacao::regclass AND attnum > 0 AND NOT attisdropped
        LOOP
            IF sequencia IS NOT NULL THEN
                EXECUTE 'REVOKE ALL ON SEQUENCE ' || sequencia || ' FROM ' || papeis;
            END IF;
        END LOOP;
        EXECUTE 'ALTER TABLE ' || relacao || ' ENABLE ROW LEVEL SECURITY';
        -- Não alterar outras políticas, nem dar BYPASSRLS a um novo papel.
        EXECUTE 'DROP POLICY IF EXISTS nexo_servidor_e70b4ac91d36 ON ' || relacao;
        EXECUTE 'CREATE POLICY nexo_servidor_e70b4ac91d36 ON ' || relacao
             || ' AS RESTRICTIVE FOR ALL TO ' || papeis || ' USING (false) WITH CHECK (false)';
    END LOOP;
END
$nexo$;
"""


def upgrade():
    if op.get_context().dialect.name == "postgresql":
        op.execute(_RESERVAR_AO_SERVIDOR)


def downgrade():
    """A revisão anterior é compatível. Não restaurar privilégios sem um inventário aprovado."""
    pass
