import React from 'react';
import type { Experiment } from '@/types/experiments';
import { RulesSummary } from '@/components/experiments/RulesSummary';
import { OUTSIDE_BUILDER_NOTE } from '@/components/experiments/TargetingSection';
import { isEditableTargeting, isNoRules } from '@/utils/experimentTargeting';
import {
  changeCount,
  joinWords,
  pageChangesText,
  pageHosts,
  readChanges,
  readEditorUrl,
  readPages,
  splitWords,
} from '@/components/experiments/visualDraft';
import { OffSiteWarnings } from '@/components/experiments/OffSiteWarnings';

/** The confirm's words (#1545). */
export const START_CONFIRM_COPY = {
  everyone: 'Everyone is eligible.',
  whoCanJoin: 'Who can join:',
  split: 'Split:',
  success: 'Success:',
  start: 'Start',
} as const;

/** "Start 'Homepage headline'? From now, visitors who match see these changes on shop.example.com:" */
export function startQuestion(experiment: Experiment): string {
  const hosts = joinWords(pageHosts(readPages(experiment) ?? []));
  const where = hosts ? ` on ${hosts}` : '';
  return `Start '${experiment.name}'? From now, visitors who match see these changes${where}:`;
}

/** "Control 50%, Variant B 50%" (`splitWords`, which the visual editor's Start step uses too). */
export function splitText(experiment: Experiment): string {
  return splitWords(experiment.variants);
}

/** The metric the results lead with: the primary one, else the first; none, null. */
export function successMetricName(experiment: Experiment): string | null {
  const metric = experiment.metrics.find((m) => m.is_primary) ?? experiment.metrics[0];
  return metric ? metric.name : null;
}

interface VisualStartConfirmProps {
  experiment: Experiment;
  /** The id the question paragraph carries, read as the panel's description. */
  questionId: string;
}

/**
 * What a visual experiment's Start confirm says (#1545), built from the one
 * experiment the page shows, the same object whose `design_etag` Start then
 * sends: where the changes will show, each variant's page changes, who can
 * join, the split and what counts as success. Every value is text.
 */
export function VisualStartConfirm({ experiment, questionId }: VisualStartConfirmProps) {
  const rules = experiment.targeting_rules;
  const success = successMetricName(experiment);
  return (
    <div className="text-sm text-amber-900 space-y-2" data-testid="visual-start-confirm">
      <p id={questionId} className="font-medium" data-testid="visual-start-question">
        {startQuestion(experiment)}
      </p>
      <ul className="list-disc pl-5" data-testid="visual-start-variants">
        {experiment.variants
          .filter((v) => !v.is_control)
          .map((v) => (
            <li key={v.id} data-testid="visual-start-variant">
              {v.name}: {pageChangesText(changeCount(v))}
            </li>
          ))}
      </ul>
      <OffSiteWarnings
        variants={experiment.variants.filter((v) => !v.is_control).map((v) => ({ name: v.name, changes: readChanges(v) ?? [] }))}
        pages={readPages(experiment) ?? []}
        editorUrl={readEditorUrl(experiment)}
      />
      <div data-testid="visual-start-who">
        {isNoRules(rules) ? (
          <p>
            {START_CONFIRM_COPY.whoCanJoin} {START_CONFIRM_COPY.everyone}
          </p>
        ) : isEditableTargeting(rules) ? (
          <>
            <p>{START_CONFIRM_COPY.whoCanJoin}</p>
            <RulesSummary value={rules as Record<string, unknown>} />
          </>
        ) : (
          <p>
            {START_CONFIRM_COPY.whoCanJoin} {OUTSIDE_BUILDER_NOTE}
          </p>
        )}
      </div>
      <p data-testid="visual-start-split">
        {START_CONFIRM_COPY.split} {splitText(experiment)}
      </p>
      {success !== null && (
        <p data-testid="visual-start-success">
          {START_CONFIRM_COPY.success} {success}
        </p>
      )}
    </div>
  );
}
