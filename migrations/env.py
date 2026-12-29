from alembic import context
from sqlalchemy import inspect, text
from sqlalchemy.schema import CreateSchema
from app.db import Base, engine, SCHEMA

with engine.connect() as connection:
    # The app role defaults to combine_db. Reflect with an explicit non-COMBINE
    # default so Alembic keeps its schema-qualified metadata/reflection aligned.
    connection.execute(text("SET search_path TO public"))
    # Alembic needs this namespace before creating its version table.
    # Existing schemas also work with roles lacking database-wide CREATE.
    if not inspect(connection).has_schema(SCHEMA):
        connection.execute(CreateSchema(SCHEMA, if_not_exists=True))
    connection.commit()
    connection.dialect.default_schema_name = "public"
    context.configure(connection=connection,target_metadata=Base.metadata,include_schemas=True,version_table_schema=SCHEMA,
                      include_name=lambda name,type_,parent: name == SCHEMA if type_ == "schema" else True)
    with context.begin_transaction():
        context.run_migrations()
