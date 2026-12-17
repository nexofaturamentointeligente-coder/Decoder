"""Vincula a conferência de compras ao par processado. Não valida o legado por presunção."""

from alembic import op
import sqlalchemy as sa


revision = "c48bd7f19e26"
down_revision = "e70b4ac91d36"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "conferencia_lote",
        sa.Column("id_analise", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("versao", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("assinatura", sa.String(64), nullable=False),
        sa.Column("aviso", sa.String(600)),
        sa.Column("total_compras", sa.Numeric(14, 2)),
        sa.Column("justificativa", sa.String(500)),
        sa.Column("id_admin", sa.Integer()),
        sa.Column("confirmado_em", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["id_analise"], ["analise.id_analise"],
                                name="fk_conferencia_lote_analise", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["id_admin"], ["usuario.id_usuario"],
                                name="fk_conferencia_lote_usuario", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id_analise", "versao"),
    )
    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE conferencia_lote ENABLE ROW LEVEL SECURITY")
        op.execute("REVOKE ALL ON TABLE conferencia_lote FROM PUBLIC")
        op.execute("""
        DO $priv$
        DECLARE papel text;
        BEGIN
            FOR papel IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated') LOOP
                EXECUTE format('REVOKE ALL ON TABLE conferencia_lote FROM %I', papel);
            END LOOP;
        END
        $priv$;
        """)


def downgrade():
    conexao = op.get_bind()
    if conexao.dialect.name == "postgresql":
        # Esperar as escritas antes de verificar a tabela. O DROP também
        # trava as duas referências. Seguir a ordem normal das requisições.
        op.execute("LOCK TABLE usuario, analise, conferencia_lote IN ACCESS EXCLUSIVE MODE")
    if conexao.execute(sa.text("SELECT 1 FROM conferencia_lote LIMIT 1")).first() is not None:
        raise RuntimeError("Há conferências de lotes. A reversão não pode apagar o histórico.")
    op.drop_table("conferencia_lote")
