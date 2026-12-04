import React, { useState } from 'react';
import {
  AttributeSuggestion,
  TargetingCondition,
  OperatorType,
  COMMON_ATTRIBUTES,
  OPERATOR_LABELS,
  OPERATORS_BY_TYPE,
  SEGMENT_ATTRIBUTE,
  WEBSITE_OPERATOR_WORDS,
  isSegmentOperator,
} from '@/types/targeting';
import { getAttributeType, getOperatorsForAttribute, OperatorOptions } from '@/utils/targeting';
import { SegmentPicker } from './SegmentPicker';

interface ConditionRowProps {
  condition: TargetingCondition;
  onChange: (updated: TargetingCondition) => void;
  onRemove: () => void;
  readOnly?: boolean;
  /**
   * Where this condition is, for the accessible names of its controls
   * ("Group 1, condition 2 attribute"). Labels only; it changes no behaviour.
   */
  label?: string;
  /** Which operators the dropdown offers; see `OperatorOptions`. */
  operatorOptions?: OperatorOptions;
  /**
   * The attributes suggested (default `COMMON_ATTRIBUTES`). One with closed
   * `values` takes its value as a choice, never typed.
   */
  suggestions?: AttributeSuggestion[];
  /**
   * The visual editor's form (#1545): the attribute is chosen from the
   * suggestions by name, or is a saved segment, or is a name the site sends,
   * typed; "equals" reads "is".
   */
  chooseAttribute?: boolean;
}

const NO_VALUE_OPERATORS: OperatorType[] = ['is_null', 'is_not_null'];
const MULTI_VALUE_OPERATORS: OperatorType[] = ['in', 'not_in'];

/** The words of the chosen-attribute form (#1545). */
export const CHOOSE_ATTRIBUTE_COPY = {
  choose: 'Choose a detail',
  segment: 'Saved segment',
  custom: 'Sent by your site',
  customName: 'name your site sends',
  chooseValue: 'Choose a value',
} as const;

/** The chosen-attribute select's value for "a name the site sends". */
const CUSTOM_CHOICE = ':custom';

/** A list value as the items it holds: a list as it is, a comma-separated text split. */
function valueItems(value: TargetingCondition['value']): string[] {
  if (Array.isArray(value)) return value.map(String);
  if (value === null || value === undefined || value === '') return [];
  return String(value)
    .split(',')
    .map((item) => item.trim())
    .filter((item) => item !== '');
}

