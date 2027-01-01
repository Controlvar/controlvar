/**
 * Create or edit a warehouse connection (ADMIN only; the page decides).
 *
 * The two secrets, a BigQuery service-account key and a Databricks client
 * secret, each live in this component's state and nowhere else: each is sent
 * in the request body, cleared the moment a save succeeds, and rendered by
 * nothing except the field it was typed into. The API never returns either.
 *
 * Only enabled connectors can be chosen. A connector the deployment has not
 * enabled is listed, marked "Not yet available", and its option is disabled;
 * if the chosen type is somehow not enabled, nothing is sent.
 *
 * check() and buildBody() (the field rules and the request body) end in
 * `assertNever`; the form's other per-type branches do not.
 */
import React, { useMemo, useRef, useState } from 'react';
import {
  AthenaBody,
  BigQueryBody,
  Connection,
  ConnectionBody,
  ConnectionCreated,
  Connector,
  DatabricksBody,
  RedshiftBody,
  SnowflakeBody,
  UnsavedTestBody,
  WarehouseType,
  warehouseName,
  warehouseService,
} from '@modules/services/warehouse';
import {
  ActionError,
  BUTTON_PRIMARY,
  BUTTON_SECONDARY,
  DATABRICKS_TEST_COST_NOTE,
  Field,
  INPUT_CLASS,
  errorField,
  errorText,
} from '@modules/components/warehouse/common';
import {
  ATHENA_DATABASE,
  ATHENA_WORKGROUP,
  AWS_REGION,
  BIGQUERY_LOCATION,
  BIGQUERY_LOCATION_HELP,
  BIGQUERY_PROJECT,
  BIGQUERY_PROJECT_HELP,
  DATABRICKS_CLIENT_ID,
  DATABRICKS_CLIENT_ID_HELP,
  DATABRICKS_MAX_QUERY_SECONDS,
  DATABRICKS_SAVED_TOGETHER,
  DATABRICKS_WAREHOUSE_ID,
  DATABRICKS_WAREHOUSE_ID_HELP,
  FieldErrors,
  isKnownWarehouseType,
  REDSHIFT_CLUSTER,
  REDSHIFT_CLUSTER_HELP,
  REDSHIFT_DATABASE,
  REDSHIFT_DATABASE_HELP,
  REDSHIFT_DB_USER,
  REDSHIFT_DB_USER_HELP,
  REDSHIFT_WORKGROUP,
  REDSHIFT_WORKGROUP_HELP,
  ROLE_ARN,
  ROLE_ARN_HELP,
  checkBytesPerQuery,
  checkDatabricksHost,
  checkDatabricksSecret,
  checkInteger,
  checkName,
  checkPattern,
  checkServiceAccountJson,
  checkSnowflakeAccount,
  checkSnowflakeObject,
  checkSnowflakeRole,
  formatBytes,
  gigabytesToBytes,
  UNKNOWN_WAREHOUSE_TYPE,
} from '@modules/components/warehouse/validation';

type Values = Record<string, string>;

/** Serverless (a workgroup) or provisioned (a cluster and a database user). */
export type RedshiftShape = 'serverless' | 'provisioned';

/** The types whose queries are capped in bytes; the others are capped in time. */
export const BYTE_CAPPED: ReadonlySet<WarehouseType> = new Set<WarehouseType>(['bigquery', 'athena']);

/**
 * The types tested before they are saved: such a connection is saved only once a test has passed
 * with exactly the values being saved. A role's trust policy (Athena, Redshift) needs the external
 * ID generated on save, and a Snowflake key pair is generated on save, so those are tested after.
 */
export const TEST_BEFORE_SAVE: ReadonlySet<WarehouseType> = new Set<WarehouseType>(['bigquery', 'databricks']);

/** The Databricks time-limit help: Controlvar asks Databricks to cancel, and the limit is at most 20 s. */
export const DATABRICKS_TIME_LIMIT_HELP =
  'Seconds each statement may run, 10 to 20. Controlvar asks Databricks to cancel a statement still running at ' +
  'this limit, so each statement must finish within 20 seconds: use a serverless or already-running SQL ' +
  'warehouse, because time spent starting the warehouse counts. Default 20.';

