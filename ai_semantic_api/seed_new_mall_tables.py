import pymysql
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"

def get_db_config():
    config = {
        "host": "localhost",
        "port": 3306,
        "user": "root",
        "password": "",
        "database": "Mall_Database",
    }
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k == "CUBEJS_DB_HOST" and v != "host.docker.internal":
                config["host"] = v
            elif k == "CUBEJS_DB_PORT":
                config["port"] = int(v)
            elif k == "CUBEJS_DB_USER":
                config["user"] = v
            elif k == "CUBEJS_DB_PASS":
                config["password"] = v
            elif k == "CUBEJS_DB_NAME":
                config["database"] = v
    return config

def main():
    cfg = get_db_config()
    print(f"Connecting to MySQL {cfg['host']}:{cfg['port']} db={cfg['database']} user={cfg['user']}...")
    conn = pymysql.connect(
        host=cfg["host"],
        port=cfg["port"],
        user=cfg["user"],
        password=cfg["password"],
        database=cfg["database"],
        autocommit=True,
    )
    cursor = conn.cursor()

    # 1. Create stores table
    print("Creating table: stores...")
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS stores (
        store_id INT PRIMARY KEY AUTO_INCREMENT,
        store_name VARCHAR(100) NOT NULL,
        floor_number INT NOT NULL,
        category VARCHAR(50) NOT NULL,
        square_feet INT NOT NULL,
        monthly_rent DECIMAL(10, 2) NOT NULL,
        status VARCHAR(20) NOT NULL DEFAULT 'Active',
        opened_date DATE NOT NULL
    );
    """)

    # 2. Create store_inventory table
    print("Creating table: store_inventory...")
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS store_inventory (
        inventory_id INT PRIMARY KEY AUTO_INCREMENT,
        store_id INT NOT NULL,
        product_id INT NOT NULL,
        stock_quantity INT NOT NULL,
        reorder_threshold INT NOT NULL DEFAULT 10,
        last_restocked_date DATE NOT NULL,
        FOREIGN KEY (store_id) REFERENCES stores(store_id) ON DELETE CASCADE,
        FOREIGN KEY (product_id) REFERENCES products(product_id) ON DELETE CASCADE
    );
    """)

    # 3. Create customer_reviews table
    print("Creating table: customer_reviews...")
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS customer_reviews (
        review_id INT PRIMARY KEY AUTO_INCREMENT,
        customer_id INT NOT NULL,
        product_id INT NOT NULL,
        rating INT NOT NULL,
        review_title VARCHAR(150) NOT NULL,
        review_date DATE NOT NULL,
        verified_purchase VARCHAR(10) NOT NULL DEFAULT 'Yes',
        FOREIGN KEY (customer_id) REFERENCES customers(customer_id) ON DELETE CASCADE,
        FOREIGN KEY (product_id) REFERENCES products(product_id) ON DELETE CASCADE
    );
    """)

    # Seed stores
    cursor.execute("SELECT COUNT(*) FROM stores;")
    if cursor.fetchone()[0] == 0:
        print("Seeding stores...")
        cursor.executemany("""
        INSERT INTO stores (store_id, store_name, floor_number, category, square_feet, monthly_rent, status, opened_date)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
        """, [
            (1, 'Apple Store', 1, 'Electronics', 3500, 25000.00, 'Active', '2023-01-15'),
            (2, 'Zara Flagship', 1, 'Fashion', 5000, 30000.00, 'Active', '2023-02-01'),
            (3, 'Starbucks Coffee', 1, 'Dining', 1200, 8500.00, 'Active', '2023-03-10'),
            (4, 'IKEA Studio', 2, 'Furniture', 4500, 22000.00, 'Active', '2023-04-05'),
            (5, 'Sephora', 2, 'Beauty', 1800, 12000.00, 'Active', '2023-05-20'),
            (6, 'Nike Store', 2, 'Sports', 2800, 18000.00, 'Active', '2023-06-12'),
            (7, 'Gourmet Bistro', 3, 'Dining', 2200, 14000.00, 'Active', '2023-07-01'),
            (8, 'Sony Center', 3, 'Electronics', 2000, 16000.00, 'Renovating', '2023-08-15'),
        ])
        print("Stores seeded successfully.")

    # Seed store_inventory
    cursor.execute("SELECT COUNT(*) FROM store_inventory;")
    if cursor.fetchone()[0] == 0:
        print("Seeding store_inventory...")
        cursor.executemany("""
        INSERT INTO store_inventory (inventory_id, store_id, product_id, stock_quantity, reorder_threshold, last_restocked_date)
        VALUES (%s, %s, %s, %s, %s, %s);
        """, [
            (1, 1, 1, 45, 10, '2026-03-01'),
            (2, 1, 2, 120, 25, '2026-03-05'),
            (3, 1, 5, 80, 20, '2026-03-05'),
            (4, 4, 3, 65, 15, '2026-03-02'),
            (5, 4, 4, 30, 10, '2026-03-02'),
            (6, 8, 1, 20, 8, '2026-02-20'),
            (7, 8, 2, 55, 15, '2026-02-20'),
            (8, 8, 5, 40, 10, '2026-02-20'),
        ])
        print("Store inventory seeded successfully.")

    # Seed customer_reviews
    cursor.execute("SELECT COUNT(*) FROM customer_reviews;")
    if cursor.fetchone()[0] == 0:
        print("Seeding customer_reviews...")
        cursor.executemany("""
        INSERT INTO customer_reviews (review_id, customer_id, product_id, rating, review_title, review_date, verified_purchase)
        VALUES (%s, %s, %s, %s, %s, %s, %s);
        """, [
            (1, 1, 1, 5, 'Exceptional performance and battery life', '2026-02-15', 'Yes'),
            (2, 2, 2, 4, 'Smooth ergonomics, very responsive', '2026-02-18', 'Yes'),
            (3, 3, 3, 5, 'Very comfortable ergonomic chair for work', '2026-02-20', 'Yes'),
            (4, 4, 4, 4, 'Sturdy build and great cable management', '2026-02-25', 'Yes'),
            (5, 5, 5, 5, 'Crisp tactile switches and solid construction', '2026-03-01', 'Yes'),
            (6, 1, 5, 4, 'Great daily typing experience', '2026-03-05', 'Yes'),
            (7, 3, 1, 5, 'Lightning fast rendering and sleek look', '2026-03-08', 'Yes'),
            (8, 2, 3, 3, 'Decent comfort but slightly firm cushion', '2026-03-10', 'No'),
        ])
        print("Customer reviews seeded successfully.")

    print("\nVerification of Table Row Counts:")
    for tbl in ["stores", "store_inventory", "customer_reviews"]:
        cursor.execute(f"SELECT COUNT(*) FROM {tbl};")
        cnt = cursor.fetchone()[0]
        print(f" - {tbl}: {cnt} rows")

    conn.close()

if __name__ == "__main__":
    main()
