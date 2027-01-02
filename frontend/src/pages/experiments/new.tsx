import React, { useEffect, useReducer, useRef, useState } from 'react';
import { useRouter } from 'next/router';
import Link from 'next/link';
import { ExperimentsService } from '@/services/experiments';
import { PageTitle } from '@/components/PageTitle';
import { AdvancedForm } from '@/components/experiments/new/AdvancedForm';
import { metricFieldTestId } from '@/components/experiments/new/MetricsEditor';
import { Wizard, NEW_EXPERIMENT_PATH } from '@/components/experiments/new/Wizard';
import { navigateHard, useLeaveGuard } from '@/components/experiments/new/leaveGuard';
import {
  balanceSplitProblem,
  bayesianConfigProblem,
  buildCreatePayload,
  buildVisualCreatePayload,
  checkTargeting,
  configurationProblems,
  createInitialFormState,
  banditMetricProblem,
  activationEventProblem,
  decisionCriteriaOf,
  decisionCriteriaProblem,
  experimentFormReducer,
  metricFieldProblem,
  sequentialConfigProblem,
  splitUrlProblem,
  validateForm,
  varianceReductionOf,
  varianceReductionProblem,
  visualStepProblem,
} from '@/components/experiments/new/formState';
import { leaveEditorNotice, sendToEditor } from '@/components/experiments/OpenVisualEditor';
import { openEmptyWindow } from '@/utils/newWindow';
import { focusVarianceReductionField } from '@/components/experiments/new/AnalysisSettingsFields';
import { focusActivationField } from '@/components/experiments/new/ActivationEventField';
import { ACTIVATION_NOT_SAVED_CREATE } from '@/utils/activationEvent';
import { focusDecisionCriteriaField } from '@/components/experiments/new/DecisionCriteriaFields';
import { sameCriteria } from '@/components/experiments/decisionCriteria';
import { carriesFunnels, FUNNEL_NOT_SAVED_CREATE } from '@/utils/funnel';
import { leaveCriteriaNotice } from '@/components/experiments/ExperimentDecisionCriteriaSection';
import { createVarianceReductionProblem } from '@/components/experiments/varianceReduction';
import { useModule } from '@/contexts/ModulesContext';
import { MODULES } from '@/services/modules';
import { useOptionalAuth } from '@/contexts/AuthContext';
import { useEffectivePermissions } from '@/contexts/EffectivePermissionsContext';
import { useDemoMode } from '@/contexts/AuthConfigContext';
import { ForbiddenView } from '@/components/RequireAuth';
import { DemoNote } from '@/components/DemoNote';
import { DEMO_EXPERIMENTS_ACTION } from '@/utils/demoMode';
import { canChangeExperiment, canCreateExperiment } from '@/utils/experimentPermissions';
import {
  CreateError,
  CreateView,
  describeCreateError,
  TARGETING_INCOMPLETE,
} from '@/components/experiments/new/createErrors';

// The form's state, validation and payload live in `formState.ts`; these stay
// importable from the page for the code and tests that already use them.
export { generateKey, validateForm, FORM_EXPERIMENT_TYPES } from '@/components/experiments/new/formState';

export { ROLE_CANNOT_CREATE, SESSION_EXPIRED_CREATE } from '@/components/experiments/new/createErrors';

const INITIAL_SNAPSHOT = JSON.stringify(createInitialFormState());

/**
 * `/experiments/new`: guided setup by default, the single-page form at
 * `?advanced`. Both views share one state, one set of validators and one
 * create request, so switching between them keeps every answer.
 */
