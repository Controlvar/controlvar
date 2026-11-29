/**
 * /admin/roles has exactly one h1. AdminLayout draws the page title as the h1,
 * so the page must not add its own. admin-roles.test.tsx replaces AdminLayout
 * with a plain div and so cannot see a second heading; this file renders the
 * real layout.
 */
import React from 'react';
import { screen } from '@testing-library/react';
import { renderInAppRoot as render } from '@/tests/helpers/renderInAppRoot';
import { RoleManagementPage } from '@modules/pages/admin/roles';
import { RbacService } from '@modules/rbac';

jest.mock('@modules/rbac');

jest.mock('next/router', () => ({
  useRouter: () => ({ pathname: '/admin/roles', asPath: '/admin/roles', query: {}, push: jest.fn() }),
}));

describe('RoleManagementPage inside the real AdminLayout', () => {
  beforeEach(() => {
    (RbacService.listRoles as jest.Mock).mockResolvedValue([]);
  });

  it('has exactly one h1, the layout title', async () => {
    render(<RoleManagementPage />);
    await screen.findByText('No custom roles found');
    const h1s = screen.getAllByRole('heading', { level: 1 });
    expect(h1s.map((h) => h.textContent)).toEqual(['Role Management']);
  });

  it('still shows the subtitle under the title', async () => {
    render(<RoleManagementPage />);
    await screen.findByText('No custom roles found');
    expect(screen.getByTestId('roles-subtitle')).toBeInTheDocument();
  });
});
