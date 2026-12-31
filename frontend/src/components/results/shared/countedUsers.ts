import { createContext, useContext } from 'react';

/**
 * Which users the results on the page count: every assigned user, or with an
 * activation event (beta, #2599) the ones who sent it. `ResultsDashboard`
 * provides it, and a caption that names the users reads it, so none says
 * "assigned" of an activated user's number.
 */
export type CountedUsers = 'assigned' | 'activated';

export const CountedUsersContext = createContext<CountedUsers>('assigned');

export const useCountedUsers = (): CountedUsers => useContext(CountedUsersContext);