/** Whether a Databricks secret must be given: on create; on edit once the host or client ID changes. */
type SecretRule = 'required' | 'together' | 'optional';

const REDSHIFT_SHAPES: { value: RedshiftShape; label: string; help: string }[] = [
  { value: 'serverless', label: 'Serverless workgroup', help: 'Amazon Redshift Serverless.' },
  { value: 'provisioned', label: 'Provisioned cluster', help: 'Signed in to as a database user.' },
];

/** The fields each shape sends; choosing a shape clears the other one's. */
const SHAPE_FIELDS: Record<RedshiftShape, string[]> = {
  serverless: ['workgroup_name'],
  provisioned: ['cluster_identifier', 'db_user'],
};

function assertNever(value: never): never {
  throw new Error(`Unhandled warehouse type: ${String(value)}`);
}

const DEFAULTS: Values = {
  name: '',
  query_timeout_seconds: '300',
  max_runs_per_day: '20',
  max_bytes_per_query: '',
  account: '',
  user: '',
  role: '',
  warehouse: '',
  billing_project: '',
  location: '',
  region: '',
  role_arn: '',
  workgroup: '',
  workgroup_name: '',
  cluster_identifier: '',
  db_user: '',
  database: '',
  workspace_host: '',
  warehouse_id: '',
  client_id: '',
};

/** The time limit a new connection starts with: the API's default for its type. */
function defaultTimeLimit(type: WarehouseType | null): string {
  return type === 'databricks' ? String(DATABRICKS_MAX_QUERY_SECONDS) : DEFAULTS.query_timeout_seconds;
}

/** Where an API `field` lands in this form. */
const FIELD_ORDER = [
  'name',
  'account',
  'user',
  'role',
  'warehouse',
  'billing_project',
  'location',
  'region',
  'role_arn',
  'workgroup',
  'workgroup_name',
  'cluster_identifier',
  'db_user',
  'database',
  'service_account_json',
  'workspace_host',
  'warehouse_id',
  'client_id',
  'client_secret',
  'max_bytes_per_query',
  'query_timeout_seconds',
  'max_runs_per_day',
];

function initialValues(connection: Connection | null | undefined, type: WarehouseType | null): Values {
  if (!connection) return { ...DEFAULTS, query_timeout_seconds: defaultTimeLimit(type) };
  const values: Values = { ...DEFAULTS, ...connection.parameters };
  values.name = connection.name;
  values.query_timeout_seconds = String(connection.query_timeout_seconds);
  values.max_runs_per_day = String(connection.max_runs_per_day);
  values.max_bytes_per_query =
    connection.max_bytes_per_query !== null ? String(connection.max_bytes_per_query / 1e9) : '';
  return values;
}

function initialShape(connection?: Connection | null): RedshiftShape {
  return connection?.parameters?.cluster_identifier ? 'provisioned' : 'serverless';
}

