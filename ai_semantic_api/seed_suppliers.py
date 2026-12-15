import psycopg2
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
env_file = ROOT / ".env"
env = {}
for line in env_file.read_text(encoding="utf-8-sig").splitlines():
    if "=" in line and not line.startswith("#"):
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
    CREATE TABLE IF NOT EXISTS public.suppliers (
        supplier_id SERIAL PRIMARY KEY,
        supplier_name VARCHAR(100) NOT NULL,
        country VARCHAR(50) NOT NULL,
        city VARCHAR(50) NOT NULL,
        rating NUMERIC(3, 1) NOT NULL
    );
""")
cur.execute("""
    INSERT INTO public.suppliers (supplier_id, supplier_name, country, city, rating) VALUES
    (1, 'TechParts Inc', 'USA', 'San Jose', 4.8),
    (2, 'Nordic Components', 'Germany', 'Berlin', 4.5),
    (3, 'Tokyo Chipsets', 'Japan', 'Tokyo', 4.9),
    (4, 'Silicon Fab', 'USA', 'Austin', 4.2),
    (5, 'Alpine Logistics', 'Germany', 'Munich', 4.7)
    ON CONFLICT (supplier_id) DO NOTHING;
""")
conn.commit()
cur.execute("SELECT COUNT(*) FROM public.suppliers;")
cnt = cur.fetchone()[0]
print(f"Successfully created public.suppliers. Total rows: {cnt}")
cur.close()
conn.close()
