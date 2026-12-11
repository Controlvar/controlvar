# Moving Flags In and Out (beta)

To move flags and segments into an installation, follow the four steps below in order: get a
flag document, dry run it, read what the dry run lists, then apply it. What may change in a beta
route is in [API stability](../api/stability.md).

## 1. Get a flag document

Take the one way that fits where your flags are now:

- From another Controlvar installation, download the document there with
  [GET /api/v1/export/flags](../api/data-export.md#get-apiv1exportflags-beta). If the download is
  refused, read [When it answers 409](../api/data-export.md#when-it-answers-409).
- From LaunchDarkly or Unleash, convert their data on your own machine, as
  [Converting from LaunchDarkly](../api/data-export.md#converting-from-launchdarkly-beta) or
  [Converting from Unleash](../api/data-export.md#converting-from-unleash-beta) says.
- From another tool, write the document yourself, as
  [What the document holds](../api/data-export.md#what-the-document-holds) lays it out.

## 2. Dry run

Send the file as it is, with `--data-binary @controlvar-flags.json`, to
[POST /api/v1/feature-flags/import](../api/data-export.md#post-apiv1feature-flagsimport-beta)
with `mode=dry_run`. Add `replace_existing=true` only if you mean to replace flags and segments
that are already here, and then add it to the apply too.

## 3. Read the rows and the warnings

Before you apply, read each row's action, reasons and warnings, and the document's warnings:

- the actions, in
  [POST /api/v1/feature-flags/import](../api/data-export.md#post-apiv1feature-flagsimport-beta);
- the reasons, in [When it answers 409 or 422](../api/data-export.md#when-it-answers-409-or-422)
  and in the export's [When it answers 409](../api/data-export.md#when-it-answers-409);
- the warnings, in [Warnings](../api/data-export.md#warnings).

For a converted file, also read the converter's notes and its "Not converted" table, in
[Converting from LaunchDarkly](../api/data-export.md#converting-from-launchdarkly-beta) or
[Converting from Unleash](../api/data-export.md#converting-from-unleash-beta).

## 4. Apply

Send the same file, with the same parameters, with `mode=apply` in place of `mode=dry_run`. What
the apply records is in [What it records](../api/data-export.md#what-it-records).

## When an environment requires approval

Before you apply where an environment requires approval, read
[Approvals](environments.md#approvals-beta) and the import's reasons in
[When it answers 409 or 422](../api/data-export.md#when-it-answers-409-or-422).

## What is not moved

For what a flag document does not carry, read the "Not in it" item of
[What the document holds](../api/data-export.md#what-the-document-holds). For what a converter
leaves out, read its "Not converted" table in
[Converting from LaunchDarkly](../api/data-export.md#converting-from-launchdarkly-beta) or
[Converting from Unleash](../api/data-export.md#converting-from-unleash-beta). For the limits on
moving flags, read the "Feature flags" table of [Limitations](../getting-started/limitations.md).

## Before you share the file

Before you share a flag document, or keep an old one, read
[What the document holds](../api/data-export.md#what-the-document-holds) and "What is not
deleted" in [Erase an app user's data](../api/erase-user-data.md). Do not send your LaunchDarkly
SDK key or your Unleash backend token to Controlvar.
