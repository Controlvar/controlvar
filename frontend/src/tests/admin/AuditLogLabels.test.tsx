import React from 'react';
import { render, screen, within } from '@testing-library/react';
import actionTypes from '@/components/admin/audit/action-types.json';
import {
  ACTIONS,
  actionFilterGroups,
  actionLabel,
  actorLabel,
} from '@/components/admin/audit/actionLabels';
import { AuditLogFilter } from '@/components/admin/audit/AuditLogFilter';

describe('audit action labels (#221)', () => {
  it('labels exactly the action types the API writes', () => {
    expect(Object.keys(ACTIONS).sort()).toStrictEqual([...actionTypes].sort());
    for (const type of actionTypes) {
      expect(actionLabel(type)).not.toBe(type);
    }
  });

  it('puts every written type in exactly one filter group', () => {
    const grouped = actionFilterGroups().flatMap((g) => g.options.map((o) => o.value));
    expect([...grouped].sort()).toStrictEqual([...actionTypes].sort());
    expect(new Set(grouped).size).toBe(grouped.length);
  });

  it('labels a removed custom role', () => {
    expect(actionLabel('role_unassign')).toBe('Custom role removed');
  });

  it('labels the custom role and direct grant changes the rbac module records (#891)', () => {
    const labelled = {
      role_create: 'Custom role created',
      role_update: 'Custom role changed',
      role_delete: 'Custom role deleted',
      permission_grant: 'Permission granted',
      permission_revoke: 'Permission revoked',
    };
    for (const [type, label] of Object.entries(labelled)) {
      expect(actionTypes).toContain(type);
      expect(actionLabel(type)).toBe(label);
      expect(ACTIONS[type].group).toBe('Users and access');
    }
  });

  it("labels the visual editor's sign-in entries, under Experiments (#1545)", () => {
    const labelled = {
      visual_editor_session_opened: 'Visual editor opened',
      visual_editor_session_closed: 'Visual editor closed',
      visual_editor_ticket_reused: 'Visual editor link used twice',
    };
    for (const [type, label] of Object.entries(labelled)) {
      expect(actionTypes).toContain(type);
      expect(actionLabel(type)).toBe(label);
      expect(ACTIONS[type].group).toBe('Experiments');
    }
    expect(actorLabel({ user_id: null, user_email: 'system:visual-editor' })).toBe(
      'Visual editor (automatic)',
    );
  });

  it("labels a metric guardrail's two alerts, under Experiments (#2218)", () => {
    const labelled = {
      guardrail_breached: 'Guardrail breached',
      guardrail_not_measured: 'Guardrail not measured',
    };
    for (const [type, label] of Object.entries(labelled)) {
      expect(actionTypes).toContain(type);
      expect(actionLabel(type)).toBe(label);
      expect(ACTIONS[type].group).toBe('Experiments');
    }
  });

  it("labels an alert hook's changes under Safety, and its actor (#2217)", () => {
    const labelled = {
      alert_hook_create: 'Alert hook created',
      alert_hook_update: 'Alert hook changed',
      alert_hook_delete: 'Alert hook deleted',
    };
    for (const [type, label] of Object.entries(labelled)) {
      expect(actionTypes).toContain(type);
      expect(actionLabel(type)).toBe(label);
      expect(ACTIONS[type].group).toBe('Safety');
    }
    expect(actorLabel({ user_id: null, user_email: 'system:alert-hook' })).toBe(
      'Alert hook (automatic)',
    );
  });

  it('labels the two entries of an app-user erase (#2042)', () => {
    const labelled = {
      app_user_erase_started: 'App user erase started',
      app_user_erased: 'App user data erased',
    };
    for (const [type, label] of Object.entries(labelled)) {
      expect(actionTypes).toContain(type);
      expect(actionLabel(type)).toBe(label);
      expect(ACTIONS[type].group).toBe('Users and access');
    }
  });

  it('labels the two entries of a deletion by age, and its actor (#2042)', () => {
    const labelled = {
      retention_delete_started: 'Deletion by age started',
      retention_deleted: 'Data deleted by age',
    };
    for (const [type, label] of Object.entries(labelled)) {
      expect(actionTypes).toContain(type);
      expect(actionLabel(type)).toBe(label);
      expect(ACTIONS[type].group).toBe('Users and access');
    }
    expect(actorLabel({ user_id: null, user_email: 'system:data-retention' })).toBe(
      'Data retention (automatic)',
    );
  });

  it('labels the two entries of a flag environment change (#2011)', () => {
    const labelled = {
      feature_flag_environment_update: 'Flag changed in an environment',
      feature_flag_promote: 'Flag promoted',
    };
    for (const [type, label] of Object.entries(labelled)) {
      expect(actionTypes).toContain(type);
      expect(actionLabel(type)).toBe(label);
      expect(ACTIONS[type].group).toBe('Flags');
    }
  });

  it('labels a change to a user (#2427)', () => {
    expect(actionTypes).toContain('user_update');
    expect(actionLabel('user_update')).toBe('User changed');
    expect(ACTIONS.user_update.group).toBe('Users and access');
  });

  it('labels the metric library’s changes, with the experiments (#2213)', () => {
    for (const [type, label] of [
      ['library_metric_create', 'Library metric created'],
      ['library_metric_update', 'Library metric changed'],
      ['library_metric_archive', 'Library metric archived'],
      ['library_metric_restore', 'Library metric restored'],
    ]) {
      expect(actionLabel(type)).toBe(label);
      expect(ACTIONS[type].group).toBe('Experiments');
    }
  });

  it('shows an unknown type as itself', () => {
    expect(actionLabel('not_an_action_type')).toBe('not_an_action_type');
  });
});

