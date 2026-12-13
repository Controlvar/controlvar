# Data Retention (beta)

`EVENT_AND_ASSIGNMENT_RETENTION_DAYS` deletes the assignments and events of
experiments that ended long enough ago. It is off by default. What it deletes
cannot be restored without a backup.

## What is deleted

With the setting at N days, every assignment and event of an experiment that has
been completed or archived, with no change, for more than N days is deleted,
whenever it was sent or dated. Exactly: the experiment is `COMPLETED` or
`ARCHIVED` and its `updated_at` is before 00:00 UTC today minus N + 1 days. Its
assignments go first, then its events. The experiment, its variants and its
metrics are kept.

An event sent later with a deleted experiment's key is stored, and the next run
deletes it. Whatever moves an ended experiment's `updated_at` starts its N days
again.

## What is kept

- Events that name no experiment, flag-only events among them.
- Every row of a draft, active or paused experiment, whatever its age. Complete
  the experiments you have finished with, or their rows are never deleted.
- Everything, while a measurable global holdout is active or ended at or after
  the cut-off: nothing is deleted then. A holdout that was active before the
  release that records who a holdout covers is not measurable (its results answer
  `activated_before_measurement`) and holds nothing. An always-on measurable
  holdout means nothing is ever deleted.
- An ended experiment's rows, while CUPED in an experiment that is not due itself
  could read its events as history.
- Every other table: flag evaluations (`raw_metrics`), error reports, LLM
  evaluations, event ids, links between user ids, holdout membership, segment
  members, flag overrides and the audit log. To remove one
  person's rows, see [Erase one app user's data](../api/erase-user-data.md).

## Before you turn it on

Save the results you need first, with
`GET /api/v1/export/reports/experiments/{experiment_id}`.

Then list what is due. This is the query for N = 365 (366 is N + 1) in the
default `experimentation` schema; on Docker Compose,
`docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'`
opens a prompt on the bundled database.

```sql
SELECT e.key, e.status, e.updated_at::date AS last_changed,
  (SELECT count(*) FROM experimentation.assignments a WHERE a.experiment_id = e.id) AS assignments,
  (SELECT count(*) FROM experimentation.events v WHERE v.experiment_id = e.id) AS events
FROM experimentation.experiments e
WHERE e.status IN ('COMPLETED', 'ARCHIVED')
  AND e.updated_at < (now() AT TIME ZONE 'UTC')::date - 366
ORDER BY e.updated_at;
```

It ignores the holds, so it can list more than a run deletes, never less.

## Turn it on

| Install | How |
|---|---|
| Docker Compose | `EVENT_AND_ASSIGNMENT_RETENTION_DAYS=365` in `.env`, then `docker compose up -d` |
| Helm | `api.extraEnv`, with the value as a string, `"365"` |
| AWS CDK app and installer | Not passed |

Unset, empty or `0` is off. A whole number of days from 90 to 3650 is on. Any
other value stops the API starting, and the start-up check prints, for example:
`EVENT_AND_ASSIGNMENT_RETENTION_DAYS=' 90 ' is not accepted. Write a whole number of days from 90 to 3650, in digits 0-9, or leave it empty (or 0) to delete nothing by age. What it deletes cannot be restored without a backup.`

Each API process logs one line when it starts, beginning `Data retention is on`
or `Data retention is off`. A misspelt name reads as off.

## When it runs

The metrics scheduler runs it every 15 minutes, after its aggregation, in the
API process that holds the scheduler's lock. Nothing is deleted in a process's
first hour. Once in that hour it logs how many ended experiments are due and
when deleting can start, for example
`Data retention: 3 ended experiments are due; nothing is deleted before 13:05 UTC`.
Unset the value in that hour to delete nothing.

A run stops after 10 seconds, or when the API is shutting down, and the next one
goes on. After a run that deletes all it may, the next starts after 00:00 UTC.
A run that fails counts as a failed item in the metrics scheduler's run.

A lower value deletes more at the next run. Raising it, `0` or unsetting it
brings nothing back.

## Results afterwards

- A large experiment's rows go over several runs, assignments first; between
  runs its results can show part of its numbers.
- Once all its rows are gone, the experiment's results show no users and
  recommend `INCONCLUSIVE`, saying that no assignments are stored for it: none
  were made, or they have been deleted. A run does not clear cached results, so
  for up to 24 hours they can show the numbers from before it;
  `POST /api/v1/results/{experiment_id}/invalidate-cache` clears them at once.
- `GET /api/v1/tracking/assignments/{user_id}?active_only=false` no longer lists
  it.
- An ended measurable global holdout activated before a run's cut-off answers
  `deleted_by_age`, with no groups and no difference. Its results read the runs'
  start entries in the audit log on every request, so this stays after the
  setting is unset. Removing those entries lifts it.
- A holdout activated after a run measures only the rows that are left.

## The record

Each run that deletes writes two audit entries by `system:data-retention`, with
the run's id as `entity_id`: `retention_delete_started` before anything is
deleted, and `retention_deleted` when it ends, with the counts. Neither holds a
user id or an experiment's key. A start with no finish: some rows may be gone, or
none. See [Audit Logging](../api/audit-logging.md#action-types).
