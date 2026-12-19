from alembic import context

from backend.database.engine import database
from backend.database.schema import metadata


def migrate(connection):
    context.configure(connection=connection, target_metadata=metadata, transactional_ddl=True)
    with context.begin_transaction():
        context.run_migrations()


provided = context.config.attributes.get("connection")
if provided is not None:
    migrate(provided)
else:
    engine = database()
    with engine.connect() as connection:
        migrate(connection)
    engine.dispose()
