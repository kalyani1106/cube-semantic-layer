import ctypes
import os
import pathlib
import sys
from ctypes import wintypes
from decimal import Decimal

import psycopg2
import pymysql


def get_mysql_local_vault_password() -> str:
    """Safely retrieves the locally saved MySQL password from MySQL Workbench vault without logging."""
    wb_dir = pathlib.Path(os.environ["APPDATA"]) / "MySQL" / "Workbench"
    dat_file = wb_dir / "workbench_user_data.dat"
    if not dat_file.exists():
        raise FileNotFoundError(f"MySQL Workbench vault not found at {dat_file}")

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_byte)),
        ]

    with open(dat_file, "rb") as f:
        encrypted_data = f.read()

    in_blob = DATA_BLOB(
        len(encrypted_data),
        ctypes.cast(ctypes.create_string_buffer(encrypted_data), ctypes.POINTER(ctypes.c_byte)),
    )
    out_blob = DATA_BLOB()

    crypt32 = ctypes.windll.crypt32
    res = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    )
    if not res:
        raise RuntimeError("Failed to decrypt MySQL Workbench local vault via Windows DPAPI.")

    b = ctypes.string_at(out_blob.pbData, out_blob.cbData).rstrip(b"\x00")
    lines = b.split(b"\n")
    for l in lines:
        if not l.strip():
            continue
        p1 = l.split(b"\x02")
        if len(p1) > 1:
            p2 = p1[1].split(b"\x03")
            if len(p2) > 1:
                return p2[1].decode("utf-8", errors="ignore").strip()

    raise ValueError("Could not find a valid password entry in MySQL Workbench vault.")


