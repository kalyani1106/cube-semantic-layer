import os
from pathlib import Path
import psycopg2

ROOT = Path(__file__).resolve().parent.parent
env_file = ROOT / ".env"

env = {}
if env_file.exists():
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")

conn = psycopg2.connect(
    host="127.0.0.1",
    port=int(env.get("CUBEJS_DB_PORT", 5432)),
    dbname=env.get("CUBEJS_DB_NAME", "dremio_demo"),
    user=env.get("CUBEJS_DB_USER", "postgres"),
    password=env.get("CUBEJS_DB_PASS", "")
)

cur = conn.cursor()
cur.execute("""
    SELECT table_schema, table_name 
    FROM information_schema.tables 
    WHERE table_schema NOT IN ('information_schema', 'pg_catalog')
    ORDER BY table_schema, table_name;
""")
tables = cur.fetchall()
print("Discovered Tables:", tables)

for schema, tbl in tables:
    cur.execute("""
        SELECT column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position;
    """, (schema, tbl))
    cols = cur.fetchall()
    print(f"\n--- {schema}.{tbl} ---")
    for c in cols:
        print(f"  {c[0]} ({c[1]}, nullable={c[2]})")

cur.execute("""
    SELECT
        tc.table_name, 
        kcu.column_name, 
        ccu.table_name AS foreign_table_name,
        ccu.column_name AS foreign_column_name 
    FROM 
        information_schema.table_constraints AS tc 
        JOIN information_schema.key_column_usage AS kcu
          ON tc.constraint_name = kcu.constraint_name
          AND tc.table_schema = kcu.table_schema
        JOIN information_schema.constraint_column_usage AS ccu
          ON ccu.constraint_name = tc.constraint_name
          AND ccu.table_schema = tc.table_schema
    WHERE tc.constraint_type = 'FOREIGN KEY';
""")
print("\nForeign Keys:", cur.fetchall())

cur.execute("""
    SELECT tc.table_name, kcu.column_name
    FROM information_schema.table_constraints tc
    JOIN information_schema.key_column_usage kcu 
      ON tc.constraint_name = kcu.constraint_name
    WHERE tc.constraint_type = 'PRIMARY KEY';
""")
print("\nPrimary Keys:", cur.fetchall())

cur.close()
conn.close()
