#!/usr/bin/env python3
"""
Database initialization script
Run this after setting up your database to create tables
"""

from sqlalchemy import text, inspect, create_engine
from sqlalchemy.exc import OperationalError
import os
import re
from dotenv import load_dotenv

load_dotenv()

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _quote_ident(name: str, dialect: str) -> str:
    """Quote an SQL identifier safely (db names come from env config)."""
    if not _IDENT_RE.match(name):
        raise ValueError(f"Invalid database name: {name!r}")
    if dialect == "mysql":
        return f"`{name}`"
    return f'"{name}"'

def create_database_if_not_exists(db_url):
    """Create the database if it doesn't exist"""
    from urllib.parse import urlparse
    
    if db_url.startswith('sqlite'):
        # SQLite creates the file automatically
        return
    
    parsed = urlparse(db_url)
    db_name = parsed.path.lstrip('/')
    
    if db_url.startswith('mysql'):
        # MySQL/MariaDB
        base_url = db_url.rsplit('/', 1)[0]
        temp_engine = create_engine(base_url)
        create_stmt = f"CREATE DATABASE IF NOT EXISTS {_quote_ident(db_name, 'mysql')}"
    elif db_url.startswith('postgresql'):
        # PostgreSQL - connect to 'postgres' database to create new one
        base_url = db_url.rsplit('/', 1)[0] + '/postgres'
        temp_engine = create_engine(base_url, isolation_level="AUTOCOMMIT")
        create_stmt = None  # handled with parameterized queries below
    else:
        return

    try:
        with temp_engine.connect() as conn:
            if db_url.startswith('postgresql'):
                # Check if database exists (parameterized; name validated as identifier)
                result = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": db_name})
                if not result.fetchone():
                    if not _IDENT_RE.match(db_name):
                        raise ValueError(f"Invalid database name: {db_name!r}")
                    conn.execute(text(f"CREATE DATABASE {_quote_ident(db_name, 'postgresql')}"))
                    print(f"✅ Created database '{db_name}'")
                else:
                    print(f"✅ Database '{db_name}' already exists")
            else:
                conn.execute(text(create_stmt))
                conn.commit()
                print(f"✅ Database '{db_name}' ready")
        
        temp_engine.dispose()
    except Exception as e:
        print(f"Note: Could not auto-create database: {e}")


def init_database():
    """Initialize the database with tables and indexes"""
    db_url = os.getenv('DATABASE_URL', '')
    
    db_type = 'SQLite' if db_url.startswith('sqlite') else \
              'MySQL/MariaDB' if db_url.startswith('mysql') else \
              'PostgreSQL' if db_url.startswith('postgresql') else 'Unknown'
    
    print(f"🔧 Initializing {db_type} database...")
    
    # Create database if needed
    create_database_if_not_exists(db_url)
    
    # Now import and create tables
    from app.models import Base
    from app.core import engine
    from sqlalchemy import Column, Integer, String, Boolean, Text

    try:
        # Create all tables
        Base.metadata.create_all(bind=engine)
        print("✅ Tables created successfully!")

        # Lightweight migration for pre-existing databases: add columns that
        # newer code expects (forwarding outcome tracking).
        with engine.begin() as conn:
            for stmt, col in [
                ("ALTER TABLE webhook_request ADD COLUMN method VARCHAR(10) DEFAULT 'POST'", "method"),
                ("ALTER TABLE webhook_request ADD COLUMN status_code INTEGER", "status_code"),
                ("ALTER TABLE webhook_request ADD COLUMN forward_ok BOOLEAN", "forward_ok"),
                ("ALTER TABLE webhook_request ADD COLUMN response_ms INTEGER", "response_ms"),
                ("ALTER TABLE webhook_request ADD COLUMN transform_error TEXT", "transform_error"),
            ]:
                try:
                    conn.execute(text(stmt))
                    print(f"  + migrated column webhook_request.{col}")
                except OperationalError as e:
                    # Column already exists (duplicate column) -> skip.
                    if "duplicate" not in str(e).lower() and "exists" not in str(e).lower():
                        raise
        
        # Verify tables were created
        inspector = inspect(engine)
        tables = inspector.get_table_names()
        print(f"\n📊 Created tables: {', '.join(tables)}")
        
        # Show indexes
        print("\n🔍 Created indexes:")
        for table in tables:
            indexes = inspector.get_indexes(table)
            for idx in indexes:
                print(f"  - {table}.{idx['name']}")
        
        print("\n✨ Database initialization complete!")
        print(f"📍 Database URL: {db_url}")
        
    except Exception as e:
        print(f"❌ Error initializing database: {e}")
        raise

if __name__ == "__main__":
    init_database()