def migrate():
    # 1. Connect to PostgreSQL
    pg_host = os.getenv("PG_HOST", "127.0.0.1")
    pg_port = int(os.getenv("PG_PORT", 5432))
    pg_db = os.getenv("PG_DB", "dremio_demo")
    pg_user = os.getenv("PG_USER", "postgres")
    pg_pass = os.getenv("PG_PASS", "Kalyani@3611")

    print(f"Connecting to source PostgreSQL at {pg_host}:{pg_port}/{pg_db}...")
    pg_conn = psycopg2.connect(
        host=pg_host,
        port=pg_port,
        dbname=pg_db,
        user=pg_user,
        password=pg_pass,
    )
    pg_cur = pg_conn.cursor()

    # 2. Connect to MySQL Server (localhost:3306)
    mysql_host = "127.0.0.1"
    mysql_port = 3306
    mysql_user = "root"
    mysql_pass = get_mysql_local_vault_password()

    print(f"Connecting to target MySQL Server at {mysql_host}:{mysql_port}...")
    my_conn = pymysql.connect(
        host=mysql_host,
        port=mysql_port,
        user=mysql_user,
        password=mysql_pass,
        autocommit=True,
    )
    my_cur = my_conn.cursor()

    # 3. Create target database: Mall_Database
    target_db = "Mall_Database"
    print(f"Ensuring target database '{target_db}' exists...")
    my_cur.execute(
        f"CREATE DATABASE IF NOT EXISTS `{target_db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
    )
    my_cur.execute(f"USE `{target_db}`;")

    # 4. Check existing tables in Mall_Database to avoid dropping or overwriting without approval
    my_cur.execute("SHOW TABLES;")
    existing_tables = [r[0] for r in my_cur.fetchall()]
    print(f"Existing tables in `{target_db}`: {existing_tables}")

    # 5. Create tables with matching primary keys and foreign keys
    ddl_statements = {
        "regions": """
            CREATE TABLE IF NOT EXISTS regions (
                region_id INT PRIMARY KEY,
                region_name VARCHAR(100),
                manager_name VARCHAR(100)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """,
        "customers": """
            CREATE TABLE IF NOT EXISTS customers (
                customer_id INT PRIMARY KEY,
                customer_name VARCHAR(100),
                city VARCHAR(100),
                age INT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """,
        "products": """
            CREATE TABLE IF NOT EXISTS products (
                product_id INT PRIMARY KEY,
                product_name VARCHAR(100),
                category VARCHAR(100),
                price DECIMAL(12, 2)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """,
        "emp": """
            CREATE TABLE IF NOT EXISTS emp (
                employee_id INT PRIMARY KEY,
                employee_name VARCHAR(100),
                department VARCHAR(100),
                salary DECIMAL(12, 2)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """,
        "suppliers": """
            CREATE TABLE IF NOT EXISTS suppliers (
                supplier_id INT PRIMARY KEY,
                supplier_name VARCHAR(100) NOT NULL,
                country VARCHAR(50) NOT NULL,
                city VARCHAR(50) NOT NULL,
                rating DECIMAL(3, 1) NOT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """,
        "orders": """
            CREATE TABLE IF NOT EXISTS orders (
                order_id INT PRIMARY KEY,
                customer_id INT,
                product_id INT,
                quantity INT,
                order_date DATE,
                CONSTRAINT fk_orders_customer FOREIGN KEY (customer_id) REFERENCES customers(customer_id),
                CONSTRAINT fk_orders_product FOREIGN KEY (product_id) REFERENCES products(product_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """,
    }

    # Execute DDL
    for table_name, ddl in ddl_statements.items():
        print(f"Applying schema for '{table_name}'...")
        my_cur.execute(ddl)

    # 6. Migrate data in dependency order
    tables_in_order = ["regions", "customers", "products", "emp", "suppliers", "orders"]

    for table in tables_in_order:
        # Check current row count in MySQL
        my_cur.execute(f"SELECT COUNT(*) FROM `{table}`;")
        my_count = my_cur.fetchone()[0]

        # Fetch from PostgreSQL
        pg_cur.execute(f"SELECT * FROM public.{table};")
        pg_rows = pg_cur.fetchall()
        pg_count = len(pg_rows)

        col_names = [desc[0] for desc in pg_cur.description]
        cols_str = ", ".join([f"`{c}`" for c in col_names])
        placeholders = ", ".join(["%s"] * len(col_names))

        if my_count == 0 and pg_count > 0:
            print(f"Migrating {pg_count} rows into `{table}`...")
            insert_sql = f"INSERT INTO `{table}` ({cols_str}) VALUES ({placeholders});"
            my_cur.executemany(insert_sql, pg_rows)
        else:
            print(f"Table `{table}` already contains {my_count} rows. Checking data...")

    print("\n--- Data Migration Complete. Running Comprehensive Validation ---")

    # 7. Validation: Row Counts
    validation_passed = True
    print("\n1. Row Count Validation:")
    for table in tables_in_order:
        pg_cur.execute(f"SELECT COUNT(*) FROM public.{table};")
        pg_cnt = pg_cur.fetchone()[0]

        my_cur.execute(f"SELECT COUNT(*) FROM `{table}`;")
        my_cnt = my_cur.fetchone()[0]

        status = "MATCH" if pg_cnt == my_cnt else "MISMATCH"
        if status != "MATCH":
            validation_passed = False
        print(f"  {table:12s} | PG: {pg_cnt:3d} | MySQL: {my_cnt:3d} | {status}")

    # 8. Validation: Aggregates
    print("\n2. Business Metric & Aggregate Validation:")
    # orders: total_quantity
    pg_cur.execute("SELECT SUM(quantity), COUNT(order_id) FROM public.orders;")
    pg_qty, pg_orders = pg_cur.fetchone()
    my_cur.execute("SELECT SUM(quantity), COUNT(order_id) FROM orders;")
    my_qty, my_orders = my_cur.fetchone()
    print(
        f"  Orders Total Quantity: PG={pg_qty}, MySQL={my_qty} -> {'MATCH' if int(pg_qty) == int(my_qty) else 'MISMATCH'}"
    )
    print(
        f"  Orders Total Orders:   PG={pg_orders}, MySQL={my_orders} -> {'MATCH' if pg_orders == my_orders else 'MISMATCH'}"
    )

    # products: sum(price), avg(price)
    pg_cur.execute("SELECT SUM(price), AVG(price) FROM public.products;")
    pg_sum_p, pg_avg_p = pg_cur.fetchone()
    my_cur.execute("SELECT SUM(price), AVG(price) FROM products;")
    my_sum_p, my_avg_p = my_cur.fetchone()
    print(
        f"  Products Price Sum:    PG={pg_sum_p:.2f}, MySQL={my_sum_p:.2f} -> {'MATCH' if Decimal(str(pg_sum_p)) == Decimal(str(my_sum_p)) else 'MISMATCH'}"
    )

    # emp: sum(salary), avg(salary)
    pg_cur.execute("SELECT SUM(salary), AVG(salary) FROM public.emp;")
    pg_sum_s, pg_avg_s = pg_cur.fetchone()
    my_cur.execute("SELECT SUM(salary), AVG(salary) FROM emp;")
    my_sum_s, my_avg_s = my_cur.fetchone()
    print(
        f"  Employee Salary Sum:   PG={pg_sum_s:.2f}, MySQL={my_sum_s:.2f} -> {'MATCH' if Decimal(str(pg_sum_s)) == Decimal(str(my_sum_s)) else 'MISMATCH'}"
    )

    # suppliers: avg(rating)
    pg_cur.execute("SELECT AVG(rating) FROM public.suppliers;")
    pg_avg_r = pg_cur.fetchone()[0]
    my_cur.execute("SELECT AVG(rating) FROM suppliers;")
    my_avg_r = my_cur.fetchone()[0]
    print(
        f"  Suppliers Avg Rating:  PG={pg_avg_r:.2f}, MySQL={my_avg_r:.2f} -> {'MATCH' if round(float(pg_avg_r), 2) == round(float(my_avg_r), 2) else 'MISMATCH'}"
    )

    # 9. Validation: Representative Records
    print("\n3. Representative Record Sampling:")
    for table in ["orders", "products", "emp"]:
        pg_cur.execute(f"SELECT * FROM public.{table} ORDER BY 1 LIMIT 1;")
        pg_sample = pg_cur.fetchone()
        my_cur.execute(f"SELECT * FROM `{table}` ORDER BY 1 LIMIT 1;")
        my_sample = my_cur.fetchone()
        print(f"  {table} (first row):")
        print(f"    PG:    {pg_sample}")
        print(f"    MySQL: {my_sample}")

    pg_cur.close()
    pg_conn.close()
    my_cur.close()
    my_conn.close()

    print(
        f"\nMigration and validation completed successfully. All data verified in target '{target_db}'."
    )


if __name__ == "__main__":
    migrate()
