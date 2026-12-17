"""Fechar o catálogo, o controle de versão e as sequências da aplicação à Data API.

Aplicar como proprietário no esquema usado pela aplicação. A conta que migra
deve ser a conta que cria os objetos. O portal serve o catálogo via Flask.
Não remover políticas de terceiros nem reabrir permissões no downgrade.
"""

from alembic import op

revision = "eb62c3f85014"
down_revision = "c48bd7f19e26"
branch_labels = None
depends_on = None


# Inventário fixo desta revisão. Não buscar os modelos atuais nem modificar
# relações de outras aplicações que possam estar no mesmo esquema.
_PRIVACIDADE = """
DO $nexo$
DECLARE
    esquema name := current_schema();
    papel name;
    papeis text;
    api text;
    tabela text;
    relacao text;
    sequencia text;
BEGIN
    SELECT string_agg(quote_ident(rolname), ', ' ORDER BY rolname) INTO api
      FROM pg_roles WHERE rolname IN ('anon', 'authenticated');
    papeis := concat_ws(', ', 'PUBLIC', api);

    -- Só a conta migradora e o esquema corrente. Um GRANT global não pode
    -- ser desfeito por esquema. Recusar em vez de alterar todo o banco.
    IF EXISTS (
        SELECT 1 FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) a
        WHERE d.defaclrole = current_user::regrole AND d.defaclnamespace = 0
          AND d.defaclobjtype IN ('r', 'S') AND (a.grantee = 0 OR a.grantee IN (
              SELECT oid FROM pg_roles WHERE rolname IN ('anon', 'authenticated')))
    ) THEN
        RAISE EXCEPTION 'Revise os privilégios padrão globais do migrador antes de continuar.';
    END IF;
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I REVOKE ALL ON TABLES FROM %s', esquema, papeis);
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I REVOKE ALL ON SEQUENCES FROM %s', esquema, papeis);

    FOREACH tabela IN ARRAY ARRAY[
        'aceite_documento', 'aceite_documento_lead', 'alembic_version', 'analise',
        'arquivo_armazenado', 'avaliacao_cliente', 'brainstorming_dados_pdv',
        'chamado_suporte', 'cobertura_paga', 'compilador_conhecimento',
        'compilador_conhecimento_empresa', 'compilador_layout', 'compilador_uso',
        'conferencia_lote', 'configuracao_sistema', 'contrato', 'diagnostico_entrada',
        'diagnostico_fechamento', 'documento_legal', 'empresa', 'evento_avaliacao',
        'evento_contratual', 'funcionalidade', 'guia_topico', 'historico_preco_plano',
        'indicador_analise', 'lead_avaliacao', 'mensagem_suporte', 'notificacao',
        'plano', 'plano_funcionalidade', 'plano_nivel', 'preferencia_usuario',
        'produto_curva_abc', 'regime_contratual', 'relatorio_analise', 'segmento',
        'sessao_autenticada', 'solicitacao_avaliacao', 'sugestao_melhoria',
        'upload_relatorio', 'usuario', 'validacao_pdv'
    ] LOOP
        relacao := format('%I.%I', esquema, tabela);
        EXECUTE format('REVOKE ALL ON TABLE %s FROM %s', relacao, papeis);
        EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', relacao);
        IF tabela IN ('plano', 'segmento', 'alembic_version', 'conferencia_lote')
           AND api IS NOT NULL THEN
            EXECUTE format('DROP POLICY IF EXISTS nexo_api_eb62c3f85014 ON %s', relacao);
            EXECUTE format('CREATE POLICY nexo_api_eb62c3f85014 ON %s AS RESTRICTIVE FOR ALL TO %s '
                           'USING (false) WITH CHECK (false)', relacao, api);
        END IF;

        FOR sequencia IN SELECT pg_get_serial_sequence(relacao, attname)
                        FROM pg_attribute
                        WHERE attrelid = relacao::regclass AND attnum > 0 AND NOT attisdropped
        LOOP
            IF sequencia IS NOT NULL THEN
                EXECUTE format('REVOKE ALL ON SEQUENCE %s FROM %s', sequencia, papeis);
                FOR papel IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated') LOOP
                    IF has_sequence_privilege(papel, sequencia, 'USAGE,SELECT,UPDATE') THEN
                        RAISE EXCEPTION 'Revise privilégios herdados em % para %.', sequencia, papel;
                    END IF;
                END LOOP;
            END IF;
        END LOOP;
        FOR papel IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated') LOOP
            IF has_table_privilege(papel, relacao, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
               OR has_any_column_privilege(papel, relacao, 'SELECT,INSERT,UPDATE,REFERENCES') THEN
                RAISE EXCEPTION 'Revise privilégios herdados em % para %.', relacao, papel;
            END IF;
        END LOOP;
    END LOOP;
END
$nexo$;
"""


def upgrade():
    if op.get_context().dialect.name == "postgresql":
        op.execute(_PRIVACIDADE)


def downgrade():
    """O esquema anterior é compatível. Recuar a revisão não deve conceder acesso."""
    pass
