/**
 * Cube.js Configuration
 * Primary active runtime data source: MySQL (Mall_Database on host.docker.internal:3306)
 * Secondary data source: MySQL (analytics_secondary on host.docker.internal:3307)
 * Strict MySQL architecture - no silent fallback to PostgreSQL.
 */
const fs = require('fs');
const path = require('path');

function getEnv() {
  const envFile = path.resolve(__dirname, '.env');
  const env = {};
  if (fs.existsSync(envFile)) {
    const lines = fs.readFileSync(envFile, 'utf8').split('\n');
    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line || line.startsWith('#') || line.indexOf('=') === -1) continue;
      const eqIdx = line.indexOf('=');
      const k = line.substring(0, eqIdx).trim();
      let v = line.substring(eqIdx + 1).trim();
      if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) {
        v = v.substring(1, v.length - 1);
      }
      env[k] = v;
    }
  }
  return env;
}

module.exports = {
  cacheAndQueueDriver:
    process.env.CUBEJS_CACHE_AND_QUEUE_DRIVER ||
    (process.env.CUBEJS_CUBESTORE_HOST ? 'cubestore' : 'memory'),

  driverFactory: ({ dataSource }) => {
    const env = getEnv();

// ClickHouse - Third Data Source
if (dataSource === 'clickhouse') {
  return {
    type: 'clickhouse',
    host: env.CUBEJS_DS_CLICKHOUSE_DB_HOST || process.env.CUBEJS_DS_CLICKHOUSE_DB_HOST || 'clickhouse-server',
    port: parseInt(env.CUBEJS_DS_CLICKHOUSE_DB_PORT || process.env.CUBEJS_DS_CLICKHOUSE_DB_PORT || '8123', 10),
    database: env.CUBEJS_DS_CLICKHOUSE_DB_NAME || process.env.CUBEJS_DS_CLICKHOUSE_DB_NAME || 'analytics',
    username: env.CUBEJS_DS_CLICKHOUSE_DB_USER || process.env.CUBEJS_DS_CLICKHOUSE_DB_USER || 'admin',
    password: env.CUBEJS_DS_CLICKHOUSE_DB_PASS || process.env.CUBEJS_DS_CLICKHOUSE_DB_PASS || '',
  };
}

    if (dataSource === 'secondary' || dataSource === 'mysql_secondary') {
      return {
        type: 'mysql',
        host: env.CUBEJS_DS_SECONDARY_DB_HOST || process.env.CUBEJS_DS_SECONDARY_DB_HOST || 'host.docker.internal',
        port: parseInt(env.CUBEJS_DS_SECONDARY_DB_PORT || process.env.CUBEJS_DS_SECONDARY_DB_PORT || '3307', 10),
        database: env.CUBEJS_DS_SECONDARY_DB_NAME || process.env.CUBEJS_DS_SECONDARY_DB_NAME || 'analytics_secondary',
        user: env.CUBEJS_DS_SECONDARY_DB_USER || process.env.CUBEJS_DS_SECONDARY_DB_USER || 'datahub',
        password: env.CUBEJS_DS_SECONDARY_DB_PASS || process.env.CUBEJS_DS_SECONDARY_DB_PASS || 'datahub',
      };
    }

    const host = env.CUBEJS_DB_HOST || process.env.CUBEJS_DB_HOST || process.env.MYSQLHOST || 'host.docker.internal';
    const port = parseInt(
      env.CUBEJS_DB_PORT ||
        (process.env.CUBEJS_DB_PORT === '5432' ? '3306' : process.env.CUBEJS_DB_PORT) ||
        process.env.MYSQLPORT ||
        '3306',
      10
    );
    const database =
      env.CUBEJS_DB_NAME ||
      (process.env.CUBEJS_DB_NAME === 'dremio_demo' ? 'Mall_Database' : process.env.CUBEJS_DB_NAME) ||
      process.env.MYSQLDATABASE ||
      'Mall_Database';
    const user =
      env.CUBEJS_DB_USER ||
      (process.env.CUBEJS_DB_USER === 'postgres' ? 'root' : process.env.CUBEJS_DB_USER) ||
      process.env.MYSQLUSER ||
      'root';
    const password = env.CUBEJS_DB_PASS || process.env.CUBEJS_DB_PASS || process.env.MYSQLPASSWORD || '';

    // Primary active runtime database: MySQL Server 8.0 (Mall_Database)
    return {
      type: 'mysql',
      host: host,
      port: port,
      database: database,
      user: user,
      password: password,
    };
  },

  queryRewrite: (query, { securityContext }) => {
    const groups = securityContext?.groups || [];
    const department = securityContext?.department;

    // Admin can access all departments.
    if (groups.includes('admin')) {
      return query;
    }

    // Reject requests without a valid department.
    const allowedDepartments = ['Sales', 'HR', 'Finance'];

    if (!allowedDepartments.includes(department)) {
      throw new Error('Access denied: valid department required');
    }

    // Apply RLS only to queries involving the orders cube.
    const queryText = JSON.stringify(query);

    if (queryText.includes('orders.')) {
      query.filters = query.filters || [];

      query.filters.push({
        member: 'orders.department',
        operator: 'equals',
        values: [department]
      });
    }

    return query;
  },

  contextToGroups: ({ securityContext }) => {
    const groups = securityContext?.groups;

    if (!Array.isArray(groups)) {
      return [];
    }

    const allowedGroups = new Set([
      'admin',
      'analyst',
      'viewer',
      'manager',
    ]);

    return [
      ...new Set(
        groups.filter(
          (group) =>
            typeof group === 'string' &&
            allowedGroups.has(group)
        )
      ),
    ];
  },
};