function check(
  type: WarehouseType,
  v: Values,
  key: string,
  keyRequired: boolean,
  shape: RedshiftShape,
  secret: string,
  secretRule: SecretRule,
): FieldErrors {
  const e: FieldErrors = {};
  const put = (field: string, message: string | null) => {
    if (message) e[field] = message;
  };
  put('name', checkName(v.name));
  // The API's bound per type: a Databricks statement may run for at most 20 s.
  const maxSeconds = type === 'databricks' ? DATABRICKS_MAX_QUERY_SECONDS : 86400;
  put('query_timeout_seconds', checkInteger(v.query_timeout_seconds, 'Query time limit', 10, maxSeconds));
  put('max_runs_per_day', checkInteger(v.max_runs_per_day, 'Analyses per day', 1, 10000));
  const role = () => {
    put('region', checkPattern(v.region, AWS_REGION, 'Region', 'Use an AWS region code such as eu-west-1.'));
    put('role_arn', checkPattern(v.role_arn, ROLE_ARN, 'Role ARN', ROLE_ARN_HELP));
  };
  switch (type) {
    case 'snowflake':
      put('account', checkSnowflakeAccount(v.account));
      put('user', checkSnowflakeObject(v.user, 'User'));
      put('role', checkSnowflakeRole(v.role));
      put('warehouse', checkSnowflakeObject(v.warehouse, 'Warehouse'));
      return e;
    case 'bigquery':
      put('billing_project', checkPattern(v.billing_project, BIGQUERY_PROJECT, 'Billing project', BIGQUERY_PROJECT_HELP));
      put('location', checkPattern(v.location, BIGQUERY_LOCATION, 'Location', BIGQUERY_LOCATION_HELP));
      put('max_bytes_per_query', checkBytesPerQuery(v.max_bytes_per_query));
      if (keyRequired || key.trim()) put('service_account_json', checkServiceAccountJson(key));
      return e;
    case 'athena':
      role();
      put('workgroup', checkPattern(v.workgroup, ATHENA_WORKGROUP, 'Workgroup', 'Use letters, digits, . _ and - (up to 128).'));
      put('database', checkPattern(v.database, ATHENA_DATABASE, 'Database', 'Use lower-case letters, digits and _.'));
      put('max_bytes_per_query', checkBytesPerQuery(v.max_bytes_per_query));
      return e;
    case 'redshift':
      role();
      if (shape === 'serverless') {
        put('workgroup_name', checkPattern(v.workgroup_name, REDSHIFT_WORKGROUP, 'Workgroup', REDSHIFT_WORKGROUP_HELP));
      } else {
        put(
          'cluster_identifier',
          checkPattern(v.cluster_identifier, REDSHIFT_CLUSTER, 'Cluster identifier', REDSHIFT_CLUSTER_HELP),
        );
        put('db_user', checkPattern(v.db_user, REDSHIFT_DB_USER, 'Database user', REDSHIFT_DB_USER_HELP));
      }
      put('database', checkPattern(v.database, REDSHIFT_DATABASE, 'Database', REDSHIFT_DATABASE_HELP));
      return e;
    case 'databricks':
      put('workspace_host', checkDatabricksHost(v.workspace_host));
      put('warehouse_id', checkPattern(v.warehouse_id, DATABRICKS_WAREHOUSE_ID, 'SQL warehouse ID', DATABRICKS_WAREHOUSE_ID_HELP));
      put('client_id', checkPattern(v.client_id, DATABRICKS_CLIENT_ID, 'Client ID', DATABRICKS_CLIENT_ID_HELP));
      if (secret || secretRule === 'required') put('client_secret', checkDatabricksSecret(secret));
      else if (secretRule === 'together') put('client_secret', DATABRICKS_SAVED_TOGETHER);
      return e;
    default:
      return assertNever(type);
  }
}

function buildBody(type: WarehouseType, v: Values, key: string, shape: RedshiftShape, secret: string): ConnectionBody {
  const limits = {
    name: v.name,
    query_timeout_seconds: Number(v.query_timeout_seconds),
    max_runs_per_day: Number(v.max_runs_per_day),
  };
  const bytes = () => gigabytesToBytes(v.max_bytes_per_query) ?? 0;
  switch (type) {
    case 'snowflake': {
      const body: SnowflakeBody = {
        ...limits,
        warehouse_type: 'snowflake',
        account: v.account,
        user: v.user,
        role: v.role,
        warehouse: v.warehouse,
      };
      return body;
    }
    case 'bigquery': {
      const body: BigQueryBody = {
        ...limits,
        warehouse_type: 'bigquery',
        billing_project: v.billing_project,
        location: v.location,
        max_bytes_per_query: bytes(),
      };
      if (key) body.service_account_json = key;
      return body;
    }
    case 'athena': {
      const body: AthenaBody = {
        ...limits,
        warehouse_type: 'athena',
        region: v.region,
        role_arn: v.role_arn,
        workgroup: v.workgroup,
        database: v.database,
        max_bytes_per_query: bytes(),
      };
      return body;
    }
    case 'redshift': {
      const common = {
        ...limits,
        warehouse_type: 'redshift' as const,
        region: v.region,
        role_arn: v.role_arn,
        database: v.database,
      };
      // One shape's fields, never both, and no byte cap.
      const body: RedshiftBody =
        shape === 'serverless'
          ? { ...common, workgroup_name: v.workgroup_name }
          : { ...common, cluster_identifier: v.cluster_identifier, db_user: v.db_user };
      return body;
    }
    case 'databricks': {
      // No byte cap. An empty secret is left out, which keeps the stored one on an update.
      const body: DatabricksBody = {
        ...limits,
        warehouse_type: 'databricks',
        workspace_host: v.workspace_host,
        warehouse_id: v.warehouse_id,
        client_id: v.client_id,
      };
      if (secret) body.client_secret = secret;
      return body;
    }
    default:
      return assertNever(type);
  }
}