export function ConditionRow({
  condition,
  onChange,
  onRemove,
  readOnly = false,
  label = 'Condition',
  operatorOptions,
  suggestions = COMMON_ATTRIBUTES,
  chooseAttribute = false,
}: ConditionRowProps) {
  const known = suggestions.some((attr) => attr.value === condition.attribute);
  // The operator, not the attribute, decides what kind of row this is: a
  // context attribute called `segment` compared with `equals` is a text row.
  const isSegmentRow = isSegmentOperator(condition.operator);
  const [customChosen, setCustomChosen] = useState(false);
  const custom = chooseAttribute && !isSegmentRow && !known && (customChosen || condition.attribute !== '');
  const choice = isSegmentRow ? SEGMENT_ATTRIBUTE : known ? condition.attribute : custom ? CUSTOM_CHOICE : '';
  const offered = getOperatorsForAttribute(condition.attribute, operatorOptions);
  // In the chosen form a saved segment offers only the segment operators.
  const availableOperators =
    chooseAttribute && choice === SEGMENT_ATTRIBUTE ? offered.filter((op) => isSegmentOperator(op)) : offered;
  const showValueInput = !isSegmentRow && !NO_VALUE_OPERATORS.includes(condition.operator);
  const isMultiValue = MULTI_VALUE_OPERATORS.includes(condition.operator);
  const segmentsOffered = operatorOptions?.allowSegments !== false;
  const closedValues = suggestions.find((attr) => attr.value === condition.attribute)?.values;

  const changeAttribute = (newAttribute: string) => {
    const newOperators = getOperatorsForAttribute(newAttribute, operatorOptions);
    // Keep the current operator if the new attribute offers it; otherwise
    // reset to the first available. An attribute typed as a version
    // (`app_version`) keeps only a version operator: it also offers the text
    // ones, for rules saved before #1775, but starts on its first typed
    // operator, `semver_eq`, as `app.version` did.
    const versionAttribute = getAttributeType(newAttribute) === 'semver';
    const keep =
      newOperators.includes(condition.operator) &&
      (!versionAttribute || OPERATORS_BY_TYPE['semver'].includes(condition.operator));
    const newOperator = keep ? condition.operator : newOperators[0];
    // A segment id is not a text value, and text is not a segment id.
    const kindChanged = isSegmentOperator(newOperator) !== isSegmentOperator(condition.operator);
    let value = kindChanged ? '' : condition.value;
    // A value outside a closed set is not one of its choices.
    const closed = suggestions.find((attr) => attr.value === newAttribute)?.values;
    if (closed && !kindChanged) {
      const allowed = valueItems(value).filter((item) => closed.some((choice) => choice.value === item));
      value = MULTI_VALUE_OPERATORS.includes(newOperator) ? allowed : (allowed[0] ?? '');
    }
    onChange({
      ...condition,
      attribute: newAttribute,
      operator: newOperator,
      value,
    });
  };

  const handleAttributeChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    changeAttribute(e.target.value);
  };

  const handleChoiceChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const chosen = e.target.value;
    setCustomChosen(chosen === CUSTOM_CHOICE);
    if (chosen === SEGMENT_ATTRIBUTE) {
      onChange({ ...condition, attribute: SEGMENT_ATTRIBUTE, operator: 'in_segment', value: '' });
      return;
    }
    changeAttribute(chosen === CUSTOM_CHOICE ? '' : chosen);
  };

  const handleOperatorChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const newOperator = e.target.value as OperatorType;
    const kindChanged = isSegmentOperator(newOperator) !== isSegmentOperator(condition.operator);
    let newValue = NO_VALUE_OPERATORS.includes(newOperator) ? null : kindChanged ? '' : condition.value;
    if (closedValues && !kindChanged && newValue !== null) {
      // A closed set's value is one choice, or a list of them for "is one of".
      const items = valueItems(newValue);
      newValue = MULTI_VALUE_OPERATORS.includes(newOperator) ? items : (items[0] ?? '');
    }
    onChange({ ...condition, operator: newOperator, value: newValue });
  };

  const handleValueChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onChange({ ...condition, value: e.target.value });
  };

  const toggleValue = (item: string, on: boolean) => {
    const items = valueItems(condition.value).filter((existing) => existing !== item);
    const next = on ? [...items, item] : items;
    // In the closed set's order, so the same choices always save the same list.
    const order = (closedValues ?? []).map((choice) => choice.value);
    onChange({ ...condition, value: next.sort((a, b) => order.indexOf(a) - order.indexOf(b)) });
  };

  const operatorLabel = (op: OperatorType): string =>
    (chooseAttribute ? WEBSITE_OPERATOR_WORDS[op] : undefined) ?? OPERATOR_LABELS[op];

  const datalistId = `attr-suggestions-${condition.id}`;
  const inputClass =
    'flex-1 min-w-[7rem] rounded border border-slate-300 px-2 py-1 text-sm focus:outline-none focus:ring-1 focus:ring-blue-600 disabled:bg-slate-100 disabled:text-slate-500';
  const selectClass =
    'max-w-full rounded border border-slate-300 px-2 py-1 text-sm focus:outline-none focus:ring-1 focus:ring-blue-600 disabled:bg-slate-100 disabled:text-slate-500';

  return (
    <div
      className="flex flex-wrap gap-2 items-center p-2 rounded border border-slate-200 [&>[data-testid=segment-picker]]:min-w-[10rem]"
      data-testid="condition-row"
    >
      {chooseAttribute ? (
        <>
          {/* The attribute, chosen by name */}
          <select
            data-testid="condition-detail"
            aria-label={`${label} detail`}
            value={choice}
            onChange={handleChoiceChange}
            disabled={readOnly}
            className={selectClass}
          >
            <option value="">{CHOOSE_ATTRIBUTE_COPY.choose}</option>
            {suggestions.map((attr) => (
              <option key={attr.value} value={attr.value}>
                {attr.label}
              </option>
            ))}
            {segmentsOffered && <option value={SEGMENT_ATTRIBUTE}>{CHOOSE_ATTRIBUTE_COPY.segment}</option>}
            <option value={CUSTOM_CHOICE}>{CHOOSE_ATTRIBUTE_COPY.custom}</option>
          </select>
          {choice === CUSTOM_CHOICE && (
            <input
              data-testid="condition-attribute"
              aria-label={`${label} ${CHOOSE_ATTRIBUTE_COPY.customName}`}
              type="text"
              value={condition.attribute}
              onChange={handleAttributeChange}
              disabled={readOnly}
              className={inputClass}
            />
          )}
        </>
      ) : (
        <>
          {/* Attribute input with datalist */}
          <input
            data-testid="condition-attribute"
            aria-label={`${label} attribute`}
            type="text"
            list={datalistId}
            value={condition.attribute}
            onChange={handleAttributeChange}
            disabled={readOnly}
            placeholder="attribute"
            className={inputClass}
          />
          <datalist id={datalistId}>
            {suggestions.map((attr) => (
              <option key={attr.value} value={attr.value}>
                {attr.label}
              </option>
            ))}
            {segmentsOffered && <option value={SEGMENT_ATTRIBUTE}>Segment</option>}
          </datalist>
        </>
      )}

      {/* Operator dropdown */}
      <select
        data-testid="condition-operator"
        aria-label={`${label} operator`}
        value={condition.operator}
        onChange={handleOperatorChange}
        disabled={readOnly}
        className={selectClass}
      >
        {availableOperators.map((op) => (
          <option key={op} value={op}>
            {operatorLabel(op)}
          </option>
        ))}
      </select>

      {/* A segment condition's value is a segment, chosen from a list */}
      {isSegmentRow && (
        <SegmentPicker
          label={label}
          value={typeof condition.value === 'string' ? condition.value : ''}
          onChange={(segmentId) => onChange({ ...condition, value: segmentId })}
          readOnly={readOnly}
        />
      )}

      {/* A closed set's value is chosen, never typed: one, or several for "is one of" */}
      {showValueInput && closedValues && !isMultiValue && (
        <select
          data-testid="condition-value"
          aria-label={`${label} value`}
          value={valueItems(condition.value)[0] ?? ''}
          onChange={(e) => onChange({ ...condition, value: e.target.value })}
          disabled={readOnly}
          className={selectClass}
        >
          <option value="">{CHOOSE_ATTRIBUTE_COPY.chooseValue}</option>
          {closedValues.map((choice) => (
            <option key={choice.value} value={choice.value}>
              {choice.label}
            </option>
          ))}
        </select>
      )}
      {showValueInput && closedValues && isMultiValue && (
        <fieldset data-testid="condition-values" className="flex flex-wrap gap-2 text-sm">
          <legend className="sr-only">{`${label} values`}</legend>
          {closedValues.map((choice) => (
            <label key={choice.value} className="flex items-center gap-1">
              <input
                type="checkbox"
                checked={valueItems(condition.value).includes(choice.value)}
                onChange={(e) => toggleValue(choice.value, e.target.checked)}
                disabled={readOnly}
              />
              {choice.label}
            </label>
          ))}
        </fieldset>
      )}

      {/* Value input (hidden for is_null / is_not_null and segment rows) */}
      {showValueInput && !closedValues && (
        <input
          data-testid="condition-value"
          aria-label={`${label} value`}
          type="text"
          value={condition.value === null || condition.value === undefined ? '' : String(condition.value)}
          onChange={handleValueChange}
          disabled={readOnly}
          placeholder={isMultiValue ? 'value1, value2' : 'value'}
          className={inputClass}
        />
      )}

      {/* Remove button */}
      {!readOnly && (
        <button
          data-testid="condition-remove"
          type="button"
          onClick={onRemove}
          className="flex-shrink-0 w-6 h-6 flex items-center justify-center rounded text-red-700 hover:bg-red-50 hover:text-red-800 transition-colors"
          aria-label="Remove condition"
        >
          &times;
        </button>
      )}
    </div>
  );
}