describe('the action filter (#221)', () => {
  it('offers All actions, then only the written types, grouped', () => {
    render(<AuditLogFilter filters={{}} onFilterChange={jest.fn()} />);
    const select = screen.getByTestId('filter-action-type');
    const values = Array.from(select.querySelectorAll('option')).map((o) => o.value);
    expect(values[0]).toBe('');
    expect(within(select).getAllByRole('option')[0]).toHaveTextContent('All actions');
    expect(values.slice(1).sort()).toStrictEqual([...actionTypes].sort());
    const groups = Array.from(select.querySelectorAll('optgroup')).map((g) => g.label);
    expect(groups).toStrictEqual([
      'Flags',
      'Experiments',
      'Users and access',
      'Holdouts, groups and segments',
      'Safety',
    ]);
    // Every typed option sits inside a group.
    expect(select.querySelectorAll('optgroup option')).toHaveLength(actionTypes.length);
  });

  it('offers no entity nothing writes', () => {
    render(<AuditLogFilter filters={{}} onFilterChange={jest.fn()} />);
    const values = Array.from(
      screen.getByTestId('filter-entity-type').querySelectorAll('option'),
    ).map((o) => o.value);
    // Saving the global safety settings writes safety_config entries (#1970).
    expect(values).toContain('safety_config');
    expect(values).not.toContain('permission');
    expect(values).not.toContain('rollout_schedule');
    expect(values[0]).toBe('');
  });

  it('offers the app user entity the erase writes (#2042)', () => {
    render(<AuditLogFilter filters={{}} onFilterChange={jest.fn()} />);
    const select = screen.getByTestId('filter-entity-type');
    const appUser = Array.from(select.querySelectorAll('option')).find(
      (o) => o.value === 'app_user',
    );
    expect(appUser).toBeDefined();
    expect(appUser).toHaveTextContent('App user');
  });

  it('offers the data retention entity a deletion by age writes (#2042)', () => {
    render(<AuditLogFilter filters={{}} onFilterChange={jest.fn()} />);
    const select = screen.getByTestId('filter-entity-type');
    const retention = Array.from(select.querySelectorAll('option')).find(
      (o) => o.value === 'data_retention',
    );
    expect(retention).toBeDefined();
    expect(retention).toHaveTextContent('Data retention');
  });

  it('offers the library metric entity the metric library writes (#2213)', () => {
    render(<AuditLogFilter filters={{}} onFilterChange={jest.fn()} />);
    const select = screen.getByTestId('filter-entity-type');
    const library = Array.from(select.querySelectorAll('option')).find(
      (o) => o.value === 'library_metric',
    );
    expect(library).toBeDefined();
    expect(library).toHaveTextContent('Library metric');
  });

  it('offers the custom role entity the rbac module writes (#891)', () => {
    render(<AuditLogFilter filters={{}} onFilterChange={jest.fn()} />);
    const select = screen.getByTestId('filter-entity-type');
    const role = Array.from(select.querySelectorAll('option')).find((o) => o.value === 'role');
    expect(role).toBeDefined();
    expect(role).toHaveTextContent('Custom role');
  });
});

describe('actorLabel: "(automatic)" only for the platform\'s own actors (#221)', () => {
  it('marks a reserved email with no user_id', () => {
    expect(actorLabel({ user_id: null, user_email: 'system:safety-monitor' })).toBe(
      'Safety monitor (automatic)',
    );
    expect(actorLabel({ user_id: null, user_email: 'system:experiment-scheduler' })).toBe(
      'Experiment scheduler (automatic)',
    );
  });

  it('marks the SSO sign-in role change as SSO sync', () => {
    expect(actorLabel({ user_id: null, user_email: 'system:sso-sync' })).toBe(
      'SSO sync (automatic)',
    );
    expect(actorLabel({ user_id: 'u-1', user_email: 'system:sso-sync' })).toBe(
      'system:sso-sync',
    );
  });

  it("does not mark a deleted user's entry (no user_id, a real email)", () => {
    expect(actorLabel({ user_id: null, user_email: 'gone@example.com' })).toBe(
      'gone@example.com',
    );
  });

  it('does not mark a reserved email that carries a user_id', () => {
    expect(actorLabel({ user_id: 'u-1', user_email: 'system:safety-monitor' })).toBe(
      'system:safety-monitor',
    );
  });
});
