from alembic import context
from sqlalchemy import text
from app.db import Base, engine, SCHEMA

with engine.connect() as connection:
    # The app role defaults to combine_db. Reflect with an explicit non-COMBINE
    # default so Alembic keeps its schema-qualified metadata/reflection aligned.
    connection.execute(text("SET search_path TO public"))
    connection.commit()
    connection.dialect.default_schema_name = "public"
    context.configure(connection=connection,target_metadata=Base.metadata,include_schemas=True,version_table_schema=SCHEMA,
                      include_name=lambda name,type_,parent: name == SCHEMA if type_ == "schema" else True)
    with context.begin_transaction():
        context.run_migrations()
