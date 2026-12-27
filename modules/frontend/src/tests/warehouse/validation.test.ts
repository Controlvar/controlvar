/**
 * The checks the warehouse forms make before sending anything. They mirror the
 * API's patterns; the API is still the one that decides.
 */
import fs from 'fs';
import path from 'path';
import {
  DATABRICKS_AWS_ONLY,
  DATABRICKS_CLIENT_ID,
  DATABRICKS_CLIENT_SECRET,
  DATABRICKS_COLUMN,
  DATABRICKS_HOST_HELP,
  DATABRICKS_MAX_QUERY_SECONDS,
  DATABRICKS_PART,
  DATABRICKS_WAREHOUSE_ID,
  DATABRICKS_WORKSPACE_HOST,
  KEY_ENDPOINT,
  KEY_INVALID,
  KEY_NOT_SERVICE_ACCOUNT,
  KEY_TOO_LARGE,
  REDSHIFT_CLUSTER,
  REDSHIFT_DATABASE,
  REDSHIFT_DB_USER,
  REDSHIFT_WORKGROUP,
  ROLE_ARN,
  SNOWFLAKE_ACCOUNT_HELP,
  SNOWFLAKE_ROLE_REFUSED,
  checkBytesPerQuery,
  checkColumn,
  checkDatabricksHost,
  checkDatabricksSecret,
  checkName,
  checkServiceAccountJson,
  checkSnowflakeAccount,
  checkSnowflakeRole,
  checkTable,
  gigabytesToBytes,
} from '@modules/components/warehouse/validation';
import { DATABRICKS_CLIENT_ID as CLIENT_ID, DATABRICKS_HOST, DATABRICKS_WAREHOUSE_ID as WAREHOUSE_ID, SERVICE_ACCOUNT_JSON } from './fixtures';

const REPO_ROOT = path.resolve(__dirname, '..', '..', '..', '..', '..');

describe('service-account key', () => {
  it('accepts a service-account key', () => {
    expect(checkServiceAccountJson(SERVICE_ACCOUNT_JSON)).toBeNull();
  });

  it.each([
    ['not JSON', 'nope', KEY_INVALID],
    ['an array', '[]', KEY_INVALID],
    ['no type', JSON.stringify({ client_email: 'a', private_key: 'b', private_key_id: 'c' }), KEY_INVALID],
    ['a user credential', JSON.stringify({ type: 'authorized_user', client_id: 'x' }), KEY_NOT_SERVICE_ACCOUNT],
    ['workload identity', JSON.stringify({ type: 'external_account' }), KEY_NOT_SERVICE_ACCOUNT],
    ['no private key', JSON.stringify({ type: 'service_account', client_email: 'a', private_key_id: 'c' }), KEY_INVALID],
  ])('refuses %s', (_label, text, message) => {
    expect(checkServiceAccountJson(text)).toBe(message);
  });

  it('refuses a key that names another sign-in endpoint', () => {
    const key = { ...JSON.parse(SERVICE_ACCOUNT_JSON), token_uri: 'https://example.test/token' };
    expect(checkServiceAccountJson(JSON.stringify(key))).toBe(KEY_ENDPOINT);
    const other = { ...JSON.parse(SERVICE_ACCOUNT_JSON), universe_domain: 'example.test' };
    expect(checkServiceAccountJson(JSON.stringify(other))).toBe(KEY_ENDPOINT);
  });

  it('refuses a key over 16 KiB without parsing it', () => {
    expect(checkServiceAccountJson('x'.repeat(16 * 1024 + 1))).toBe(KEY_TOO_LARGE);
  });

  it('never repeats the key in a message', () => {
    for (const text of ['{"type":"authorized_user","secret":"S3CR3T"}', 'S3CR3T', '{"S3CR3T":1}']) {
      expect(checkServiceAccountJson(text) ?? '').not.toContain('S3CR3T');
    }
  });
});

describe('Snowflake', () => {
  it.each(['MYORG-MYACCOUNT', 'acme-prod_1'])('accepts the account %s', (v) => {
    expect(checkSnowflakeAccount(v)).toBeNull();
  });
  it.each([
    'xy12345.eu-west-1',
    'https://myorg-myaccount.snowflakecomputing.com',
    'myorg-myaccount.snowflakecomputing.com',
    'myorg-myaccount.privatelink',
    'MYORG',
  ])('refuses the account %s with the identifier help', (v) => {
    expect(checkSnowflakeAccount(v)).toBe(SNOWFLAKE_ACCOUNT_HELP);
  });
  it.each(['ACCOUNTADMIN', 'securityadmin', 'SysAdmin', 'ORGADMIN', 'USERADMIN'])('refuses the role %s', (v) => {
    expect(checkSnowflakeRole(v)).toBe(SNOWFLAKE_ROLE_REFUSED);
  });
  it('accepts a read-only role', () => {
    expect(checkSnowflakeRole('CONTROLVAR_READER')).toBeNull();
  });
});