export default function NewExperimentPage() {
  const router = useRouter();
  const auth = useOptionalAuth();
  const { effective, loading: permissionsLoading } = useEffectivePermissions();
  // A read-only demo shows the demo note instead of the form, whatever the role.
  const demo = useDemoMode();
  // Split URL is offered only where the API has that module (#1961): the full profile.
  const splitUrl = useModule(MODULES.SPLIT_URL);
  const [state, dispatch] = useReducer(experimentFormReducer, undefined, createInitialFormState);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<CreateError | null>(null);
  const [revealProblems, setRevealProblems] = useState(0);
  const [revealBayesian, setRevealBayesian] = useState(0);
  const submittingRef = useRef(false);
  // Cleared synchronously before the page navigates away after a create, so
  // the unsaved-answers warning never fires for work that was saved.
  const guardArmedRef = useRef(true);
  // Whether a view has been shown since the page loaded (see Wizard `freshLoad`).
  const shownViewRef = useRef(false);

  const dirty = JSON.stringify(state) !== INITIAL_SNAPSHOT;
  useLeaveGuard(dirty, guardArmedRef);

  useEffect(() => {
    if (router.isReady) shownViewRef.current = true;
  }, [router.isReady]);

  // A refusal of the balance setting answers what was sent: once the setting,
  // the split or the type changes it is stale, and goes (a bandit sends no
  // setting, #1956). What the same answer said about other fields stays.
  useEffect(() => {
    setError((prev) => {
      if (!prev || !prev.balance) return prev;
      return prev.otherMessage ? { message: prev.otherMessage } : null;
    });
  }, [state.balance, state.variants, state.type]);

  const submit = async (view: CreateView) => {
    if (submittingRef.current) return;
    setError(null);

    const problem =
      validateForm(state.name, state.variants, state.metrics) ??
      banditMetricProblem(state)?.message ??
      splitUrlProblem(state);
    if (problem) {
      setError({ message: problem });
      if (configurationProblems(state.variants).some((p) => p !== null)) {
        setRevealProblems((n) => n + 1);
      }
      // A conversion window or a guardrail field that cannot be saved: it takes focus, where the view shows it.
      const fieldProblem = metricFieldProblem(state);
      if (fieldProblem && fieldProblem.message === problem) {
        document
          .querySelector<HTMLElement>(`[data-testid="${metricFieldTestId(fieldProblem.field, fieldProblem.index)}"]`)
          ?.focus();
      }
      return;
    }

    // An Advanced Bayesian setting the API would refuse (#442): said beside its
    // field, which is opened and focused, and nothing is sent.
    const bayesianProblem = bayesianConfigProblem(state);
    if (bayesianProblem) {
      setError({ message: bayesianProblem });
      setRevealBayesian((n) => n + 1);
      return;
    }

    // An Advanced sequential setting the API would refuse (#2282): the same,
    // through the same reveal.
    const sequentialProblem = sequentialConfigProblem(state);
    if (sequentialProblem) {
      setError({ message: sequentialProblem });
      setRevealBayesian((n) => n + 1);
      return;
    }

    // A CUPED lookback or a winsorization percentile the API would refuse
    // (#2281): said beside its field, which takes focus, and nothing is sent.
    const varianceProblem = varianceReductionProblem(state);
    if (varianceProblem) {
      setError({ message: varianceProblem });
      const field = createVarianceReductionProblem(varianceReductionOf(state));
      if (field) focusVarianceReductionField(field.field);
      return;
    }

    // A decision criterion the API would refuse (#2598): said where the view
    // shows it, its field takes focus, and nothing is sent.
    const criteriaProblem = decisionCriteriaProblem(state);
    if (criteriaProblem) {
      setError({ message: criteriaProblem });
      focusDecisionCriteriaField(decisionCriteriaOf(state));
      return;
    }

    // An activation event a metric counts (#2599): the same.
    const activationRefusal = activationEventProblem(state);
    if (activationRefusal) {
      setError({ message: activationRefusal });
      focusActivationField();
      return;
    }

    // A blank condition ("+ Add Group" starts with one) would be refused by
    // the API; say so at the rules before sending anything.
    const targeting = checkTargeting(state.rules);
    if (targeting.length > 0) {
      setError({ message: TARGETING_INCOMPLETE, targeting });
      return;
    }

    // A split the API would refuse for a balanced experiment: said at the split, and nothing is sent.
    const splitRefusal = balanceSplitProblem(state);
    if (splitRefusal !== null) {
      setError({ message: splitRefusal, balance: { message: splitRefusal, field: 'split' } });
      return;
    }

    submittingRef.current = true;
    setIsSubmitting(true);
    let createdId: string;
    let sentKey: string | undefined;
    let criteriaKept = true;
    try {
      // No login redirect on a 401: that would discard every answer. The
      // session copy says what to do instead, and the answers stay.
      const payload = buildCreatePayload(state);
      sentKey = payload.key;
      const created = await ExperimentsService.create(payload, { redirectOn401: false });
      createdId = created.id;
      // The echo check of a funnel's steps (#2599). The experiment exists, so
      // nothing here offers to create it again: the button stays off.
      if (!carriesFunnels(payload.metrics, created.metrics)) {
        guardArmedRef.current = false;
        setError({ message: FUNNEL_NOT_SAVED_CREATE });
        return;
      }
      // The same check of the activation event (#2599): an older server drops it, and the results
      // would count every assigned user.
      if (
        payload.activation_event_name !== undefined &&
        created.activation_event_name !== payload.activation_event_name
      ) {
        guardArmedRef.current = false;
        setError({ message: ACTIVATION_NOT_SAVED_CREATE });
        return;
      }
      // The echo check (#2598): the answer must carry the criteria sent. An
      // older server ignores them and answers none.
      criteriaKept =
        payload.decision_criteria === undefined ||
        sameCriteria(payload.decision_criteria, created.decision_criteria);
    } catch (err) {
      setError(
        describeCreateError(err, sentKey, view, {
          balance: state.balance,
          allocations: state.variants.map((v) => Number(v.traffic_allocation) || 0),
        }),
      );
      submittingRef.current = false;
      setIsSubmitting(false);
      return;
    }

    // Created. Nothing below may report a failure to create, and nothing may
    // ask whether to leave: the answers are saved. Criteria the answer did not
    // carry are said on the draft's page, where they can be set again.
    guardArmedRef.current = false;
    leaveCriteriaNotice(criteriaKept ? null : createdId);
    const target = `/experiments/${createdId}`;
    let moved = false;
    try {
      moved = (await router.push(target)) !== false;
    } catch {
      moved = false;
    }
    if (!moved) navigateHard(target);
  };

  /**
   * Guided setup's Visual card (#1545): create the visual experiment and open
   * the visual editor on its page. Runs in the click: the editor's window
   * opens first, then the create and the editor link, and the window goes to
   * the link. A refused create closes the window and keeps the step; once the
   * experiment exists, the page goes to it, which says how the opening went.
   */
  const submitVisual = async () => {
    if (submittingRef.current) return;
    setError(null);
    if (visualStepProblem(state) !== null) return;
    const win = openEmptyWindow();
    submittingRef.current = true;
    setIsSubmitting(true);
    let createdId: string;
    let criteriaKept = true;
    try {
      const payload = buildVisualCreatePayload(state);
      const created = await ExperimentsService.create(payload, { redirectOn401: false });
      createdId = created.id;
      // The same echo check as the form's create (#2598).
      criteriaKept =
        payload.decision_criteria === undefined ||
        sameCriteria(payload.decision_criteria, created.decision_criteria);
    } catch (err) {
      win?.close();
      setError(describeCreateError(err, undefined, 'guided'));
      submittingRef.current = false;
      setIsSubmitting(false);
      return;
    }

    // Created: as after any create, nothing below reports a failure to create.
    guardArmedRef.current = false;
    leaveCriteriaNotice(criteriaKept ? null : createdId);
    const page = (state.visualPage ?? '').trim();
    leaveEditorNotice(createdId, win === null ? { kind: 'blocked' } : await sendToEditor(win, createdId, page));
    const target = `/experiments/${createdId}`;
    let moved = false;
    try {
      moved = (await router.push(target)) !== false;
    } catch {
      moved = false;
    }
    if (!moved) navigateHard(target);
  };

  const handleAdvancedSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void submit('advanced');
  };

  const allowed = canCreateExperiment(auth?.user, effective);

  // Nothing reads the query before the router has it: a static export renders
  // first with an empty one, which would drop `?advanced` and `?step`. Nor is
  // the notice shown while the effective map may still add EXPERIMENT CREATE
  // (#891): neither the notice nor the form until it answers.
  if (!router.isReady || (!allowed && permissionsLoading)) {
    return (
      <div className="flex-1 bg-slate-50">
        <PageTitle title="New Experiment" />
        <p className="sr-only" data-testid="new-experiment-loading">
          Loading
        </p>
      </div>
    );
  }

  // A role that cannot create gets the 403 view every refused page shows.
  // (A read-only demo keeps its own note below, whatever the role.)
  if (!allowed && !demo && auth?.user) {
    return (
      <div className="flex-1 bg-slate-50">
        <PageTitle title="New Experiment" />
        <ForbiddenView user={auth.user} requirement="permission to create experiments" fallbackPath="/experiments" />
      </div>
    );
  }

  // `?advanced` carries no value, so it parses to "" — check for the key.
  const advanced = 'advanced' in router.query;
  const freshLoad = !shownViewRef.current;

  return (
    <div className="flex-1 bg-slate-50">
      {(advanced || demo) && <PageTitle title="New Experiment" />}
      <div className="max-w-3xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
        {/* Header */}
        <div className="flex items-center gap-4 mb-6">
          <Link href="/experiments" className="text-slate-500 hover:text-slate-700 text-sm">
            &larr; Experiments
          </Link>
          <h1 className="text-2xl font-bold text-slate-900">New Experiment</h1>
        </div>

        {demo ? (
          <div
            role="status"
            className="rounded-lg border border-slate-200 bg-white p-6 text-sm text-slate-700 space-y-3"
            data-testid="create-not-allowed"
          >
            <DemoNote action={DEMO_EXPERIMENTS_ACTION} className="" />
            <p>
              <Link href="/experiments" className="text-blue-700 underline hover:text-blue-900">
                Back to experiments
              </Link>
            </p>
          </div>
        ) : advanced ? (
          <>
            <p className="mb-4 text-sm text-slate-600">
              <Link
                href={{ pathname: NEW_EXPERIMENT_PATH }}
                shallow
                className="text-blue-700 underline hover:text-blue-900"
                data-testid="switch-to-guided"
              >
                Switch to guided setup
              </Link>{' '}
              Your answers carry over.
            </p>
            <AdvancedForm
              state={state}
              dispatch={dispatch}
              error={error}
              isSubmitting={isSubmitting}
              onSubmit={handleAdvancedSubmit}
              revealProblems={revealProblems}
              revealBayesianProblems={revealBayesian}
              splitUrl={splitUrl}
            />
          </>
        ) : (
          <>
            <p className="mb-4 text-sm text-slate-600">
              <Link
                href={`${NEW_EXPERIMENT_PATH}?advanced`}
                shallow
                className="text-blue-700 underline hover:text-blue-900"
                data-testid="switch-to-advanced"
              >
                Use the single-page form (advanced)
              </Link>{' '}
              Your answers carry over.
            </p>
            <Wizard
              state={state}
              dispatch={dispatch}
              error={error}
              isSubmitting={isSubmitting}
              onCreate={() => void submit('guided')}
              onClearError={() => setError(null)}
              freshLoad={freshLoad}
              splitUrl={splitUrl}
              offerVisual={canChangeExperiment(auth?.user, effective)}
              onCreateVisual={() => void submitVisual()}
            />
          </>
        )}
      </div>
    </div>
  );
}
