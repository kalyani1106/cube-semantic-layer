const mysql = require("mysql2/promise");

(async () => {
    const db = await mysql.createConnection({
        host: "host.docker.internal",
        port: 3306,
        database: process.env.CUBEJS_DB_NAME || "Mall_Database",
        user: process.env.CUBEJS_DB_USER || "root",
        password: process.env.CUBEJS_DB_PASS || ""
    });

    await db.query(`
        CREATE TABLE IF NOT EXISTS customer_department_mapping (
            customer_id INT PRIMARY KEY,
            department VARCHAR(50) NOT NULL
        )
    `);

    await db.query(`
        INSERT INTO customer_department_mapping
            (customer_id, department)
        SELECT customer_id,
            CASE MOD(customer_id, 3)
                WHEN 1 THEN 'Sales'
                WHEN 2 THEN 'HR'
                ELSE 'Finance'
            END
        FROM customers
        ON DUPLICATE KEY UPDATE
            department = VALUES(department)
    `);

    const [rows] = await db.query(`
        SELECT department, COUNT(*) AS customer_count
        FROM customer_department_mapping
        GROUP BY department
    `);

    console.table(rows);
    await db.end();
})().catch(error => {
    console.error(error.message);
    process.exit(1);
});
