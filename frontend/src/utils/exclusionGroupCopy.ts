/**
 * The exclusion-group pages' fixed copy and rules (#1455; UX SCREEN 3a, the
 * architect's S4, PLAN C5). Nothing the server sends in an error is shown: each
 * failure reads as one of these sentences, chosen by its status alone.
 *
 * Pure, with no API client, so the visual editor's Split step uses the same
 * words (#1545); utils/exclusionGroups.ts exports it for the dashboard.
 */
export const GROUP_COPY = {
  refused:
    'Seeing and changing exclusion groups needs permission to create experiments, which the ADMIN and DEVELOPER roles have.',
  empty: 'No exclusion groups yet. Create one so experiments that would interfere never share a user.',
  loadFailed: 'Could not load the exclusion groups. Reload the page to try again.',
  notFound: 'This group no longer exists.',
  nameRequired: 'Enter a name.',
  nameTaken: 'A group with this name already exists.',
  shareInvalid: 'Enter a whole number from 0 to 100.',
  checkField: 'Check the highlighted field.',
  shareHelp:
    "Users outside this share get none of the group's experiments. Users inside it go to at most one, " +
    "divided evenly among the group's running experiments. Users already in an experiment keep it.",
  membership:
    'Adding, removing, starting or pausing a member, or changing the traffic, moves which new users ' +
    'each experiment can get; users already assigned keep their variant.',
  noCandidates: 'Every draft, running and paused experiment is already in a group.',
  inAnotherGroup: 'This experiment is already in another group. Remove it from that group first.',
  archiveAdminOnly: 'Archiving and unarchiving a group requires the ADMIN role.',
  archivedNote: 'Its experiments are no longer kept apart: new users can join more than one.',
  saveFailed: 'Could not save the group. Try again.',
} as const;
