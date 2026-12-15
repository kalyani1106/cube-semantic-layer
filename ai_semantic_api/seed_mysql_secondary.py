import os
import pymysql
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
env_file = ROOT / ".env"
env = {}
if env_file.exists():
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")

mysql_host = env.get("CUBEJS_DS_SECONDARY_DB_HOST", "127.0.0.1")
if mysql_host == "host.docker.internal":
    mysql_host = "127.0.0.1"
mysql_port = int(env.get("CUBEJS_DS_SECONDARY_DB_PORT", 3307))
mysql_user = env.get("CUBEJS_DS_SECONDARY_DB_USER", "datahub")
mysql_pass = env.get("CUBEJS_DS_SECONDARY_DB_PASS", "datahub")
mysql_db = env.get("CUBEJS_DS_SECONDARY_DB_NAME", "analytics_secondary")

print(f"Connecting to MySQL at {mysql_host}:{mysql_port} as {mysql_user}...")
conn = pymysql.connect(
    host=mysql_host,
    port=mysql_port,
    user=mysql_user,
    password=mysql_pass
)
cur = conn.cursor()

# 1. Create separate secondary database
cur.execute(f"CREATE DATABASE IF NOT EXISTS `{mysql_db}`;")
cur.execute(f"USE `{mysql_db}`;")

# 2. Create support_tickets table with JSON document attributes
cur.execute("""
CREATE TABLE IF NOT EXISTS support_tickets (
    ticket_id INT PRIMARY KEY,
    customer_id INT,
    subject VARCHAR(200) NOT NULL,
    channel VARCHAR(50) NOT NULL,
    priority VARCHAR(20) NOT NULL,
    status VARCHAR(20) NOT NULL,
    satisfaction_score INT,
    resolution_time_hours DECIMAL(6, 2),
    created_at DATETIME,
    attributes JSON
);
""")

cur.execute("""
INSERT INTO support_tickets 
(ticket_id, customer_id, subject, channel, priority, status, satisfaction_score, resolution_time_hours, created_at, attributes)
VALUES
(101, 1, 'Delayed delivery on order #1', 'chat', 'high', 'resolved', 5, 2.5, '2026-03-01 10:30:00', '{"device": "iOS", "category": "shipping", "reopened": false}'),
(102, 2, 'Invoice question regarding electronics', 'email', 'medium', 'resolved', 4, 4.0, '2026-03-02 14:15:00', '{"device": "web", "category": "billing", "reopened": false}'),
(103, 3, 'Damaged package replacement request', 'phone', 'urgent', 'closed', 5, 1.2, '2026-03-03 09:00:00', '{"device": "phone", "category": "returns", "reopened": false}'),
(104, 1, 'Warranty extension inquiry', 'chat', 'low', 'open', NULL, NULL, '2026-03-04 16:45:00', '{"device": "Android", "category": "product", "reopened": false}'),
(105, 4, 'Payment gateway card declined', 'web', 'high', 'resolved', 3, 6.5, '2026-03-05 11:20:00', '{"device": "web", "category": "billing", "reopened": true}'),
(106, 5, 'Account login password reset issue', 'email', 'medium', 'closed', 4, 3.0, '2026-03-06 08:30:00', '{"device": "web", "category": "auth", "reopened": false}')
ON DUPLICATE KEY UPDATE subject=VALUES(subject), satisfaction_score=VALUES(satisfaction_score);
""")

# 3. Create marketing_campaigns table
cur.execute("""
CREATE TABLE IF NOT EXISTS marketing_campaigns (
    campaign_id INT PRIMARY KEY,
    campaign_name VARCHAR(100) NOT NULL,
    channel VARCHAR(50) NOT NULL,
    budget DECIMAL(10, 2) NOT NULL,
    spend DECIMAL(10, 2) NOT NULL,
    conversions INT NOT NULL,
    start_date DATE NOT NULL
);
""")

cur.execute("""
INSERT INTO marketing_campaigns 
(campaign_id, campaign_name, channel, budget, spend, conversions, start_date)
VALUES
(1, 'Spring Tech Blitz', 'Search', 5000.00, 4850.00, 320, '2026-01-15'),
(2, 'Home & Living Social Push', 'Social', 3500.00, 3420.00, 215, '2026-02-01'),
(3, 'VIP Customer Loyalty Retargeting', 'Email', 1200.00, 980.00, 180, '2026-02-15'),
(4, 'Global Brand Awareness Q1', 'Video', 8000.00, 7900.00, 410, '2026-03-01')
ON DUPLICATE KEY UPDATE campaign_name=VALUES(campaign_name), spend=VALUES(spend);
""")

conn.commit()

cur.execute("SELECT COUNT(*) FROM support_tickets;")
t_cnt = cur.fetchone()[0]
cur.execute("SELECT COUNT(*) FROM marketing_campaigns;")
c_cnt = cur.fetchone()[0]

print(f"Successfully seeded database '{mysql_db}'!")
print(f"  support_tickets: {t_cnt} rows")
print(f"  marketing_campaigns: {c_cnt} rows")

cur.close()
conn.close()