/** Whether the API can test this body before it is saved, and the form asks for that. */
function testsBeforeSave(body: ConnectionBody): body is UnsavedTestBody {
  return TEST_BEFORE_SAVE.has(body.warehouse_type);
}

/** The help under the Region field, per role-based type. */
function regionHelp(type: WarehouseType): string {
  return type === 'redshift'
    ? 'The AWS region of your Redshift workgroup or cluster, e.g. eu-west-1.'
    : 'The AWS region of your Athena workgroup, e.g. eu-west-1.';
}

/** What a role-based connection's role must be: what the API and every test enforce. */
const ROLE_ARN_FIELD_HELP =
  'The role Controlvar assumes in your account, under the IAM path /controlvar-warehouse/. Its trust policy must require the external ID generated when you save.';

interface TestState {
  status: 'running' | 'passed' | 'failed';
  message: string;
  /** The edit count the test ran against; any later edit makes it out of date. */
  version: number;
}

export interface ConnectionFormProps {
  mode: 'create' | 'edit';
  connectors: Connector[];
  connection?: Connection | null;
  onSaved: (saved: ConnectionCreated | Connection) => void;
  onCancel: () => void;
}

export function ConnectionForm({ mode, connectors, connection, onSaved, onCancel }: ConnectionFormProps) {
  const enabledTypes = connectors.filter((c) => c.enabled).map((c) => c.warehouse_type);
  const initialType = mode === 'edit' && connection ? connection.warehouse_type : enabledTypes[0] ?? null;
  const [type, setType] = useState<WarehouseType | null>(initialType);
  const [values, setValues] = useState<Values>(() => initialValues(connection, initialType));
  const [shape, setShape] = useState<RedshiftShape>(() => initialShape(connection));
  // The service-account key: this state, the textarea, the request body. Nothing else.
  const [serviceAccountJson, setServiceAccountJson] = useState('');
  // The Databricks client secret: this state, its password field, the request body. Nothing else.
  const [clientSecret, setClientSecret] = useState('');
  const [errors, setErrors] = useState<FieldErrors>({});
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [version, setVersion] = useState(0);
  const [test, setTest] = useState<TestState | null>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const resultRef = useRef<HTMLDivElement>(null);

  const typeEnabled = type !== null && enabledTypes.includes(type);
  const keyRequired = mode === 'create';
  // The host, client ID and secret are saved together: an edit that changes the host or the
  // client ID needs the secret again, as the API's client_secret_required says.
  const stored = connection?.parameters ?? {};
  const secretRule: SecretRule =
    mode === 'create'
      ? 'required'
      : values.workspace_host !== stored.workspace_host || values.client_id !== stored.client_id
        ? 'together'
        : 'optional';
  // TEST_BEFORE_SAVE (BigQuery, Databricks) only: a role's trust policy (Athena, Redshift) needs the
  // external ID generated on save, and a Snowflake key pair is generated on save, so those are tested after saving.
  const testable = mode === 'create' && type !== null && TEST_BEFORE_SAVE.has(type);
  // The UX rule: such a connection is saved only once a test has passed with exactly these values.
  const testRequired = mode === 'create' && type !== null && TEST_BEFORE_SAVE.has(type);
  const testCurrent = test !== null && test.version === version;
  const testPassed = testCurrent && test?.status === 'passed';
  const byteCapped = type !== null && BYTE_CAPPED.has(type);

  const edited = () => setVersion((n) => n + 1);
  const set = (field: string) => (e: React.ChangeEvent<HTMLInputElement>) => {
    const value = e.target.value;
    setValues((v) => ({ ...v, [field]: value }));
    setErrors((prev) => {
      if (!prev[field]) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
    edited();
  };

  const chooseShape = (next: RedshiftShape) => {
    const other: RedshiftShape = next === 'serverless' ? 'provisioned' : 'serverless';
    setShape(next);
    // The other shape's values are cleared, so a body can never carry both.
    setValues((v) => {
      const cleared = { ...v };
      for (const field of SHAPE_FIELDS[other]) cleared[field] = '';
      return cleared;
    });
    setErrors((prev) => {
      const next = { ...prev };
      for (const field of SHAPE_FIELDS[other]) delete next[field];
      return next;
    });
    edited();
  };

  const focusFirstError = (found: FieldErrors) => {
    const first = FIELD_ORDER.find((f) => found[f]);
    if (first) formRef.current?.querySelector<HTMLElement>(`#wh-conn-${first}`)?.focus();
  };

  const validate = (): ConnectionBody | null => {
    if (!type || !typeEnabled) {
      setSubmitError(type ? `${warehouseName(type)} isn't available on this deployment yet.` : 'Choose a warehouse.');
      return null;
    }
    if (!isKnownWarehouseType(type)) {
      setSubmitError(UNKNOWN_WAREHOUSE_TYPE);
      return null;
    }
    const found = check(type, values, serviceAccountJson, keyRequired, shape, clientSecret, secretRule);
    setErrors(found);
    if (Object.keys(found).length > 0) {
      setSubmitError(null);
      focusFirstError(found);
      return null;
    }
    return buildBody(type, values, serviceAccountJson, shape, clientSecret);
  };

  const applyServerError = (err: unknown, fallback: string) => {
    const field = errorField(err);
    const message = errorText(err, fallback);
    if (field && FIELD_ORDER.includes(field)) {
      const found = { [field]: message };
      setErrors(found);
      setSubmitError(null);
      focusFirstError(found);
    } else {
      setSubmitError(message);
    }
  };

  const runTest = async () => {
    setSubmitError(null);
    const body = validate();
    if (!body || !testsBeforeSave(body)) return;
    const at = version;
    setTest({ status: 'running', message: 'Testing the connection…', version: at });
    try {
      await warehouseService.testUnsavedConnection(body);
      const time = new Date().toISOString().slice(11, 16);
      setTest({
        status: 'passed',
        message: `Test passed at ${time} UTC: signed in to ${warehouseName(body.warehouse_type)} and ran a query that reads no table.`,
        version: at,
      });
    } catch (err) {
      setTest({ status: 'failed', message: `Test failed: ${errorText(err, 'the warehouse did not answer.')}`, version: at });
    }
    resultRef.current?.focus();
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitError(null);
    const body = validate();
    if (!body) return;
    if (testRequired && !testPassed) {
      setSubmitError('Test the connection first: it is saved once a test has passed with these values.');
      return;
    }
    setSaving(true);
    try {
      const saved =
        mode === 'create'
          ? await warehouseService.createConnection(body)
          : await warehouseService.updateConnection(connection!.id, body);
      // The key or secret has been sent; keep no copy of it.
      setServiceAccountJson('');
      setClientSecret('');
      onSaved(saved);
    } catch (err) {
      applyServerError(err, 'The connection was not saved.');
    } finally {
      setSaving(false);
    }
  };

  const chooseKeyFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    // Clear the input so the file's name is not kept either.
    e.target.value = '';
    if (!file) return;
    const text = await new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
      reader.onerror = () => resolve('');
      reader.readAsText(file);
    });
    setServiceAccountJson(text);
    setErrors((prev) => {
      const next = { ...prev };
      delete next.service_account_json;
      return next;
    });
    edited();
  };

  const worstCase = useMemo(() => {
    if (!type || !BYTE_CAPPED.has(type)) return null;
    const bytes = gigabytesToBytes(values.max_bytes_per_query);
    const runs = Number(values.max_runs_per_day);
    if (bytes === null || !Number.isInteger(runs) || runs < 1) return null;
    return formatBytes(bytes * runs * 11);
  }, [type, values.max_bytes_per_query, values.max_runs_per_day]);

  const input = (field: string, label: string, help?: React.ReactNode, props: React.InputHTMLAttributes<HTMLInputElement> = {}) => (
    <Field id={`wh-conn-${field}`} label={label} help={help} error={errors[field]} required>
      {(aria) => (
        <input
          {...aria}
          type="text"
          value={values[field] ?? ''}
          onChange={set(field)}
          autoComplete="off"
          spellCheck={false}
          className={INPUT_CLASS}
          {...props}
        />
      )}
    </Field>
  );

  return (
    <form ref={formRef} onSubmit={submit} noValidate className="space-y-6" data-testid="warehouse-connection-form">
      {mode === 'create' ? (
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium text-slate-800">Warehouse</legend>
          {connectors.map((c) => {
            const id = `wh-conn-type-${c.warehouse_type}`;
            return (
              <div key={c.warehouse_type} className="flex items-center gap-2">
                <input
                  id={id}
                  type="radio"
                  name="warehouse_type"
                  value={c.warehouse_type}
                  checked={type === c.warehouse_type}
                  disabled={!c.enabled}
                  aria-describedby={c.enabled ? undefined : `${id}-status`}
                  onChange={() => {
                    setType(c.warehouse_type);
                    // A time limit left at the old type's default becomes the new type's default.
                    setValues((v) =>
                      v.query_timeout_seconds === defaultTimeLimit(type)
                        ? { ...v, query_timeout_seconds: defaultTimeLimit(c.warehouse_type) }
                        : v,
                    );
                    setErrors({});
                    setTest(null);
                    edited();
                  }}
                />
                <label htmlFor={id} className={`text-sm ${c.enabled ? 'text-slate-900' : 'text-slate-600'}`}>
                  {c.name}
                </label>
                {!c.enabled && (
                  <span id={`${id}-status`} className="text-xs text-slate-600">
                    Not yet available
                  </span>
                )}
              </div>
            );
          })}
        </fieldset>
      ) : (
        <p className="text-sm text-slate-700">
          Warehouse: <strong>{type ? warehouseName(type) : ''}</strong> (a connection&apos;s warehouse can&apos;t be changed)
        </p>
      )}

      {type && (
        <>
          {input('name', 'Name', 'Shown wherever the connection is used, e.g. Prod analytics.')}

          {type === 'snowflake' && (
            <>
              {input('account', 'Account', 'The organisation-account identifier, e.g. MYORG-MYACCOUNT (Snowsight › Admin › Accounts).')}
              {input('user', 'User', 'A user made for this connection, e.g. CONTROLVAR_SVC.')}
              {input('role', 'Role', 'A role with read-only grants. It is always sent, so the user’s default role does not matter.')}
              {input('warehouse', 'Warehouse', 'The virtual warehouse queries run on, e.g. ANALYTICS_XS.')}
            </>
          )}

          {type === 'bigquery' && (
            <>
              {input('billing_project', 'Billing project', 'Query jobs run and are billed in this project.')}
              {input('location', 'Location', 'Where your datasets are: US, EU or a region such as europe-west2.')}
              <Field
                id="wh-conn-service_account_json"
                label={mode === 'create' ? 'Service-account key (JSON)' : 'Replace the service-account key (JSON)'}
                required={mode === 'create'}
                error={errors.service_account_json}
                help={
                  mode === 'create'
                    ? 'Paste the JSON key file, or choose it below. It is stored encrypted and never shown again.'
                    : 'Leave empty to keep the stored key. A new key replaces it when you save; it is never shown again.'
                }
              >
                {(aria) => (
                  <textarea
                    {...aria}
                    data-testid="wh-conn-service-account-json"
                    value={serviceAccountJson}
                    onChange={(e) => {
                      setServiceAccountJson(e.target.value);
                      setErrors((prev) => {
                        const next = { ...prev };
                        delete next.service_account_json;
                        return next;
                      });
                      edited();
                    }}
                    rows={6}
                    autoComplete="off"
                    spellCheck={false}
                    className={`${INPUT_CLASS} font-mono text-xs`}
                  />
                )}
              </Field>
              <div>
                <label htmlFor="wh-conn-key-file" className="block text-sm font-medium text-slate-800">
                  Or choose the key file
                </label>
                <input
                  id="wh-conn-key-file"
                  type="file"
                  accept="application/json,.json"
                  onChange={chooseKeyFile}
                  className="mt-1 text-sm text-slate-700"
                />
              </div>
            </>
          )}

          {(type === 'athena' || type === 'redshift') && (
            <>
              {input('region', 'Region', regionHelp(type))}
              {input('role_arn', 'Role ARN', ROLE_ARN_FIELD_HELP)}
            </>
          )}

          {type === 'athena' && (
            <>
              {input('workgroup', 'Workgroup', 'A workgroup that enforces its settings, with a per-query data limit and a results location.')}
              {input('database', 'Database', 'The Glue database your tables are in.')}
            </>
          )}

          {type === 'redshift' && (
            <>
              <fieldset className="space-y-2" data-testid="wh-conn-redshift-shape">
                <legend className="text-sm font-medium text-slate-800">Redshift deployment</legend>
                {REDSHIFT_SHAPES.map((s) => {
                  const id = `wh-conn-shape-${s.value}`;
                  return (
                    <div key={s.value} className="flex items-center gap-2">
                      <input
                        id={id}
                        type="radio"
                        name="redshift_shape"
                        value={s.value}
                        checked={shape === s.value}
                        aria-describedby={`${id}-help`}
                        onChange={() => chooseShape(s.value)}
                      />
                      <label htmlFor={id} className="text-sm text-slate-900">
                        {s.label}
                      </label>
                      <span id={`${id}-help`} className="text-xs text-slate-600">
                        {s.help}
                      </span>
                    </div>
                  );
                })}
              </fieldset>
              {shape === 'serverless'
                ? input('workgroup_name', 'Workgroup', 'The Redshift Serverless workgroup queries run on.')
                : (
                  <>
                    {input('cluster_identifier', 'Cluster identifier', 'The provisioned cluster queries run on.')}
                    {input('db_user', 'Database user', 'The database user Controlvar signs in to the cluster as, with read-only grants.')}
                  </>
                )}
              {input('database', 'Database', 'The database your tables are in.')}
            </>
          )}

          {type === 'databricks' && (
            <>
              {input(
                'workspace_host',
                'Workspace host',
                'The Server hostname on the SQL warehouse’s Connection details tab. Only workspaces hosted on AWS can be connected: the host ends in .cloud.databricks.com.',
              )}
              {input('warehouse_id', 'SQL warehouse ID', 'The ID of the SQL warehouse queries run on.')}
              {input('client_id', 'Client ID', 'The Application ID of the service principal Controlvar signs in as.')}
              <Field
                id="wh-conn-client_secret"
                label={mode === 'create' ? 'Client secret' : 'Replace the client secret'}
                required={mode === 'create'}
                error={errors.client_secret}
                help={
                  mode === 'create'
                    ? 'An OAuth secret generated for that service principal. It is stored encrypted and never shown again.'
                    : 'Leave empty to keep the stored secret. The host, client ID and secret are saved together, so changing the host or client ID needs the secret too. It is never shown again.'
                }
              >
                {(aria) => (
                  <input
                    {...aria}
                    type="password"
                    data-testid="wh-conn-client-secret"
                    value={clientSecret}
                    onChange={(e) => {
                      setClientSecret(e.target.value);
                      setErrors((prev) => {
                        if (!prev.client_secret) return prev;
                        const next = { ...prev };
                        delete next.client_secret;
                        return next;
                      });
                      edited();
                    }}
                    autoComplete="new-password"
                    spellCheck={false}
                    className={INPUT_CLASS}
                  />
                )}
              </Field>
            </>
          )}

          <fieldset className="space-y-4 rounded-md border border-slate-200 p-4">
            <legend className="px-1 text-sm font-medium text-slate-800">Limits</legend>
            {byteCapped &&
              input(
                'max_bytes_per_query',
                'Most data a query may read (GB)',
                type === 'bigquery'
                  ? 'BigQuery refuses a query that would read more, before it runs or bills.'
                  : 'Must be at least your workgroup’s per-query data limit; runs are refused otherwise.',
                { inputMode: 'decimal' },
              )}
            {input(
              'query_timeout_seconds',
              'Query time limit (seconds)',
              type === 'databricks' ? DATABRICKS_TIME_LIMIT_HELP : 'The warehouse stops a query that runs longer. Default 300.',
              { inputMode: 'numeric' },
            )}
            {input(
              'max_runs_per_day',
              'Analyses per day',
              <>
                Analyses and previews on this connection per day (UTC). Default 20.
                {worstCase && <> At most {worstCase} read per day.</>}
              </>,
              { inputMode: 'numeric' },
            )}
          </fieldset>

          {mode === 'create' && type === 'snowflake' && (
            <p className="text-sm text-slate-700">
              Saving generates a key pair. You then register its public key on the Snowflake user and test the
              connection. There is no password.
            </p>
          )}
          {mode === 'create' && (type === 'athena' || type === 'redshift') && (
            <p className="text-sm text-slate-700">
              Saving generates the external ID your role&apos;s trust policy must require; test the connection after
              saving.
            </p>
          )}

          {testable && (
            <div className="space-y-2">
              <button
                type="button"
                onClick={runTest}
                disabled={test?.status === 'running'}
                aria-describedby={type === 'databricks' ? 'wh-conn-test-cost' : undefined}
                className={BUTTON_SECONDARY}
              >
                Test connection
              </button>
              {type === 'databricks' && (
                <p id="wh-conn-test-cost" className="text-xs text-slate-600">
                  {DATABRICKS_TEST_COST_NOTE}
                </p>
              )}
              <div
                ref={resultRef}
                tabIndex={-1}
                aria-live="polite"
                data-testid="wh-conn-test-result"
                className="text-sm focus:outline-none"
              >
                {test && (
                  <p className={test.status === 'failed' ? 'text-red-800' : 'text-slate-800'}>
                    {test.status === 'passed' ? 'Passed. ' : test.status === 'failed' ? 'Failed. ' : ''}
                    {test.message}
                    {!testCurrent && test.status !== 'running' && <strong> Out of date: test again.</strong>}
                  </p>
                )}
              </div>
            </div>
          )}

          {submitError && <ActionError message={submitError} />}

          <div className="flex gap-3">
            <button
              type="submit"
              disabled={saving || !typeEnabled}
              aria-describedby={testRequired && !testPassed ? 'wh-conn-save-note' : undefined}
              className={BUTTON_PRIMARY}
            >
              {saving ? 'Saving…' : mode === 'create' ? 'Save connection' : 'Save changes'}
            </button>
            <button type="button" onClick={onCancel} className={BUTTON_SECONDARY}>
              Cancel
            </button>
          </div>
          {testRequired && !testPassed && (
            <p id="wh-conn-save-note" className="text-xs text-slate-600">
              A {warehouseName(type)} connection is saved once a test has passed with exactly these values.
            </p>
          )}
        </>
      )}
    </form>
  );
}

export default ConnectionForm;
