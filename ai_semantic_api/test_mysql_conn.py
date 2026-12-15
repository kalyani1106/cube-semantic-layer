import pymysql

try:
    conn = pymysql.connect(
        host="127.0.0.1",
        port=3307,
        user="datahub",
        password="datahub",
        database="datahub"
    )
    cur = conn.cursor()
    cur.execute("SELECT VERSION();")
    ver = cur.fetchone()[0]
    print(f"Connected to MySQL successfully! Version: {ver}")
    cur.execute("SHOW DATABASES;")
    print("Databases:", cur.fetchall())
    cur.close()
    conn.close()
except Exception as e:
    print(f"Connection failed: {e}")