describe('table references and columns', () => {
  it.each([
    ['snowflake', 'ANALYTICS.EXPERIMENTS.EXPOSURES'],
    ['bigquery', 'my-analytics-project.experiments.exposures'],
    ['athena', 'analytics.exposures'],
    ['redshift', 'analytics.exposures'],
  ] as const)('accepts a %s reference', (type, ref) => {
    expect(checkTable(ref, type)).toBeNull();
  });

  it('reads a Redshift reference as schema.table', () => {
    expect(checkTable('dev.analytics.exposures', 'redshift')).toMatch(/^Use schema\.table \(2 parts/);
    expect(checkTable('analytics."exposures"', 'redshift')).not.toBeNull();
    expect(checkColumn('user$id', 'redshift', 'User ID column')).toBeNull();
    expect(checkColumn('user-id', 'redshift', 'User ID column')).not.toBeNull();
  });

  // The identifier tampers the API refuses (plan SPEC 3): each is refused here too.
  it.each([
    'A.B."C"',
    'A.B.`C`',
    "A.B.C'",
    'A.B.C;',
    'A.B.C--',
    'A.B./*C',
    `A.B.C${String.fromCharCode(0x2028)}`,
    `A.B.C${String.fromCharCode(0)}`,
    ' A.B.C',
    'A.B.C ',
    'A..C',
    'A.B.C.D',
  ])('refuses the Snowflake reference %j', (ref) => {
    expect(checkTable(ref, 'snowflake')).toMatch(/^Use DATABASE\.SCHEMA\.TABLE/);
  });

  it('refuses an Athena reference with three parts or capitals', () => {
    expect(checkTable('db.schema.t', 'athena')).not.toBeNull();
    expect(checkTable('DB.t', 'athena')).not.toBeNull();
  });

  it('checks columns per dialect', () => {
    expect(checkColumn('user_id', 'athena', 'User ID column')).toBeNull();
    expect(checkColumn('UserId', 'athena', 'User ID column')).not.toBeNull();
    expect(checkColumn('USER$ID', 'snowflake', 'User ID column')).toBeNull();
    expect(checkColumn('user id', 'bigquery', 'User ID column')).not.toBeNull();
  });
});

describe('names and limits', () => {
  it('refuses empty and multi-line names', () => {
    expect(checkName('')).toBe('Name is required.');
    expect(checkName('a\nb')).toMatch(/line breaks/);
    expect(checkName('Prod analytics')).toBeNull();
  });

  it('reads GB and enforces the 10 MB floor', () => {
    expect(gigabytesToBytes('50')).toBe(50_000_000_000);
    expect(gigabytesToBytes('0.5')).toBe(500_000_000);
    expect(gigabytesToBytes('1e3')).toBeNull();
    expect(checkBytesPerQuery('0.001')).toMatch(/at least 0\.01 GB/);
    expect(checkBytesPerQuery('0.01')).toBeNull();
  });
});

describe('role-based connections (Amazon Athena, Amazon Redshift)', () => {
  it('takes a role under /controlvar-warehouse/ only', () => {
    expect(ROLE_ARN.test('arn:aws:iam::123456789012:role/controlvar-warehouse/controlvar-reader')).toBe(true);
    expect(ROLE_ARN.test('arn:aws:iam::123456789012:role/controlvar-warehouse/R+=,.@_-1')).toBe(true);
    for (const refused of [
      'arn:aws:iam::123456789012:role/controlvar-reader',
      'arn:aws:iam::123456789012:role/other/controlvar-reader',
      'arn:aws:iam::123456789012:role/controlvar-warehouse/sub/reader',
      `arn:aws:iam::123456789012:role/controlvar-warehouse/${'r'.repeat(65)}`,
      'arn:aws:iam::12345678901:role/controlvar-warehouse/reader',
    ]) {
      expect(ROLE_ARN.test(refused)).toBe(false);
    }
  });

  // The API's patterns (warehouse_connections.py), case by case.
  it.each([
    [REDSHIFT_WORKGROUP, ['abc', 'a'.repeat(64), '0-analytics-1'], ['ab', 'Analytics', 'an_alytics', 'a'.repeat(65)]],
    [REDSHIFT_CLUSTER, ['a', `a${'b'.repeat(62)}`, 'prod-cluster-1'], ['1prod', 'Prod', 'a'.repeat(64), 'a_b']],
    [REDSHIFT_DATABASE, ['dev', '_dev$1', 'd'.repeat(127)], ['Dev', '1dev', 'dev-1', '', 'd'.repeat(128)]],
    [REDSHIFT_DB_USER, ['reader.one+two@acme_co-x', 'r'.repeat(64)], ['Reader', '1reader', 'a:b', 'a/b', 'r'.repeat(65)]],
  ])('the Redshift pattern %s accepts and refuses as the API does', (pattern, accepted, refused) => {
    for (const value of accepted) expect(pattern.test(value)).toBe(true);
    for (const value of refused) expect(pattern.test(value)).toBe(false);
  });
});

/** `NAME: Final = re.compile(r"...")` in a backend module, read at run time (the text may wrap a line). */
function backendPattern(file: string, name: string): string {
  const source = fs.readFileSync(path.join(REPO_ROOT, file), 'utf8');
  const m = new RegExp(`^${name}: Final = re\\.compile\\(\\s*r"([^"]+)"\\s*\\)`, 'm').exec(source);
  if (!m) throw new Error(`no ${name} in ${file}`);
  return m[1];
}

const CONNECTOR = 'modules/backend/app/warehouse/databricks.py';
const IDENTIFIERS = 'modules/backend/app/core/warehouse_identifiers.py';

describe('Databricks connections', () => {
  // Each form pattern is the backend's own text, anchored: never stricter than the API, never looser.
  it.each([
    [DATABRICKS_WORKSPACE_HOST, CONNECTOR, 'WORKSPACE_HOST'],
    [DATABRICKS_WAREHOUSE_ID, CONNECTOR, 'WAREHOUSE_ID'],
    [DATABRICKS_CLIENT_ID, CONNECTOR, 'CLIENT_ID'],
    [DATABRICKS_CLIENT_SECRET, CONNECTOR, 'CLIENT_SECRET'],
    [DATABRICKS_PART, IDENTIFIERS, '_DATABRICKS_PART'],
    [DATABRICKS_COLUMN, IDENTIFIERS, '_DATABRICKS_COLUMN'],
  ])('the pattern %s is the backend’s %s %s, anchored', (pattern, file, name) => {
    const text = backendPattern(file, name);
    expect(text.length).toBeGreaterThan(8);
    expect(pattern.source).toBe(`^(?:${text})$`);
    expect(pattern.flags).toBe('');
  });

  it('takes the workspace host of the backend’s fake, and any one-label AWS host', () => {
    for (const host of [DATABRICKS_HOST, 'a.cloud.databricks.com', `${'a'.repeat(63)}.cloud.databricks.com`]) {
      expect(checkDatabricksHost(host)).toBeNull();
    }
  });

  // Refused in the field, each with a fixed message that never repeats the value.
  it.each([
    ['a lookalike suffix', 'x.cloud.databricks.com.example.com'],
    ['a trailing dot', `${DATABRICKS_HOST}.`],
    ['a port', `${DATABRICKS_HOST}:443`],
    ['userinfo', `user@${DATABRICKS_HOST}`],
    ['an IP literal', '93.184.216.34'],
    ['http', `http://${DATABRICKS_HOST}`],
    ['https', `https://${DATABRICKS_HOST}`],
    ['a path', `${DATABRICKS_HOST}/x`],
    ['two labels', 'a.b.cloud.databricks.com'],
    ['no workspace label', 'cloud.databricks.com'],
    ['the account console', 'accounts.cloud.databricks.com'],
    ['an xn-- label', 'xn--a.cloud.databricks.com'],
    ['xn-- inside a label', 'aaxn--b.cloud.databricks.com'],
    ['upper case', DATABRICKS_HOST.toUpperCase()],
    ['an upper-case suffix', 'dbc-1.Cloud.Databricks.com'],
    ['a trailing newline', `${DATABRICKS_HOST}\n`],
    ['a trailing space', `${DATABRICKS_HOST} `],
    ['a leading space', ` ${DATABRICKS_HOST}`],
    ['a 64-character label', `${'a'.repeat(64)}.cloud.databricks.com`],
  ])('refuses %s', (_label, host) => {
    expect(checkDatabricksHost(host)).toBe(DATABRICKS_HOST_HELP);
  });

  it.each([
    'adb-1234567890123456.7.azuredatabricks.net',
    'ADB-1.2.AZUREDATABRICKS.NET',
    'x.gcp.databricks.com',
    'dbc-1.cloud.databricks.us',
    'adb-1.2.databricks.azure.cn',
    'adb-1.2.databricks.azure.us',
  ])('refuses %s as a workspace hosted outside AWS', (host) => {
    expect(checkDatabricksHost(host)).toBe(DATABRICKS_AWS_ONLY);
    expect(DATABRICKS_AWS_ONLY).not.toContain(host);
  });

  it('asks for a host that is missing', () => {
    expect(checkDatabricksHost('')).toBe('Workspace host is required.');
  });

  it.each([
    [DATABRICKS_WAREHOUSE_ID, [WAREHOUSE_ID], [WAREHOUSE_ID.toUpperCase(), WAREHOUSE_ID.slice(0, -1), `${WAREHOUSE_ID}0`, '0a1b2c3d4e5f6a7g', `/sql/1.0/warehouses/${WAREHOUSE_ID}`, `${WAREHOUSE_ID}\n`, ` ${WAREHOUSE_ID}`]],
    [DATABRICKS_CLIENT_ID, [CLIENT_ID], [CLIENT_ID.toUpperCase(), `x${CLIENT_ID}`, `${CLIENT_ID}x`, CLIENT_ID.replace(/-/g, ''), `{${CLIENT_ID}}`, `${CLIENT_ID}\n`]],
    [DATABRICKS_CLIENT_SECRET, ['a'.repeat(16), '~'.repeat(512), `${'!'.repeat(8)}${'z'.repeat(8)}`], ['a'.repeat(15), 'a'.repeat(513), `${'a'.repeat(16)} ${'b'.repeat(16)}`, `${'a'.repeat(16)}\n`, `${'a'.repeat(16)}\tb`, `${'a'.repeat(16)}é`]],
  ])('the pattern %s takes exactly what the connector takes', (pattern, accepted, refused) => {
    for (const value of accepted) expect(pattern.test(value)).toBe(true);
    for (const value of refused) expect(pattern.test(value)).toBe(false);
  });

  it('asks for a secret only when one is needed, and never repeats it', () => {
    expect(checkDatabricksSecret('')).toBe('Client secret is required.');
    expect(checkDatabricksSecret('a'.repeat(16))).toBeNull();
    expect(checkDatabricksSecret('short-secret')).not.toContain('short-secret');
  });

  it('has the API’s time limit for a Databricks statement: 10 to 20 seconds, default 20', () => {
    const snapshot = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, 'docs', 'api', 'openapi-v1.full.json'), 'utf8'));
    for (const name of ['DatabricksConnectionCreate', 'DatabricksConnectionUpdate', 'DatabricksConnectionTest']) {
      const limit = snapshot.components.schemas[name].properties.query_timeout_seconds;
      expect([limit.minimum, limit.maximum, limit.default]).toEqual([10, DATABRICKS_MAX_QUERY_SECONDS, DATABRICKS_MAX_QUERY_SECONDS]);
    }
  });

  it('reads a table as catalog.schema.table, with single hyphens inside a name, and leaves catalogs to the API', () => {
    for (const ref of ['analytics.experiments.exposures', 'main-prod.analytics.exposures', 'a.b.c', `${'t'.repeat(255)}.s.t`, 'hive_metastore.default.exposures']) {
      expect(checkTable(ref, 'databricks')).toBeNull();
    }
    for (const ref of ['experiments.exposures', 'a.b.c.d', 'main--prod.s.t', '-main.s.t', 'main-.s.t', 'a$b.s.t', '`a`.s.t', `${'t'.repeat(256)}.s.t`, 'a.b.c ']) {
      expect(checkTable(ref, 'databricks')).toMatch(/^Use catalog\.schema\.table \(3 parts/);
    }
    expect(checkColumn('user_id', 'databricks', 'User ID column')).toBeNull();
    expect(checkColumn('_user1', 'databricks', 'User ID column')).toBeNull();
    for (const column of ['user-id', 'user$id', '1user', 'user id']) {
      expect(checkColumn(column, 'databricks', 'User ID column')).not.toBeNull();
    }
  });
});
